#!/usr/bin/env python3
"""更新固定公开地址 endpoint.json（换服务器时只跑这一条命令）。

更新标志已迁到模型服务仓库网页服务（GitHub Pages）：
  yijiu2025/retrosyn-infer → docs/public/endpoint.json
  → https://yijiu2025.github.io/retrosyn-infer/endpoint.json
本脚本同时把同一份内容写入旧根仓库 yijiu2025/retrosyn 的 endpoint.json（兼容仍读旧地址的前端/旧客户端）。

用法：
  python update-endpoint.py http://新服务器:5005
  python update-endpoint.py http://新服务器:5005 --admin http://新服务器:5007 --notice "已迁移服务器"

Token 从本机 git credential manager 读取，不落盘、不回显。
"""
import argparse
import datetime
import json
import subprocess
import urllib.parse
import urllib.request

OWNER = "yijiu2025"
API = "https://api.github.com"
#: 主目标：模型服务仓库 docs/public/endpoint.json，经 docs-pages 发布到
#: https://yijiu2025.github.io/retrosyn-infer/endpoint.json
PRIMARY = ("retrosyn-infer", "docs/public/endpoint.json")
#: 兼容镜像：旧根仓库 endpoint.json（前端 vite.config / 旧客户端仍读它）
LEGACY = ("retrosyn", "endpoint.json")
TARGETS = (PRIMARY, LEGACY)


def get_token() -> str:
    out = subprocess.check_output(
        ["git", "credential", "fill"],
        input="protocol=https\nhost=github.com\n\n",
        text=True,
        stderr=subprocess.DEVNULL,
    )
    for line in out.splitlines():
        if line.startswith("password="):
            token = line[len("password="):].strip()
            if token:
                return token
    raise RuntimeError("未找到 GitHub 凭据，请先执行 git push 登录一次")


def validate_origin(url: str) -> str:
    p = urllib.parse.urlparse(url.strip().rstrip("/"))
    if p.scheme not in ("http", "https") or not p.netloc or p.username or p.password or p.path not in ("", "/") or p.query or p.fragment:
        raise ValueError("地址仅支持 http(s)://主机[:端口]，例如 http://103.236.82.211:5005")
    return f"{p.scheme}://{p.netloc}"


def api(token: str, method: str, path: str, body: dict | None = None):
    req = urllib.request.Request(
        API + path,
        data=json.dumps(body).encode("utf-8") if body is not None else None,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "retrosyn-endpoint-updater",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("api_base", help="新的云端 API 地址，例如 http://103.236.82.211:5005")
    ap.add_argument("--admin", default="", help="新的管理后台地址（可选）")
    ap.add_argument("--notice", default="", help="下发给客户端的公告（可选）")
    ap.add_argument("--release-version", default="", help="发布新版本号（如 0.3.1），用于 App/后台更新提示")
    ap.add_argument("--release-notes", default="", help="版本更新说明")
    ap.add_argument("--release-url", default="", help="安装包下载地址（https）")
    ap.add_argument("--release-sha256", default="", help="安装包 SHA-256（自动更新强制校验；留空则跳过校验）")
    ap.add_argument("--release-size", default="", help="安装包大小（如 13.6 MB 或字节数，管理后台更新页显示，可选）")
    ap.add_argument("--release-min-version", default="", help="最低可用版本，低于它的旧版会被标记为强制更新")
    ap.add_argument("--release-force", action="store_true", help="标记为强制更新")
    args = ap.parse_args()

    api_base = validate_origin(args.api_base)
    admin_base = validate_origin(args.admin) if args.admin else api_base.replace(":5005", ":5007")
    oauth_base = api_base + "/api/oauth2.1"
    now = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).isoformat(timespec="seconds")

    token = get_token()
    for repo, rel_path in TARGETS:
        gh_path = f"/repos/{OWNER}/{repo}/contents/{rel_path}"
        try:
            current = api(token, "GET", gh_path + "?ref=main")
            cfg = json.loads(__import__("base64").b64decode(current["content"]).decode("utf-8"))
            sha = current["sha"]
        except Exception:
            cfg, sha = {}, None
        if not isinstance(cfg, dict):
            cfg = {}

        cfg.update({
            "version": 1,
            "updated_at": now,
            "api_base": api_base,
            "oauth_base": oauth_base,
            "admin_base": admin_base,
            "notice": args.notice,
        })
        if args.release_version:
            prev = cfg.get("release") if isinstance(cfg.get("release"), dict) else {}
            cfg["release"] = {
                "version": args.release_version.lstrip("vV"),
                "min_version": args.release_min_version or prev.get("min_version", ""),
                "published_at": now,
                "notes": args.release_notes,
                "download_url": args.release_url,
                "sha256": args.release_sha256.strip().lower(),
                "size": args.release_size.strip() or prev.get("size", ""),
                "force": bool(args.release_force),
                "channel": "stable",
            }
        content = __import__("base64").b64encode(json.dumps(cfg, ensure_ascii=False, indent=2).encode("utf-8")).decode("ascii")
        body = {
            "message": f"chore: 更新地址/版本至 {api_base}" + (f" v{args.release_version}" if args.release_version else ""),
            "content": content,
            "branch": "main",
        }
        if sha:
            body["sha"] = sha
        api(token, "PUT", gh_path, body)
        if repo == "retrosyn-infer":
            print(f"已更新（主源）：https://{OWNER}.github.io/retrosyn-infer/endpoint.json")
        else:
            print(f"已同步（兼容）：https://{OWNER}.github.io/{repo}/{rel_path}")
    print(f"api_base={api_base}  oauth_base={oauth_base}  admin_base={admin_base}")


if __name__ == "__main__":
    main()
