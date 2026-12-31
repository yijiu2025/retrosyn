#!/usr/bin/env bash
# 按 GitHub Webhook 指定的 commit SHA 部署，不主动轮询。
# 用法: retrosyn-deploy.sh <40位SHA>   或不传参手动部署 origin/main
set -Eeuo pipefail
REPO="https://github.com/yijiu2025/retrosyn-backend.git"
REPO_FALLBACK="https://ghproxy.net/https://github.com/yijiu2025/retrosyn-backend.git"
BRANCH=main
SRC=/opt/retrosyn-src
APP=/opt/retrosyn-backend
DEP=/opt/retrosyn-deploy
ADMIN_ROOT=/opt/retrosyn-admin
LOG=$DEP/deploy.log
LOCK=$DEP/.lock

mkdir -p "$DEP"
exec >>"$LOG" 2>&1
echo "===== $(date "+%F %T") webhook deploy ====="
exec 9>"$LOCK"
flock -n 9 || { echo "skip: another deploy running"; exit 0; }

cd "$SRC"
# 直连 GitHub 优先，网络不稳时回退到镜像；部署目标由 Webhook 传入的 40 位 SHA 校验，
# 内容哈希不对会直接失败，镜像无法注入未经提交的代码。
fetch_refs() {
  local url="$1" spec="$2"
  # 镜像缓存可能与本地浅克隆历史分叉，用 + 强制更新远程跟踪分支；
  # release/ 含打包产物（数 MB），服务器到 GitHub 带宽波动大，给足 600s。
  timeout 600 git fetch --depth 1 --force "$url" "+$spec"
}
if ! fetch_refs "$REPO" "$BRANCH:refs/remotes/origin/$BRANCH"; then
  echo "direct github fetch failed, fallback to mirror"
  fetch_refs "$REPO_FALLBACK" "$BRANCH:refs/remotes/origin/$BRANCH"
fi
if [ "$#" -ge 1 ]; then
  NEW="$1"
  if ! [[ "$NEW" =~ ^[0-9a-f]{40}$ ]]; then
    echo "REJECT: invalid sha $NEW"; exit 2
  fi
  if ! git cat-file -e "$NEW^{commit}" 2>/dev/null; then
    timeout 120 git fetch --depth 1 "$REPO" "$NEW" || \
      timeout 180 git fetch --depth 1 "$REPO_FALLBACK" "$NEW" || \
      { echo "REJECT: unknown sha $NEW"; exit 3; }
  fi
else
  NEW=$(git rev-parse "origin/$BRANCH")
fi
CUR=$(cat "$DEP/version" 2>/dev/null || echo "")
if [ "$NEW" = "$CUR" ] && [ -d "$APP/src" ]; then
  echo "up-to-date ($NEW)"; exit 0
fi
echo "deploying $CUR -> $NEW"
git checkout -f "$NEW"

PROTECT="^(.git|node_modules|logs|data|public|storage|.env.production|ecosystem.config.cjs|webapps|dist-deploy)$"
mapfile -t OLDFILES < <(ls -A "$APP" | grep -vE "$PROTECT" || true)
BK=$DEP/rollback-$(date +%Y%m%d-%H%M%S)
mkdir -p "$BK"
for item in "${OLDFILES[@]}"; do cp -a "$APP/$item" "$BK/"; done
echo "$CUR" > "$BK/.version"
rollback() {
  echo "ROLLBACK to $CUR"
  for item in $(ls -A "$BK" | grep -v "^.version$" || true); do
    rm -rf "$APP/$item"
    cp -a "$BK/$item" "$APP/$item"
  done
  /usr/local/bin/pm2 restart retrosyn-backend >/dev/null 2>&1 || true
}
trap rollback ERR
for item in "${OLDFILES[@]}"; do rm -rf "$APP/$item"; done
for item in $(ls -A "$SRC" | grep -vE "$PROTECT" || true); do
  cp -a "$SRC/$item" "$APP/$item"
done
# 正式环境剔除仅开发/打包/容器模板用的文件，不进入运行目录
DEV_ONLY=(
  .gitignore .env.example .env.docker.example Dockerfile docker-compose.yml .dockerignore
  .editorconfig .gitattributes .nvmrc .prettierignore .prettierrc.json
  eslint.config.js jsconfig.json nodemon.json start-dev.cmd start-prod.cmd
  README.md LICENSE deployment docker scripts/pack-deploy.mjs scripts/seed-admin-buttons.js
)
for item in "${DEV_ONLY[@]}"; do rm -rf "$APP/$item"; done
cd "$APP"
npm install --omit=dev --ignore-scripts --no-audit --no-fund
npm run migrate:prod
/usr/local/bin/pm2 restart retrosyn-backend
for i in $(seq 1 15); do
  if curl -fsS --max-time 3 http://127.0.0.1:8388/v1/health/ready | grep -q '"status":"ok"'; then
    break
  fi
  if [ "$i" = "15" ]; then echo "HEALTH_CHECK_FAILED"; exit 1; fi
  sleep 3
done

# 同步打包后的管理前端产物到独立静态站目录（不放进后端运行目录）。
# release/admin = scaffold 打包产物；release/auth = oauth21 登录页打包产物。
# 两者由 Nginx :5007 静态托管，与后端同仓库、同 Webhook 自动更新。
if [ -d "$APP/release/admin" ] && [ -d "$APP/release/auth" ]; then
  mkdir -p "$ADMIN_ROOT"
  rm -rf "$ADMIN_ROOT/admin.next"
  cp -a "$APP/release/admin" "$ADMIN_ROOT/admin.next"
  cp -a "$APP/release/auth" "$ADMIN_ROOT/admin.next/auth"
  if [ -d "$ADMIN_ROOT/admin" ]; then mv "$ADMIN_ROOT/admin" "$ADMIN_ROOT/admin.prev"; fi
  mv "$ADMIN_ROOT/admin.next" "$ADMIN_ROOT/admin"
  rm -rf "$ADMIN_ROOT/admin.prev"
  echo "ADMIN_STATIC_SYNC_OK"
fi
rm -rf "$APP/release"

echo "$NEW" > "$DEP/version"
echo "DEPLOY_OK $NEW"
ls -dt "$DEP"/rollback-* 2>/dev/null | tail -n +3 | xargs -r rm -rf
