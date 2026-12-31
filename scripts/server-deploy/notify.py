#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""RetroSyn 部署告警通知器（Python 3.6+，零第三方依赖）。

用法（由 webhook-server.js / watchdog.py 调用）：
  notify.py fail    --sha <sha> --commit <msg> --source webhook|watchdog --detail <text>
  notify.py recover --sha <sha> --commit <msg>
  notify.py gaveup  --sha <sha> --commit <msg> --detail <text>
  notify.py rollback --sha <sha> --commit <desc>
  notify.py test

环境：
  RETROSIN_ALERT_ENV 指向 alert.env（默认 /opt/retrosyn-deploy/alert.env）
  alert.env 内容：
    ALERT_ENABLED=1|0
    ALERT_TO=a@b.com,c@d.com
    SMTP_ENV_FILE=/opt/retrosyn-backend/.env.production   # 可选
SMTP 凭据从后端 .env.production 的 SMTP_* 读取（不复制密码）。
"""
import json
import os
import smtplib
import socket
import ssl
import sys
import time
from email.header import Header
from email.mime.text import MIMEText
from email.utils import formatdate, make_msgid

DEP = "/opt/retrosyn-deploy"
STATE_FILE = os.path.join(DEP, "alert-state.json")
LOG_FILE = os.path.join(DEP, "notify.log")
ALERT_ENV = os.environ.get("RETROSIN_ALERT_ENV", os.path.join(DEP, "alert.env"))
DEFAULT_SMTP_ENV = "/opt/retrosyn-backend/.env.production"


def log(msg):
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write("[%s] notify: %s\n" % (time.strftime("%Y-%m-%dT%H:%M:%S%z"), msg))
    except Exception:
        pass


def read_env(path):
    out = {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                v = v.strip()
                if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                    v = v[1:-1]
                out[k.strip()] = v
    except Exception as e:
        log("read_env %s failed: %s" % (path, e))
    return out


def load_state():
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            d = json.load(f)
            return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def save_state(d):
    try:
        tmp = STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=2)
        os.replace(tmp, STATE_FILE)
    except Exception as e:
        log("save_state failed: %s" % e)


def parse_args(argv):
    kind = argv[1] if len(argv) > 1 else ""
    kv = {}
    i = 2
    while i < len(argv):
        a = argv[i]
        if a.startswith("--") and i + 1 < len(argv):
            kv[a[2:]] = argv[i + 1]
            i += 2
        else:
            i += 1
    return kind, kv


def send_mail(subject, body):
    alert_cfg = read_env(ALERT_ENV)
    if str(alert_cfg.get("ALERT_ENABLED", "0")).strip() not in ("1", "true", "True", "yes"):
        log("skip send (ALERT_ENABLED off)")
        return False, "disabled"
    to_list = [x.strip() for x in alert_cfg.get("ALERT_TO", "").split(",") if x.strip()]
    if not to_list:
        log("skip send (ALERT_TO empty)")
        return False, "no-recipient"
    smtp_env = read_env(alert_cfg.get("SMTP_ENV_FILE") or DEFAULT_SMTP_ENV)
    host = smtp_env.get("SMTP_SERVER", "")
    try:
        port = int(smtp_env.get("SMTP_PORT", "465"))
    except ValueError:
        port = 465
    user = smtp_env.get("SMTP_USER", "")
    pwd = smtp_env.get("SMTP_PASSWORD", "")
    sender = smtp_env.get("SMTP_FROM", "") or user
    use_ssl = str(smtp_env.get("SMTP_USE_SSL", "true")).strip().lower() in ("1", "true", "yes")
    if not host or not user or not pwd:
        log("skip send (SMTP not configured in %s)" % (alert_cfg.get("SMTP_ENV_FILE") or DEFAULT_SMTP_ENV))
        return False, "smtp-not-configured"

    msg = MIMEText(body, "plain", "utf-8")
    msg["Subject"] = Header(subject, "utf-8")
    msg["From"] = sender
    msg["To"] = ", ".join(to_list)
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain="retrosyn.local")

    last_err = ""
    for attempt in range(3):
        try:
            if use_ssl:
                ctx = ssl.create_default_context()
                s = smtplib.SMTP_SSL(host, port, timeout=15, context=ctx)
            else:
                s = smtplib.SMTP(host, port, timeout=15)
                s.starttls(context=ssl.create_default_context())
            try:
                s.login(user, pwd)
                s.sendmail(sender, to_list, msg.as_string())
            finally:
                try:
                    s.quit()
                except Exception:
                    pass
            log("sent '%s' -> %s" % (subject, ",".join(to_list)))
            return True, "sent"
        except Exception as e:
            last_err = "%s: %s" % (type(e).__name__, e)
            log("send attempt %d failed: %s" % (attempt + 1, last_err))
            time.sleep(2 * (attempt + 1))
    return False, last_err


def short(sha):
    return (sha or "?")[:7]


def main():
    kind, kv = parse_args(sys.argv)
    state = load_state()
    now_iso = time.strftime("%Y-%m-%d %H:%M:%S %z")
    sha = kv.get("sha", "")
    commit = kv.get("commit", "")
    source = kv.get("source", "")
    detail = kv.get("detail", "")

    if kind == "test":
        ok, info = send_mail(
            "[RetroSyn] 部署告警通道测试",
            "这是一封来自 retrosyn-deploy 的测试邮件，用于确认部署失败告警链路可用。\n时间：%s\n主机：%s\n"
            % (now_iso, socket.gethostname()),
        )
        log("test result: %s %s" % (ok, info))
        return 0 if ok else 1

    if kind == "fail":
        # 同一 sha 的同一失败阶段只发一次；不同 sha 各自发一次
        if state.get("failing") and state.get("sha") == sha and state.get("stage") == "fail":
            log("dedupe fail %s" % short(sha))
            return 0
        ok, info = send_mail(
            "[RetroSyn] 部署失败 %s (%s)" % (short(sha), source or "deploy"),
            "云端后端自动部署失败，需要关注。\n\n"
            "提交：%s\nSHA：%s\n来源：%s\n时间：%s\n\n"
            "部署日志尾部：\n%s\n\n"
            "系统会自动重试（最多 3 次，间隔约 2 分钟）；重试成功或恢复后会再发一封恢复邮件。\n"
            "手动排查：ssh 服务器后执行 /usr/local/bin/retrosyn-deploy.sh %s\n"
            % (commit or "(无提交说明)", sha, source or "webhook", now_iso, detail or "(无日志)", sha),
        )
        state.update({"failing": True, "sha": sha, "commit": commit, "stage": "fail",
                      "first_fail_at": state.get("first_fail_at") or now_iso, "last_fail_at": now_iso})
        save_state(state)
        log("fail result: %s %s" % (ok, info))
        return 0 if ok else 1

    if kind == "gaveup":
        if state.get("failing") and state.get("sha") == sha and state.get("stage") == "gaveup":
            log("dedupe gaveup %s" % short(sha))
            return 0
        ok, info = send_mail(
            "[RetroSyn] 部署持续失败已放弃 %s" % short(sha),
            "云端后端自动部署重试多次后仍未成功，已停止自动重试，需要人工干预。\n\n"
            "提交：%s\nSHA：%s\n时间：%s\n\n"
            "部署日志尾部：\n%s\n\n"
            "手动排查：ssh 服务器后执行 /usr/local/bin/retrosyn-deploy.sh %s\n"
            % (commit or "(无提交说明)", sha, now_iso, detail or "(无日志)", sha),
        )
        state.update({"failing": True, "sha": sha, "commit": commit, "stage": "gaveup", "last_fail_at": now_iso})
        save_state(state)
        log("gaveup result: %s %s" % (ok, info))
        return 0 if ok else 1

    if kind == "rollback":
        ok, info = send_mail(
            "[RetroSyn] 已手动回退到 %s" % short(sha),
            "云端后端已执行手动回退。\n\n"
            "回退目标：%s\n说明：%s\n时间：%s\n当前线上版本：%s\n"
            "被回退版本已加回退锁，不会被自动重新部署；push 新提交或执行 retrosyn-rollback.sh --unpin 后解除。\n"
            % (sha, commit or "", now_iso, read_version() or "(未知)"),
        )
        log("rollback result: %s %s" % (ok, info))
        return 0 if ok else 1

    if kind == "recover":
        if not state.get("failing"):
            log("recover skip (not failing) %s" % short(sha))
            return 0
        prev_sha = state.get("sha", "")
        if prev_sha and prev_sha != sha:
            subj = "[RetroSyn] 部署已恢复至新提交 %s（此前 %s 失败）" % (short(sha), short(prev_sha))
        else:
            subj = "[RetroSyn] 部署已恢复 %s" % short(sha)
        ok, info = send_mail(
            subj,
            "云端后端自动部署已恢复成功。\n\n"
            "当前成功提交：%s\nSHA：%s\n此前失败提交：%s\n时间：%s\n当前线上版本：%s\n"
            % (commit or "(无提交说明)", sha, short(prev_sha), now_iso,
               (read_version() or "(未知)")),
        )
        state.update({"failing": False, "sha": sha, "commit": commit, "stage": "recovered",
                      "last_recover_at": now_iso})
        save_state(state)
        log("recover result: %s %s" % (ok, info))
        return 0 if ok else 1

    log("unknown kind: %s" % kind)
    return 2


def read_version():
    try:
        with open(os.path.join(DEP, "version"), "r", encoding="utf-8") as f:
            return f.read().strip()
    except Exception:
        return ""


if __name__ == "__main__":
    sys.exit(main())
