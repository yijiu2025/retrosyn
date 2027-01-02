#!/usr/bin/env python3
"""CoreFlow ↔ retrosyn-backend 上游架构层单向同步与漂移校验。

根因：retrosyn-backend 是 CoreFlow 的「拷贝式 vendoring」部署副本——
  移除 CoreFlow 独占的 vault（藏宝阁）应用及 __tests__ 后，
  src/ 下剩余的全部生产代码（489 个共同文件，含入口 src/app.js）
  与 CoreFlow 逐字节完全一致，但没有 submodule / 包依赖 / 自动同步流水线，
  导致一次框架或架构层修复必须手工改两处，漏改即线上回归。

所有权约定（单一真源 = CoreFlow）：
  - 上游托管集合 = CoreFlow src/ 全部生产文件
    减去 vault 应用（vault / vault-share）、减去 backend 业务独占路径；
    retrosyn-backend 只允许同步，不允许手工修改。
  - 业务独占路径（app/retrosyn、app/model-retrosyn、api/retrosyn、
    api/admin/v1/retrosyn-*.js、models/retrosyn）只属于 retrosyn-backend。
  - src/__tests__ 只在 CoreFlow 维护，backend 不部署测试。
  - 根文件（index.js、package.json 等）及非 src/ 部署文件各自维护。

用法：
  python scripts/sync-framework.py --check                     # 只校验漂移，有差异 exit 1
  python scripts/sync-framework.py --apply                     # 只同步上游托管路径，不碰业务独占文件
  python scripts/sync-framework.py --check --upstream <dir> --target <dir>
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_UPSTREAM = Path("C:/Users/22701/Desktop/nodeServers")
DEFAULT_TARGET = ROOT / "backend"

# 扫描范围：src/ 下的全部生产代码（含 src/app.js 入口）
UPSTREAM_ROOT = "src/"
SKIP_DIRS = frozenset({".git", "node_modules", "__pycache__", "__tests__", "dist"})
# retrosyn-backend 业务独占路径（同步时绝不覆盖/删除）
BACKEND_OWNED_PREFIXES = (
    "src/api/retrosyn/",
    "src/app/retrosyn/",
    "src/app/model-retrosyn/",
    "src/models/retrosyn/",
)
BACKEND_OWNED_GLOBS = (
    "src/api/admin/v1/retrosyn-*.js",
)
# CoreFlow 上游有但 RetroSyn 不部署的应用（藏宝阁，独立仓库/独立部署）
UPSTREAM_EXCLUDED_PREFIXES = (
    "src/api/vault/",
    "src/api/vault-share/",
    "src/app/vault/",
    "src/models/vault/",
)
# 两仓各自维护的根文件（有明确的生产差异）
ROOT_EXCLUDED = {"index.js", "package.json", "package-lock.json"}


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def is_backend_owned(rel: str) -> bool:
    return (
        rel.startswith(BACKEND_OWNED_PREFIXES)
        or any(fnmatch.fnmatch(rel, pat) for pat in BACKEND_OWNED_GLOBS)
        or ("/" not in rel and rel in ROOT_EXCLUDED)
    )


def is_upstream_owned(rel: str) -> bool:
    if is_backend_owned(rel) or rel.startswith(UPSTREAM_EXCLUDED_PREFIXES):
        return False
    return rel.startswith(UPSTREAM_ROOT)


def snapshot(base: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    root = base / UPSTREAM_ROOT
    if not root.is_dir():
        raise SystemExit(f"目录不存在: {root}")
    # 只遍历 src/ 生产代码，避免扫进 scaffold / node_modules / .git / dist 等无关文件。
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in filenames:
            path = Path(dirpath) / name
            rel = path.relative_to(base).as_posix()
            if is_upstream_owned(rel):
                out[rel] = sha256(path)
    return out


def diff_snapshots(up: dict[str, str], tg: dict[str, str]) -> dict:
    changed = sorted(k for k in set(up) & set(tg) if up[k] != tg[k])
    added = sorted(set(up) - set(tg))       # 上游新增 → 需同步到后端
    removed = sorted(set(tg) - set(up))     # 上游删除 → 需从后端删除
    return {"changed": changed, "added": added, "removed": removed}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--check", action="store_true", help="只校验漂移，不修改文件")
    ap.add_argument("--apply", action="store_true", help="按 CoreFlow 覆盖上游托管路径")
    ap.add_argument("--upstream", default=str(DEFAULT_UPSTREAM), help="CoreFlow 根目录")
    ap.add_argument("--target", default=str(DEFAULT_TARGET), help="retrosyn-backend 根目录")
    ap.add_argument("--json", action="store_true", help="以 JSON 输出差异清单")
    args = ap.parse_args()
    if args.check == args.apply:
        ap.error("必须且只能指定 --check 或 --apply 之一")

    up_dir, tg_dir = Path(args.upstream), Path(args.target)
    up, tg = snapshot(up_dir), snapshot(tg_dir)
    d = diff_snapshots(up, tg)
    total = sum(len(v) for v in d.values())

    if args.json:
        print(json.dumps({"upstream_files": len(up), "target_files": len(tg), **d}, ensure_ascii=False, indent=2))
    elif total == 0:
        print(f"FRAMEWORK_PARITY_OK  upstream={len(up)} target={len(tg)} (0 drift)")
    else:
        for label, items in (("CHANGED", d["changed"]), ("ADDED", d["added"]), ("REMOVED", d["removed"])):
            for rel in items:
                print(f"{label}  {rel}")

    if args.check:
        return 0 if total == 0 else 1

    if total == 0:
        return 0

    for rel in d["changed"] + d["added"]:
        src, dst = up_dir / rel, tg_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
    for rel in d["removed"]:
        (tg_dir / rel).unlink(missing_ok=True)

    after = diff_snapshots(up, snapshot(tg_dir))
    assert not any(after.values()), "同步后仍有漂移"
    print(f"FRAMEWORK_SYNC_OK  changed={len(d['changed'])} added={len(d['added'])} removed={len(d['removed'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
