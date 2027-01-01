#!/usr/bin/env bash
# 按 GitHub Webhook 指定的 commit SHA 部署，不主动轮询；失败自动回滚上一版本。
# 用法: retrosyn-deploy.sh <40位SHA>   或不传参手动部署 origin/main
# 演练钩子（生产不设置）: RETROSIN_DEPLOY_SELFTEST_FAIL=1 在健康检查前注入失败以验证自动回滚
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
GOOD_HISTORY=$DEP/good-history
ROLLBACK_PIN=$DEP/rollback-pin.json

mkdir -p "$DEP"
exec >>"$LOG" 2>&1
echo "===== $(date "+%F %T") webhook deploy ====="
exec 9>"$LOCK"
# 并发部署不丢提交：flock 被占用时不立即退出，而是等待持锁方的部署结束（正常一次部署约 30~90s）。
# 最多等待 LOCK_WAIT_S 秒；拿到锁后由脚本自身的 up-to-date 检查去重，若已是最新版本则直接跳过。
LOCK_WAIT_S="${RETROSIN_LOCK_WAIT_S:-600}"
if ! flock -w "$LOCK_WAIT_S" 9; then
  echo "skip: another deploy running (lock wait timeout ${LOCK_WAIT_S}s)"
  exit 6
fi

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

# 拿到锁后目标提交可能已被更新的 main 取代（并发/乱序投递），默认不把旧提交部署回去；
# 回滚脚本（retrosyn-rollback.sh）通过 RETROSIN_ALLOW_OLDER=1 允许部署历史版本。
if [ "${RETROSIN_ALLOW_OLDER:-0}" != "1" ]; then
  REMOTE_HEAD=$(git rev-parse "origin/$BRANCH" 2>/dev/null || true)
  if [ -n "$REMOTE_HEAD" ] && [ "$NEW" != "$REMOTE_HEAD" ]; then
    echo "skip: $NEW superseded by origin/$BRANCH ($REMOTE_HEAD)"
    exit 0
  fi
fi

# 回退锁生效中：阻断被回退提交的自动（重新）部署，避免 watchdog/webhook 又把它推上去
if [ -f "$ROLLBACK_PIN" ]; then
  PIN_SHA=$(python3 -c "import json;print(json.load(open('$ROLLBACK_PIN')).get('blocked_sha',''))" 2>/dev/null || true)
  if [ -n "$PIN_SHA" ] && [ "$PIN_SHA" = "$NEW" ]; then
    echo "BLOCKED by rollback-pin: $NEW 已手动回退，跳过自动部署（push 新提交或执行 retrosyn-rollback.sh --unpin 解除）"
    exit 4
  fi
fi

CUR=$(cat "$DEP/version" 2>/dev/null || echo "")
if [ "$NEW" = "$CUR" ] && [ -d "$APP/src" ] && [ "${RETROSIN_DEPLOY_SELFTEST_FAIL:-0}" = "0" ]; then
  echo "up-to-date ($NEW)"; exit 0
fi
if [ "$NEW" = "$CUR" ] && [ "${RETROSIN_DEPLOY_SELFTEST_FAIL:-0}" != "0" ]; then
  echo "SELFTEST: ignoring up-to-date to exercise rollback"
fi
echo "deploying $CUR -> $NEW"
git checkout -f "$NEW"

PROTECT="^(.git|node_modules|logs|data|public|storage|.env.production|ecosystem.config.cjs|webapps|dist-deploy)$"
mapfile -t OLDFILES < <(ls -A "$APP" | grep -vE "$PROTECT" || true)
BK=$DEP/rollback-$(date +%Y%m%d-%H%M%S)
mkdir -p "$BK"
for item in "${OLDFILES[@]}"; do cp -a "$APP/$item" "$BK/"; done
echo "$CUR" > "$BK/.version"

# 失败自动回滚：恢复旧文件 + 重启 pm2 + 保持 version 指向旧版本；退出码 1 交给 webhook/watchdog 通知与重试。
# 注意：bash 的 ERR trap 不会在显式 exit 1 时触发，因此健康检查失败处必须显式调用 do_rollback。
do_rollback() {
  local reason="${1:-deploy failed}"
  trap - ERR
  set +e
  echo "ROLLBACK to $CUR ($reason)"
  for item in $(ls -A "$BK" | grep -v "^.version$" || true); do
    rm -rf "$APP/$item"
    cp -a "$BK/$item" "$APP/$item"
  done
  /usr/local/bin/pm2 restart retrosyn-backend >/dev/null 2>&1 || true
  echo "DEPLOY_FAILED $NEW <- $CUR ($reason)"
  exit 1
}
trap 'do_rollback "command failed: ${BASH_COMMAND:0:100}"' ERR

# 自测钩子（复制前）：必须在 trap 生效后、写 OLDFILES 前注入，才能验证「半截包」回滚
if [ "${RETROSIN_DEPLOY_SELFTEST_FAIL:-0}" = "early" ]; then
  echo "SELFTEST: simulated failure before file copy (old app dir still intact)"
  false
fi

