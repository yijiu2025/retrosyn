"""管理后台静态门禁（纯标准库，零依赖）。

用法：
    python scripts/check_admin_ui.py                # 运行全部静态检查
    python scripts/check_admin_ui.py --assets-dry-run   # 打印 auth 产物引用图分析报告
    python scripts/check_admin_ui.py --clean-assets     # 删除 auth/assets 中不可达的残留文件

检查项：
  1. index.html 中所有 ?v= 版本一致；
  2. .stats-strip 统计区内不得出现开关或按钮（统计只展示，控制收进策略条）；
  3. data-* 属性中插入变量必须经过 esc()/num()/encodeURIComponent()；
  4. 含 setInterval 的页面模块必须导出 teardown()；
  5. app/**/*.py 语法检查。
"""
from __future__ import annotations

import ast
import glob
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "model-backend"
UI = ROOT / "app" / "admin_ui"
AUTH = UI / "auth"
ASSETS = AUTH / "assets"
# 仅匹配真实资源文件名（排除注释里的 src/assets/styles 之类路径）
REF_RE = re.compile(r"assets/([A-Za-z0-9_.-]+\.(?:js|css|svg|png|jpg|woff2?|ico))")


def check_asset_version() -> list[str]:
    html = (UI / "index.html").read_text(encoding="utf-8")
    vers = set(re.findall(r"\?v=([A-Za-z0-9._-]+)", html))
    refs = re.findall(r"(?:href|src)=\"(/admin/assets/[^\"]+)\"", html)
    bad = [r for r in refs if "?v=" not in r]
    out = []
    if len(vers) > 1:
        out.append(f"index.html 资源版本不一致：{sorted(vers)}")
    if bad:
        out.append(f"入口资源未带 ?v= 版本参数：{bad}")
    return out


def check_stats_strip() -> list[str]:
    out = []
    for f in sorted(glob.glob(str(UI / "pages" / "*.js"))):
        src = Path(f).read_text(encoding="utf-8")
        for m in re.finditer(r"stats-strip", src):
            # 取从 stats-strip 起约 1200 字符的 HTML 片段（覆盖同一条拼接语句）
            seg = src[m.start():m.start() + 1200]
            stop = seg.find("'</div></div>'")
            if stop > 0:
                seg = seg[:stop]
            if re.search(r'class="switch"|<button|data-ab=|id="toggle', seg):
                line = src[:m.start()].count("\n") + 1
                out.append(f"{Path(f).name}:{line} 统计卡内嵌了控制项（开关/按钮）")
    return out


RISKY_EXPR = re.compile(r"\.(name|path|title|message|error|note|label|url|hint|desc)\b|user|query", re.I)


def check_data_attrs() -> list[str]:
    """仅检查可能携带用户可控文本的 data-* 拼接；常量枚举/数值 ID 不算风险。"""
    out = []
    for f in sorted(glob.glob(str(UI / "pages" / "*.js")) + glob.glob(str(UI / "core" / "*.js"))):
        lines = Path(f).read_text(encoding="utf-8").splitlines()
        for i, line in enumerate(lines, 1):
            for m in re.finditer(r'data-[a-z-]+="([^"]*)"', line):
                v = m.group(1)
                if "' +" in v and "esc(" not in v and "num(" not in v and "encodeURIComponent" not in v:
                    expr = v.split("' +", 1)[-1]
                    if RISKY_EXPR.search(expr):
                        out.append(f"{Path(f).relative_to(ROOT)}:{i} data 属性可能含未转义用户数据：{v[:100]}")
    return out


def check_timers() -> list[str]:
    out = []
    for f in sorted(glob.glob(str(UI / "pages" / "*.js"))):
        src = Path(f).read_text(encoding="utf-8")
        if "setInterval(" in src and "export function teardown(" not in src:
            out.append(f"{Path(f).name} 使用了 setInterval 但未导出 teardown()")
    return out


def check_python_syntax() -> list[str]:
    out = []
    for f in sorted(glob.glob(str(ROOT / "app" / "**" / "*.py"), recursive=True)):
        try:
            ast.parse(Path(f).read_text(encoding="utf-8"))
        except SyntaxError as exc:
            out.append(f"{Path(f).relative_to(ROOT)}:{exc.lineno} 语法错误：{exc.msg}")
    return out


def auth_asset_graph() -> tuple[set[str], list[Path]]:
    seeds = set(REF_RE.findall((AUTH / "index.html").read_text(encoding="utf-8")))
    seeds |= set(REF_RE.findall((AUTH / "sw.js").read_text(encoding="utf-8"))) if (AUTH / "sw.js").is_file() else set()
    seen: set[str] = set()
    queue = list(seeds)
    while queue:
        name = queue.pop()
        if name in seen:
            continue
        seen.add(name)
        p = ASSETS / name
        if not p.is_file():
            continue
        text = p.read_text(encoding="utf-8", errors="replace")
        queue.extend(REF_RE.findall(text))
    all_files = [p for p in ASSETS.iterdir() if p.is_file()]
    stale = [p for p in all_files if p.name not in seen]
    return seen, stale


def main() -> int:
    args = set(sys.argv[1:])
    if "--assets-dry-run" in args or "--clean-assets" in args:
        seen, stale = auth_asset_graph()
        b = sum(p.stat().st_size for p in stale)
        print(f"auth/assets 可达 {len(seen)} 文件；不可达 {len(stale)} 文件 / {b / 1024:.1f} KB")
        if "--clean-assets" in args:
            for p in stale:
                p.unlink()
            print(f"已清理 {len(stale)} 个不可达文件（git 历史可恢复）")
        elif stale:
            print("不可达文件示例：", ", ".join(p.name for p in stale[:10]))
        if "--clean-assets" in args and "--assets-dry-run" not in args:
            return 0

    issues = []
    for fn in (check_asset_version, check_stats_strip, check_data_attrs, check_timers, check_python_syntax):
        issues.extend(fn())
    if issues:
        for it in issues:
            print("FAIL:", it)
        return 1
    print("PASS: 5 项管理后台静态门禁全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
