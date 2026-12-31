#!/usr/bin/env bash
# RetroSyn 云端后端手动回退工具。
#   retrosyn-rollback.sh --list              列出最近成功部署过的版本（含当前）
#   retrosyn-rollback.sh --last              回退到上一个成功版本
#   retrosyn-rollback.sh --to <sha>          回退到指定历史版本（须在 good-history 中）
#   retrosyn-rollback.sh --to <sha> --force  回退到任意可 fetch 的 sha
#   retrosyn-rollback.sh --status            查看当前版本 / 回退锁 / 待处理部署
#   retrosyn-rollback.sh --unpin             解除回退锁（允许被回退提交重新自动部署）
# 回退成功后写入 rollback-pin.json，阻止 webhook/watchdog 再次把被回退的版本推上线；
# 直到你 push 一个新提交（部署成功会自动解除），或手动 --unpin。
set -Eeuo pipefail
DEP=/opt/retrosyn-deploy
APP=/opt/retrosyn-backend
GOOD_HISTORY=$DEP/good-history
ROLLBACK_PIN=$DEP/rollback-pin.json
DEPLOY_SCRIPT=/usr/local/bin/retrosyn-deploy.sh
NOTIFY_SCRIPT=$DEP/notify.py

if [ "$#" -lt 1 ]; then
  sed -n '2,11p' "$0" | sed 's/^# \{0,1\}//'
  exit 0
fi

case "$1" in
  --list)
    CUR=$(cat "$DEP/version" 2>/dev/null || true)
    [ -f "$GOOD_HISTORY" ] || { echo "（暂无成功部署历史）"; exit 0; }
    echo "当前版本: ${CUR:0:12}"
    echo "--- 最近成功部署（新→旧）---"
    tac "$GOOD_HISTORY" | head -15 | while IFS=' ' read -r d t sha msg; do
      d2=$(echo "$d $t" | sed 's/^/ /')
      mark="  "
      [ "$sha" = "$CUR" ] && mark="* "
      echo "${mark}${sha:0:12}  $d $t  ${msg:-}"
    done
    exit 0
    ;;
  --status)
    echo "当前版本: $(cat "$DEP/version" 2>/dev/null || echo '(未知)')"
    if [ -f "$ROLLBACK_PIN" ]; then
      echo "回退锁: 生效中"
      cat "$ROLLBACK_PIN"
    else
      echo "回退锁: 未启用"
    fi
    echo "待处理部署:"
    if [ -f "$DEP/pending.json" ] && [ -s "$DEP/pending.json" ]; then cat "$DEP/pending.json"; else echo "  [] （无）"; fi
    echo "最近 3 条通知日志:"
    tail -3 "$DEP/notify.log" 2>/dev/null || true
    exit 0
    ;;
  --unpin)
    rm -f "$ROLLBACK_PIN"
    echo "已解除回退锁（被回退的提交现在允许再次自动部署）。"
    exit 0
    ;;
  --last|--to)
    TARGET=""
    FORCE=0
    if [ "$1" = "--to" ]; then
      shift
      TARGET="${1:-}"
      [ "${2:-}" = "--force" ] && FORCE=1
    fi
    CUR=$(cat "$DEP/version" 2>/dev/null || true)
    if [ "$1" = "--last" ] || [ -z "$TARGET" ]; then
      # good-history 行格式：YYYY-MM-DD HH:MM:SS <sha> <msg...>；末行是当前版本，取最近的、sha 不等于当前的
      TARGET=$(tac "$GOOD_HISTORY" 2>/dev/null | awk -v cur="$CUR" '{ s=$3; gsub(/[^0-9a-f]/,"",s); if (length(s)==40 && s != cur) { print s; exit } }')
      [ -z "$TARGET" ] && { echo "找不到上一个成功版本（good-history 不足）"; exit 1; }
      echo "上一个成功版本: ${TARGET:0:12}"
    fi
    if [ "$FORCE" != "1" ]; then
      # good-history 行格式：date time sha msg...（sha 在第 3 列）
      if ! awk -v t="$TARGET" 'length($3)==40 && $3==t {found=1} END{exit !found}' "$GOOD_HISTORY" 2>/dev/null; then
        echo "目标 $TARGET 不在 good-history 中；确认要回退请加 --force"; exit 1
      fi
    fi
    if [ "$TARGET" = "$CUR" ]; then echo "目标已是当前线上版本 ${TARGET:0:12}，无需回退"; exit 0; fi
    echo "正在回退: ${CUR:0:12} -> ${TARGET:0:12} ..."
    # 记录回退时的远端 main，防止 watchdog 把刚回退掉的提交再补部署回来
    REMOTE_MAIN=$(git ls-remote https://github.com/yijiu2025/retrosyn-backend.git refs/heads/main 2>/dev/null | awk '{print $1}' || true)
    if RETROSIN_ALLOW_OLDER=1 "$DEPLOY_SCRIPT" "$TARGET"; then
      python3 - "$CUR" "$TARGET" "$REMOTE_MAIN" "$ROLLBACK_PIN" <<'EOF'
import json, sys, time
cur, target, remote, path = sys.argv[1:5]
pin = {
  "blocked_sha": cur,
  "remote_main": remote,
  "rolled_back_to": target,
  "rolled_back_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
  "note": "push 新提交（部署成功）或执行 retrosyn-rollback.sh --unpin 解除"
}
open(path, "w").write(json.dumps(pin, ensure_ascii=False, indent=2) + "\n")
EOF
      # 清掉被回退版本可能遗留的 pending，避免 watchdog 再去重试它
      python3 - "$DEP/pending.json" "$CUR" <<'EOF'
import json, sys, os
path, cur = sys.argv[1], sys.argv[2]
try:
    arr = json.load(open(path))
except Exception:
    arr = []
arr = [it for it in arr if it.get("sha") != cur]
open(path, "w").write(json.dumps(arr, ensure_ascii=False, indent=2) + "\n")
EOF
      if [ -x "$NOTIFY_SCRIPT" ]; then
        python3 "$NOTIFY_SCRIPT" rollback --sha "$TARGET" --commit "手动回退自 ${CUR:0:12}" || true
      fi
      echo "回退成功：线上版本 ${TARGET:0:12}；被回退版本 ${CUR:0:12} 已加锁（不会自动推回）。"
      echo "解除方式：push 新提交（成功部署自动解除），或执行 $0 --unpin"
      exit 0
    else
      echo "回退失败：部署脚本返回非 0，请查看 $DEP/deploy.log 末尾。"
      exit 1
    fi
    ;;
  *)
    echo "未知参数: $1"; sed -n '2,11p' "$0" | sed 's/^# \{0,1\}//'; exit 2
    ;;
esac
