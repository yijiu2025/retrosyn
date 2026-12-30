#!/usr/bin/env python3
"""把本地集成的通用 oauth21 登录产物改为同源相对 API 地址。

每次从服务器同步 `app/admin_ui/auth/` 后运行一次：
    python scripts/localize-auth-ui.py
    python scripts/localize-auth-ui.py --origin http://103.236.82.211:5005

背景：生产构建产物里写死了 VITE_API_BASE_URL（如 http://x.x.x.x:5005），
在 127.0.0.1:8001 的同源 iframe 中直连会触发浏览器 CORS 拦截。
改为相对路径后，所有 /api/* 请求走本地网关的同源代理，且云端换地址自动跟随。
"""
import argparse
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
AUTH_ASSETS = ROOT / "model-backend" / "app" / "admin_ui" / "auth" / "assets"


def detect_origin() -> str:
    for path in sorted(AUTH_ASSETS.glob("index-*.js")):
        m = re.search(r"VITE_API_BASE_URL:`([^`]+)`", path.read_text(encoding="utf-8"))
        if m and m.group(1).startswith(("http://", "https://")):
            return m.group(1).rstrip("/")
    return ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--origin", default="", help="要移除的绝对 API 地址（默认自动从产物中识别）")
    args = ap.parse_args()
    if not AUTH_ASSETS.is_dir():
        print(f"目录不存在: {AUTH_ASSETS}", file=sys.stderr)
        return 1
    origin = args.origin.rstrip("/") or detect_origin()
    if not origin:
        print("未检测到硬编码绝对地址，无需处理")
        return 0
    total = 0
    for path in sorted(AUTH_ASSETS.glob("*.js")):
        text = path.read_text(encoding="utf-8")
        if origin in text:
            path.write_text(text.replace(origin, ""), encoding="utf-8")
            print(f"{path.name}: 同源化完成")
            total += 1
    print(f"完成，移除地址 {origin}，处理 {total} 个文件")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
