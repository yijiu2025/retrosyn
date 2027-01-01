"""管理后台静态门禁（纯标准库，零依赖）。

用法：
    python scripts/check_admin_ui.py                    # 运行全部静态检查
    python scripts/check_admin_ui.py --assets-dry-run    # 打印 auth 产物引用图分析报告（只读）
    python scripts/check_admin_ui.py --write-manifest    # 重新生成 auth 产物清单（构建产物变更后）

检查项：
  1. index.html 中所有 ?v= 版本一致；
  2. .stats-strip 统计区内不得出现开关或按钮（统计只展示，控制收进策略条）；
  3. data-* 属性中插入变量必须经过 esc()/num()/encodeURIComponent()；
  4. 含 setInterval 的页面模块必须导出 teardown()；
  5. app/**/*.py 语法检查；
  6. auth 登录产物引用完整性（含路由懒加载 chunk）；
  7. auth 产物清单（manifest.json）与磁盘文件逐一校验，增删/篡改即 FAIL。

注意：auth/assets 是构建产物，包含运行时懒加载的动态 chunk，禁止按简单引用图自动删除；
产物变更必须显式重新生成 manifest.json 并入库，杜绝「悄悄少一个 chunk」导致登录白屏。
"""
from __future__ import annotations

import ast
import glob
import hashlib
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "model-backend"
UI = ROOT / "app" / "admin_ui"
AUTH = UI / "auth"
ASSETS = AUTH / "assets"
MANIFEST = AUTH / "manifest.json"
# 匹配 index.html 的 assets/xxx 与打包 JS 内的 "./xxx.js" 懒加载 chunk 引用
# （排除源码注释里的 src/assets/styles/main.scss 等非产物扩展名）。
REF_RE = re.compile(
    r"(?:assets/|(?<![A-Za-z0-9_./-])\./)([A-Za-z0-9_.-]+\.(?:js|css|svg|png|jpg|woff2?|ico))"
)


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


def auth_asset_graph() -> tuple[set[str], list[Path], list[str]]:
    """从登录入口递归解析静态与懒加载 chunk 引用。

    构建产物中的路由组件通过 import("./xxx.js") 懒加载，文件名出现在入口 JS 的
    依赖清单里，而不是 index.html 的 script/link 标签中；因此必须递归扫描 JS/CSS。
    """
    seeds: set[str] = set()
    for name in ("index.html", "sw.js"):
        p = AUTH / name
        if p.is_file():
            seeds |= set(REF_RE.findall(p.read_text(encoding="utf-8", errors="replace")))
    def resolve(name: str) -> Path | None:
        for base in (ASSETS, AUTH):
            p = base / name
            if p.is_file():
                return p
        return None

    seen: set[str] = set()
    queue = list(seeds)
    while queue:
        name = queue.pop()
        if name in seen:
            continue
        seen.add(name)
        p = resolve(name)
        if p is None:
            continue
        queue.extend(REF_RE.findall(p.read_text(encoding="utf-8", errors="replace")))
    all_files = [p for p in ASSETS.iterdir() if p.is_file()] if ASSETS.is_dir() else []
    stale = [p for p in all_files if p.name not in seen]
    missing = sorted(n for n in seen if resolve(n) is None)
    return seen, stale, missing


def check_auth_assets() -> list[str]:
    """校验登录页入口及懒加载 chunk 全部存在，防止构建产物残缺导致登录白屏。"""
    if not ASSETS.is_dir():
        return ["auth/assets 目录缺失"]
    seen, _, missing = auth_asset_graph()
    out = [f"auth 登录产物缺失：{n}（入口或懒加载 chunk 会 404）" for n in missing]
    if not seen:
        out.append("auth 登录入口未引用任何产物，请检查 index.html")
    return out


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def manifest_files() -> dict[str, str]:
    """列出 auth 目录下所有构建产物（含入口 HTML / sw.js，排除清单自身）。"""
    if not AUTH.is_dir():
        return {}
    return {
        p.relative_to(AUTH).as_posix(): _sha256(p)
        for p in sorted(AUTH.rglob("*"))
        if p.is_file() and p != MANIFEST
    }


def write_manifest() -> int:
    files = manifest_files()
    MANIFEST.write_text(
        json.dumps({"version": 1, "files": files}, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(f"WROTE {MANIFEST.relative_to(ROOT)}：{len(files)} 个文件")
    return 0


def check_auth_manifest() -> list[str]:
    """按 SHA-256 核对 auth 构建产物清单，防止 chunk 被误删或未登记替换。"""
    if not MANIFEST.is_file():
        return ["auth/manifest.json 缺失；构建产物变更后需运行 --write-manifest 并入库"]
    try:
        data = json.loads(MANIFEST.read_text(encoding="utf-8"))
        recorded = data["files"]
        if not isinstance(recorded, dict):
            raise ValueError("files 不是对象")
    except (ValueError, KeyError, OSError) as exc:
        return [f"auth/manifest.json 解析失败：{exc}"]

    actual = manifest_files()
    out = []
    for name, digest in sorted(recorded.items()):
        p = AUTH / name
        if not p.is_file():
            out.append(f"auth 产物缺失：{name}（清单已登记，存在懒加载 chunk 404 风险）")
        elif _sha256(p) != digest:
            out.append(f"auth 产物被改动：{name}（请确认后重新生成 manifest.json）")
    for name in sorted(set(actual) - set(recorded)):
        out.append(f"auth 产物未登记：{name}（请重新生成 manifest.json）")
    return out


def main() -> int:
    args = set(sys.argv[1:])
    if "--clean-assets" in args:
        print("REFUSE: 禁止按静态引用图自动删除 auth/assets 构建产物（懒加载 chunk 可能由运行时拼接路径引用）")
        return 2
    if "--write-manifest" in args:
        return write_manifest()
    if "--assets-dry-run" in args:
        seen, stale, missing = auth_asset_graph()
        b = sum(p.stat().st_size for p in stale)
        print(f"auth/assets 引用 {len(seen)} 文件；未命名 {len(stale)} 文件 / {b / 1024:.1f} KB；缺失 {len(missing)} 文件")
        if stale:
            print("未命名文件示例：", ", ".join(p.name for p in stale[:10]))
        if missing:
            print("缺失文件：", ", ".join(missing[:10]))
        return 0

    issues = []
    for fn in (
        check_asset_version, check_stats_strip, check_data_attrs,
        check_timers, check_python_syntax, check_auth_assets, check_auth_manifest,
    ):
        issues.extend(fn())
    if issues:
        for it in issues:
            print("FAIL:", it)
        return 1
    print("PASS: 7 项管理后台静态门禁全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