for item in "${OLDFILES[@]}"; do rm -rf "$APP/$item"; done
for item in $(ls -A "$SRC" | grep -vE "$PROTECT" || true); do
  cp -a "$SRC/$item" "$APP/$item"
done
# 自测钩子（模拟阶段）：RETROSIN_DEPLOY_SELFTEST_FAIL=phase 时在「已拷贝一半」阶段注入失败，验证自动回滚
if [ "${RETROSIN_DEPLOY_SELFTEST_FAIL:-0}" = "phase" ]; then
  echo "SELFTEST: simulated copy-phase failure (after stripping old files, before npm)"
  false
fi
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
# 自测钩子（健康检查前）：RETROSIN_DEPLOY_SELFTEST_FAIL=1 模拟失败（真实回滚 + 重启旧版）
if [ "${RETROSIN_DEPLOY_SELFTEST_FAIL:-0}" = "1" ]; then
  echo "SELFTEST: simulated failure before health check"
  false
fi

for i in $(seq 1 15); do
  if curl -fsS --max-time 3 http://127.0.0.1:8388/v1/health/ready | grep -q '"status":"ok"'; then
    break
  fi
  if [ "$i" = "15" ]; then echo "HEALTH_CHECK_FAILED"; do_rollback "health check failed after retries"; fi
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
  # 预压缩文本资源：配合 5007 nginx 的 gzip_static on，每次发版自动刷新 .gz。
  # 内联实现（不依赖额外脚本文件同步）：只压文本类，图片/字体等已压缩格式跳过。
  while IFS= read -r -d '' f; do
    gzip -6 -n -c "$f" > "$f.gz.tmp" && mv -f "$f.gz.tmp" "$f.gz"
  done < <(find "$ADMIN_ROOT/admin.next" -type f \( -name '*.js' -o -name '*.css' -o -name '*.json' -o -name '*.svg' -o -name '*.html' -o -name '*.txt' -o -name '*.xml' -o -name '*.ico' \) -print0)
  if [ -d "$ADMIN_ROOT/admin" ]; then mv "$ADMIN_ROOT/admin" "$ADMIN_ROOT/admin.prev"; fi
  mv "$ADMIN_ROOT/admin.next" "$ADMIN_ROOT/admin"
  rm -rf "$ADMIN_ROOT/admin.prev"
  echo "ADMIN_STATIC_SYNC_OK"
fi
# 5007 nginx 配置入库幂等同步：仅当内容变化才写入，nginx -t 校验后 reload；
# 校验失败立即恢复备份并触发回滚，避免坏配置残留。
NGINX_CONF_SRC="$SRC/deployment/nginx/retrosyn-admin.conf"
NGINX_CONF_DST="/www/server/panel/vhost/nginx/retrosyn-admin.conf"
if [ -f "$NGINX_CONF_SRC" ] && [ -f "$NGINX_CONF_DST" ]; then
  if ! cmp -s "$NGINX_CONF_SRC" "$NGINX_CONF_DST"; then
    cp -p "$NGINX_CONF_DST" "$NGINX_CONF_DST.bak.deploy"
    cp "$NGINX_CONF_SRC" "$NGINX_CONF_DST"
    if ! nginx -t; then
      cp -p "$NGINX_CONF_DST.bak.deploy" "$NGINX_CONF_DST"
      echo "NGINX_CONF_FAILED"
      do_rollback "nginx -t failed after syncing retrosyn-admin.conf"
    fi
    nginx -s reload
    echo "NGINX_CONF_SYNC_OK"
  fi
fi
# 部署后链路探针：挑战页 chunk + /api 反代 + HTTP cookie 契约；失败即回滚本次部署。
PROBE="$SRC/deployment/nginx/probe_admin_link.py"
if [ -f "$PROBE" ] && [ -f "$NGINX_CONF_DST" ]; then
  python3 "$PROBE" --base http://127.0.0.1:5007 --conf "$NGINX_CONF_DST" || do_rollback "admin link probe failed"
  echo "ADMIN_LINK_PROBE_OK"
fi
rm -rf "$APP/release"

echo "$NEW" > "$DEP/version"
# 记录成功部署历史（供 retrosyn-rollback.sh --list / --last 使用），同一 sha 只保留最近一次（避免回退/重部署把旧记录堆叠）
MSG=$(git -C "$SRC" log -1 --format=%s "$NEW" 2>/dev/null | head -1 | tr -d '\r' || true)
grep -v " $NEW " "$GOOD_HISTORY" 2>/dev/null > "$GOOD_HISTORY.tmp" || true
printf '%s %s %s\n' "$(date '+%F %T')" "$NEW" "${MSG:-}" >> "$GOOD_HISTORY.tmp"
tail -n 50 "$GOOD_HISTORY.tmp" > "$GOOD_HISTORY"
rm -f "$GOOD_HISTORY.tmp"
# 成功部署即解除手动回退锁（新版本已上线，不再阻止自动部署）
rm -f "$ROLLBACK_PIN"
echo "DEPLOY_OK $NEW"
ls -dt "$DEP"/rollback-* 2>/dev/null | tail -n +3 | xargs -r rm -rf
