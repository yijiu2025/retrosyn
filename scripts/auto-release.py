#!/usr/bin/env python3
"""RetroSyn 正式版自动发布工具。

发版确认制：每次发版前必须先向用户确认版本号，得到明确确认后才执行本脚本；
不设定时巡检，不因普通 push 自动发版。

规则（与既有 CI 一致）：
- 只有打了 vX.Y.Z tag 的大更新才发布正式 Release；普通 main push 不触发同步。
- 创建正式 Release 后，CoreFlow / oauth-web 各自的 publish workflow 自动构建并
  回写到 retrosyn-backend 的 release/admin 或 release/auth，再由 Webhook 自动部署。
- Token 从本机 git credential manager 读取，不落盘、不回显。

用法：
  python auto-release.py                 # 巡检所有已配置仓库，自动补发未发布的正式版
  python auto-release.py --repo <path>   # 只处理指定仓库的最新 tag
  python auto-release.py --repo <path> --tag v3.0.3
  python auto-release.py --dry-run       # 只列出待发布版本，不创建
"""

import argparse
import json
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

REPOS = [
    Path("C:/Users/22701/Desktop/nodeServers"),       # yijiu2025/CoreFlow
    Path("C:/Users/22701/Desktop/nodeServers/oauth21"),  # yijiu2025/oauth-web
]
TAG_RE = re.compile(r"^v\d+\.\d+\.\d+$")
API = "https://api.github.com"


def git(repo: Path, *args: str) -> str:
    return subprocess.check_output(
        ["git", *args], cwd=str(repo), stderr=subprocess.DEVNULL, text=True
    ).strip()


def get_token() -> str:
    data = "protocol=https\nhost=github.com\n\n"
    out = subprocess.check_output(
        ["git", "credential", "fill"], input=data, text=True, stderr=subprocess.DEVNULL
    )
    for line in out.splitlines():
        if line.startswith("password="):
            token = line[len("password="):].strip()
            if token:
                return token
    raise RuntimeError("未找到 GitHub 凭据，请先执行 git push 登录一次")


def api(token: str, method: str, path: str, body: dict | None = None):
    url = API + path
    payload = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        url,
        data=payload,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "retrosyn-auto-release",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise RuntimeError(f"GitHub API {method} {path} 失败: HTTP {e.code} {e.reason}") from e


def repo_slug(repo: Path) -> str:
    remote = git(repo, "remote", "get-url", "origin")
    m = re.search(r"github\.com[:/]([^/]+/[^/.]+?)(?:\.git)?$", remote)
    if not m:
        raise RuntimeError(f"无法解析仓库名: {remote}")
    return m.group(1)


def tags(repo: Path) -> list[str]:
    return [t for t in git(repo, "tag", "--sort=-v:refname").splitlines() if TAG_RE.match(t)]


def check_ancestry(repo: Path, tag: str) -> None:
    """确保 tag 对应的提交在 main 分支上，避免把旧/临时分支 tag 误发为正式版。"""
    subprocess.check_call(
        ["git", "merge-base", "--is-ancestor", f"{tag}^{{commit}}", "main"],
        cwd=str(repo),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def commit_note(repo: Path, tag: str) -> str:
    return git(repo, "log", "-1", "--format=%s", tag)


def publish_one(token: str, repo: Path, tag: str, dry_run: bool) -> str:
    slug = repo_slug(repo)
    check_ancestry(repo, tag)
    existing = api(token, "GET", f"/repos/{slug}/releases/tags/{tag}")
    if existing and not existing.get("draft"):
        return f"SKIP    {slug} {tag} 已有正式 Release"

    title = f"{tag} {commit_note(repo, tag)}"
    body = f"自动发布正式版 {tag}。\n\n变更提交：{commit_note(repo, tag)}"
    if dry_run:
        return f"DRYRUN  {slug} {tag} -> {title}"

    if existing and existing.get("draft"):
        res = api(token, "PATCH", f"/repos/{slug}/releases/{existing['id']}", {
            "draft": False, "prerelease": False, "name": title, "body": body
        })
    else:
        res = api(token, "POST", f"/repos/{slug}/releases", {
            "tag_name": tag, "name": title, "body": body,
            "draft": False, "prerelease": False
        })
    return f"PUBLISH {slug} {tag} -> {res.get('html_url')}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", type=Path, help="指定仓库路径")
    ap.add_argument("--tag", help="指定版本 tag（需与 --repo 同用）")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    repos = [args.repo.resolve()] if args.repo else REPOS
    if args.tag and not args.repo:
        ap.error("--tag 需与 --repo 同用")

    token = get_token()
    published = 0
    for repo in repos:
        if not repo.is_dir():
            print(f"MISSING {repo}")
            continue
        targets = [args.tag] if args.tag else tags(repo)[:1]
        for tag in targets:
            try:
                line = publish_one(token, repo, tag, args.dry_run)
                print(line)
                if line.startswith("PUBLISH"):
                    published += 1
            except subprocess.CalledProcessError:
                print(f"SKIP    {repo_slug(repo)} {tag} 不在 main 分支上")
            except Exception as e:
                print(f"ERROR   {repo} {tag}: {e}", file=sys.stderr)
                return 1
    print(f"DONE: 新发布 {published} 个正式版")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
