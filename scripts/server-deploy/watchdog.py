#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""RetroSyn 部署 watchdog：webhook 丢失兜底 + 失败自动重试 + 恢复通知（Python 3.6+）。

由 systemd timer 每分钟执行一次（flock 防止自身重叠）：
1. 处理 pending.json：
   - state=running 且超过 STALE_RUNNING_S 未完成（webhook 进程被杀/卡死）→ 视为失败进入重试；
   - state=failed 且达到退避时间 → 重新执行 retrosyn-deploy.sh <sha>，最多 MAX_RETRIES 次；
   - 重试耗尽 → 发 gaveup 邮件；成功 → 移除 pending 并发 recover 邮件。
2. 兜底轮询：比较 GitHub main（ls-remote）与 /opt/retrosyn-deploy/version，
   若远端更新且 deploy.log 最近 90s 内无活动（说明 webhook 没来），主动触发一次部署。
3. 所有通知走 notify.py（同目录），失败只记 notify.log，不影响流程。
4. 回退锁（rollback-pin.json，由 retrosyn-rollback.sh 写入）：被锁定的提交不重试、不轮询补部署；
   远端 main 停在被回退提交时跳过 catch-up，等新提交或 --unpin 解除。
"""
import fcntl
import json
import os
import subprocess
import sys
import time

DEP = "/opt/retrosyn-deploy"
PENDING_FILE = os.path.join(DEP, "pending.json")
ROLLBACK_PIN = os.path.join(DEP, "rollback-pin.json")
DEPLOY_LOG = os.path.join(DEP, "deploy.log")
VERSION_FILE = os.path.join(DEP, "version")
DEPLOY_SCRIPT = "/usr/local/bin/retrosyn-deploy.sh"
NOTIFY_SCRIPT = os.path.join(DEP, "notify.py")
WATCHDOG_LOCK = os.path.join(DEP, ".watchdog.lock")
LOG_FILE = os.path.join(DEP, "notify.log")

REPO = "https://github.com/yijiu2025/retrosyn-backend.git"
REPO_FALLBACK = "https://ghproxy.net/https://github.com/yijiu2025/retrosyn-backend.git"
MAX_RETRIES = 3
RETRY_BASE_S = 120
STALE_RUNNING_S = 1200
POLL_IDLE_GUARD_S = 90
DEPLOY_TIMEOUT_S = 900


def log(msg):
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write("[%s] watchdog: %s\n" % (time.strftime("%Y-%m-%dT%H:%M:%S%z"), msg))
    except Exception:
        pass


def notify(kind, **params):
    if not os.path.exists(NOTIFY_SCRIPT):
        log("notify script missing")
        return
    args = ["/usr/bin/python3", NOTIFY_SCRIPT, kind]
    for k, v in params.items():
        if v is None:
            continue
        args += ["--" + k, str(v)]
    try:
        subprocess.run(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
    except Exception as e:
        log("notify %s failed: %s" % (kind, e))


def load_pending():
    try:
        with open(PENDING_FILE, "r", encoding="utf-8") as f:
            arr = json.load(f)
            return arr if isinstance(arr, list) else []
    except Exception:
        return []


def save_pending(arr):
    try:
        tmp = PENDING_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(arr, f, ensure_ascii=False, indent=2)
        os.replace(tmp, PENDING_FILE)
    except Exception as e:
        log("save_pending failed: %s" % e)


def read_version():
    try:
        with open(VERSION_FILE, "r", encoding="utf-8") as f:
            return f.read().strip()
    except Exception:
        return ""


def read_pin():
    try:
        with open(ROLLBACK_PIN, "r", encoding="utf-8") as f:
            d = json.load(f)
            return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def is_pinned(sha, pin):
    """被手动回退锁定的提交（或等于回退时远端 main 的提交）不再自动部署。"""
    if not pin or not sha:
        return False
    blocked = pin.get("blocked_sha") or ""
    remote_main = pin.get("remote_main") or ""
    return sha in (blocked, remote_main)


def log_mtime():
    try:
        return os.path.getmtime(DEPLOY_LOG)
    except Exception:
        return 0.0


def deploy_tail(limit=14):
    try:
        with open(DEPLOY_LOG, "r", encoding="utf-8", errors="replace") as f:
            text = f.read()
        idx = text.rfind("===== ")
        seg = text[idx:] if idx >= 0 else text[-4000:]
        lines = [ln for ln in seg.splitlines() if ln.strip()]
        return "\n".join(lines[-limit:])
    except Exception:
        return ""


def run_deploy(sha):
    """同步执行部署脚本，返回 (ok, detail)。部署脚本自身把输出追加到 deploy.log。
    detail 里若含 'skip: another deploy running' 表示另一部署正在跑（flock 占用），调用方应按「跳过」处理；
    含 'superseded by origin/' 表示拿到锁时该提交已被更新的 main 取代，应丢弃 pending 交给最新 main。"""
    try:
        p = subprocess.run([DEPLOY_SCRIPT, sha], stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, timeout=DEPLOY_TIMEOUT_S)
        rc = p.returncode
    except subprocess.TimeoutExpired:
        return False, "deploy timeout after %ds" % DEPLOY_TIMEOUT_S
    except Exception as e:
        return False, "spawn deploy failed: %s" % e
    ver = read_version()
    detail = deploy_tail()
    ok = rc == 0 and ver == sha
    if rc != 0:
        detail = "exit=%s\n%s" % (rc, detail)
    return ok, detail


def remote_main():
    for url in (REPO, REPO_FALLBACK):
        try:
            p = subprocess.run(["git", "ls-remote", url, "refs/heads/main"],
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=25)
            out = p.stdout.decode("utf-8", "replace").strip()
            if out:
                return out.split()[0]
        except Exception:
            continue
    return ""


def main():
    lock = open(WATCHDOG_LOCK, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except Exception:
        return 0  # 上一轮还在跑

    pending = load_pending()
    version = read_version()
    now = time.time()

    # 远端已部署完成的旧 pending 直接清掉（被后续提交覆盖）
    for it in list(pending):
        if it.get("sha") == version and it.get("state") == "running":
            pending.remove(it)
    if pending:
        save_pending(pending)

    # --- 1) 处理失败重试 ---
    pin = read_pin()
    changed = False
    for it in list(pending):
        state = it.get("state")
        sha = it.get("sha", "")
        if not sha:
            continue
        if state == "gaveup":
            continue
        # 已被手动回退锁定：不重试、不再自动部署
        if is_pinned(sha, pin):
            pending.remove(it)
            changed = True
            log("pinned, drop pending %s" % sha[:7])
            continue
        if sha == version:
            # 线上已是该提交：之前的 failed 标记（例如并发锁旧记录）直接清掉
            pending.remove(it)
            changed = True
            log("drop pending %s (already at version)" % sha[:7])
            continue
        due = False
        if state == "failed":
            retries = int(it.get("retries", 0))
            last_at = float(it.get("last_ts") or it.get("at") or 0)
            delay = RETRY_BASE_S * (2 ** min(retries, 4))
            if retries >= MAX_RETRIES:
                if it.get("stage") != "gaveup":
                    it["stage"] = "gaveup"
                    it["state"] = "gaveup"
                    changed = True
                    log("gaveup %s after %d retries" % (sha[:7], retries))
                    notify("gaveup", sha=sha, commit=it.get("commit_msg", ""), detail=it.get("last_error", ""))
                continue
            if now - last_at >= delay:
                due = True
        elif state == "running":
            at = float(it.get("at") or 0)
            if at and now - at >= STALE_RUNNING_S:
                it["state"] = "failed"
                it["retries"] = int(it.get("retries", 0))
                it["last_error"] = "stale running since %s" % it.get("received_at", "")
                it["last_ts"] = now
                changed = True
                log("stale running %s -> failed" % sha[:7])
                notify("fail", sha=sha, commit=it.get("commit_msg", ""), source="watchdog",
                       detail=it.get("last_error", ""))
        if not due:
            continue
        # 远端 main 已经换了别的提交：旧失败 sha 被后续提交取代，不再重试（避免把线上版本降回去）
        remote_for_retry = remote_main()
        if remote_for_retry and remote_for_retry != sha and read_version() != sha:
            pending.remove(it)
            changed = True
            log("superseded %s (remote main=%s), drop pending" % (sha[:7], remote_for_retry[:7]))
            continue
        it["retries"] = int(it.get("retries", 0)) + 1
        log("retry %s attempt %d" % (sha[:7], it["retries"]))
        ok, detail = run_deploy(sha)
        it["last_ts"] = time.time()
        it["last_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        if ok:
            pending.remove(it)
            changed = True
            log("retry ok %s" % sha[:7])
            notify("recover", sha=sha, commit=it.get("commit_msg", ""))
        elif "superseded by origin/" in detail or "up-to-date (" in detail:
            # 拿到锁时该提交已被更新的 main 取代（或已是最新版本）：不是失败，丢弃 pending 交给后续提交
            pending.remove(it)
            changed = True
            log("retry superseded/already %s, drop pending" % sha[:7])
        elif "skip: another deploy running" in detail:
            # 被另一部署占用：不算失败，等下一轮
            it["retries"] = max(0, int(it.get("retries", 0)) - 1)
            changed = True
            log("retry skipped (lock busy) %s" % sha[:7])
        elif "BLOCKED by rollback-pin" in detail:
            pending.remove(it)
            changed = True
            log("retry blocked by rollback-pin %s" % sha[:7])
        else:
            it["state"] = "failed"
            it["stage"] = "fail"
            it["last_error"] = detail[-3000:]
            changed = True
            log("retry failed %s" % sha[:7])
            notify("fail", sha=sha, commit=it.get("commit_msg", ""), source="watchdog-retry",
                   detail=detail[-3000:])
    if changed:
        save_pending(pending)

    # --- 2) webhook 丢失兜底：远端 main 领先且 deploy.log 近期无活动 ---
    remote = remote_main()
    version = read_version()
    pin = read_pin()
    if remote and remote != version:
        if is_pinned(remote, pin):
            # 手动回退锁生效：远端 main 仍停在被回退的提交，不要自作主张补部署
            if int(time.time()) % 600 < 60:
                log("poll catch-up skipped: %s pinned by rollback" % remote[:7])
        else:
            pending = load_pending()
            known = {it.get("sha") for it in pending}
            idle = now - log_mtime() >= POLL_IDLE_GUARD_S
            if remote not in known and idle:
                log("poll catch-up deploy %s (version=%s)" % (remote[:7], version[:7] or "-"))
                entry = {"sha": remote, "delivery": "", "commit_msg": "(watchdog 轮询发现 webhook 丢失)",
                         "received_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "at": time.time(),
                         "state": "running", "retries": 0}
                pending.append(entry)
                save_pending(pending)
                ok, detail = run_deploy(remote)
                entry["last_ts"] = time.time()
                entry["last_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
                if ok:
                    pending = [it for it in load_pending() if it.get("sha") != remote]
                    save_pending(pending)
                    log("poll catch-up ok %s" % remote[:7])
                    notify("recover", sha=remote, commit=entry["commit_msg"])
                elif "superseded by origin/" in detail or "up-to-date (" in detail:
                    pending = [it for it in load_pending() if it.get("sha") != remote]
                    save_pending(pending)
                    log("poll catch-up superseded/already %s" % remote[:7])
                    notify("recover", sha=remote, commit=entry["commit_msg"])
                elif "skip: another deploy running" in detail:
                    pending = [it for it in load_pending() if it.get("sha") != remote]
                    save_pending(pending)
                    log("poll catch-up skipped (lock busy) %s" % remote[:7])
                elif "BLOCKED by rollback-pin" in detail:
                    pending = [it for it in load_pending() if it.get("sha") != remote]
                    save_pending(pending)
                    log("poll catch-up blocked by rollback-pin %s" % remote[:7])
                else:
                    entry["state"] = "failed"
                    entry["stage"] = "fail"
                    entry["last_error"] = detail[-3000:]
                    save_pending(pending)
                    log("poll catch-up failed %s" % remote[:7])
                    notify("fail", sha=remote, commit=entry["commit_msg"], source="watchdog-poll",
                           detail=detail[-3000:])
    elif remote == version:
        # 最新 main 已在线上：清掉被后续提交覆盖的旧 pending；若告警态未恢复则补发恢复邮件
        pending = load_pending()
        stale = [it for it in pending if it.get("sha") != version]
        if stale:
            save_pending([it for it in pending if it.get("sha") == version])
            log("drop stale pending %s (version=%s)" % (
                ",".join(it.get("sha", "?")[:7] for it in stale), version[:7]))
            if not is_pinned(version, pin):
                notify("recover", sha=version, commit="(webhook 轮询确认线上版本)")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        log("fatal: %s" % e)
        sys.exit(1)
