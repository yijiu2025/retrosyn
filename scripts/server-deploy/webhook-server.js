#!/usr/bin/env node
'use strict';
// GitHub push Webhook -> 按 SHA 触发本地部署脚本（零外部依赖）
//
// 相对最初版本新增：
// 1) 在本地记录每次投递的 sha（pending.json），供 watchdog 兜底补部署与恢复通知；
// 2) 子进程退出后读取退出码与 deploy.log 尾部，区分成功 / 失败 / 回滚；
// 3) 发信能力交给 retrosyn-notify（同目录 notify.py），避免 webhook 主流程被 SMTP 拖慢。
const http = require('node:http');
const fs = require('node:fs');
const crypto = require('node:crypto');
const { spawn, spawnSync } = require('node:child_process');

const DEP = '/opt/retrosyn-deploy';
const SECRET_FILE = DEP + '/webhook.secret';
const DELIVERY_FILE = DEP + '/deliveries';
const PENDING_FILE = DEP + '/pending.json';
const DEPLOY_LOG = DEP + '/deploy.log';
const DEPLOY_SCRIPT = '/usr/local/bin/retrosyn-deploy.sh';
const NOTIFY_SCRIPT = DEP + '/notify.py';
const NOTIFY_ENV = DEP + '/alert.env';
const NOTIFY_LOG = DEP + '/notify.log';
const HOST = '127.0.0.1';
const PORT = 9188;
const MAX_BODY = 2 * 1024 * 1024;

const secret = fs.readFileSync(SECRET_FILE, 'utf8').trim();
if (!secret) throw new Error('empty webhook secret');

let seen = new Set();
try {
  seen = new Set(fs.readFileSync(DELIVERY_FILE, 'utf8').split('\n').filter(Boolean));
} catch {}

function rememberDelivery(id) {
  seen.add(id);
  if (seen.size > 200) seen = new Set([...seen].slice(-200));
  fs.writeFileSync(DELIVERY_FILE, [...seen].join('\n') + '\n', { mode: 0o600 });
}

function logLine(msg) {
  try {
    fs.appendFileSync(NOTIFY_LOG, `[${new Date().toISOString()}] webhook: ${msg}\n`);
  } catch {}
}

/** 读取 pending.json（失败返回 []） */
function readPending() {
  try {
    const arr = JSON.parse(fs.readFileSync(PENDING_FILE, 'utf8'));
    return Array.isArray(arr) ? arr : [];
  } catch {
    return [];
  }
}

/** 写 pending.json（原子写：先写临时文件再 rename，避免并发读到半截 JSON） */
function writePending(list) {
  try {
    const tmp = PENDING_FILE + '.tmp';
    fs.writeFileSync(tmp, JSON.stringify(list, null, 2) + '\n', { mode: 0o600 });
    fs.renameSync(tmp, PENDING_FILE);
  } catch (e) {
    logLine('writePending failed: ' + e.message);
  }
}

function pendingUpsert(entry) {
  const list = readPending().filter(it => it.sha !== entry.sha);
  list.push(entry);
  if (list.length > 100) list.splice(0, list.length - 100);
  writePending(list);
}

function pendingRemove(sha) {
  writePending(readPending().filter(it => it.sha !== sha));
}

/** 调用 notify.py（同步、带超时；失败只记日志，不影响 webhook 响应） */
function notify(kind, params, timeoutMs = 15000) {
  if (!fs.existsSync(NOTIFY_SCRIPT)) return;
  const args = [NOTIFY_SCRIPT, kind];
  for (const [k, v] of Object.entries(params || {})) {
    if (v === undefined || v === null) continue;
    args.push('--' + k, String(v));
  }
  try {
    const r = spawnSync('/usr/bin/python3', args, {
      timeout: timeoutMs,
      env: { ...process.env, RETROSIN_ALERT_ENV: NOTIFY_ENV },
      stdio: ['ignore', 'pipe', 'pipe']
    });
    if (r.stdout && r.stdout.length) logLine('notify stdout: ' + r.stdout.toString().trim().slice(0, 300));
    if (r.stderr && r.stderr.length) logLine('notify stderr: ' + r.stderr.toString().trim().slice(0, 300));
  } catch (e) {
    logLine('notify spawn failed: ' + e.message);
  }
}

/** 取 deploy.log 中最后一次部署段（从最后一个 "webhook deploy ===" 到行尾） */
function readDeployTail() {
  try {
    const text = fs.readFileSync(DEPLOY_LOG, 'utf8');
    const idx = text.lastIndexOf('===== ');
    const slice = idx >= 0 ? text.slice(idx) : text.slice(-4000);
    const lines = slice.split('\n').filter(Boolean);
    return lines.slice(-14).join('\n');
  } catch {
    return '';
  }
}

function send(res, code, body) {
  const payload = JSON.stringify(body);
  res.writeHead(code, { 'content-type': 'application/json; charset=utf-8' });
  res.end(payload);
}

const server = http.createServer((req, res) => {
  if (req.method === 'GET' && req.url === '/healthz') {
    return send(res, 200, { ok: true });
  }
  if (req.method !== 'POST' || req.url.split('?')[0] !== '/') {
    return send(res, 404, { ok: false, error: 'not found' });
  }
  const sig = String(req.headers['x-hub-signature-256'] || '');
  if (!sig.startsWith('sha256=')) {
    return send(res, 401, { ok: false, error: 'missing signature' });
  }
  const chunks = [];
  let size = 0;
  req.on('data', (chunk) => {
    size += chunk.length;
    if (size > MAX_BODY) {
      req.destroy();
      return;
    }
    chunks.push(chunk);
  });
  req.on('end', () => {
    const raw = Buffer.concat(chunks);
    const expected = 'sha256=' + crypto.createHmac('sha256', secret).update(raw).digest('hex');
    const a = Buffer.from(sig);
    const b = Buffer.from(expected);
    if (a.length !== b.length || !crypto.timingSafeEqual(a, b)) {
      return send(res, 401, { ok: false, error: 'bad signature' });
    }
    if (req.headers['x-github-event'] !== 'push') {
      return send(res, 200, { ok: true, ignored: 'not push' });
    }
    let payload;
    try {
      payload = JSON.parse(raw.toString('utf8'));
    } catch {
      return send(res, 400, { ok: false, error: 'invalid json' });
    }
    if (payload.ref !== 'refs/heads/main') {
      return send(res, 200, { ok: true, ignored: 'not main' });
    }
    const sha = String(payload.after || '');
    if (!/^[0-9a-f]{40}$/.test(sha) || /^0{40}$/.test(sha)) {
      return send(res, 200, { ok: true, ignored: 'invalid after' });
    }
    const delivery = String(req.headers['x-github-delivery'] || '');
    if (delivery && seen.has(delivery)) {
      return send(res, 200, { ok: true, ignored: 'duplicate delivery' });
    }
    if (delivery) rememberDelivery(delivery);

    // 记录待完成部署（watchdog 会扫它做超时兜底与失败重试）
    const commitMsg = String(payload.head_commit && payload.head_commit.message || '').split('\n')[0].slice(0, 120);
    const curVer0 = (() => { try { return fs.readFileSync(DEP + '/version', 'utf8').trim(); } catch { return ''; } })();
    if (curVer0 === sha) {
      // 版本已是该 sha：重复投递/已由 watchdog 兜底部署完成，无需再起子进程；顺手清掉该 sha 的历史 pending 记录
      pendingRemove(sha);
      notify('recover', { sha, commit: commitMsg, from: 'webhook' });
      return send(res, 202, { ok: true, queued: sha, delivery, note: 'already at version' });
    }
    pendingUpsert({
      sha,
      delivery,
      commit_msg: commitMsg,
      received_at: new Date().toISOString(),
      at: Date.now(),
      state: 'running',
      retries: 0
    });

    const fd = fs.openSync(DEPLOY_LOG, 'a');
    const child = spawn(DEPLOY_SCRIPT, [sha], {
      detached: false,
      stdio: ['ignore', fd, fd],
      env: process.env
    });
    fs.closeSync(fd);
    send(res, 202, { ok: true, queued: sha, delivery });

    child.on('exit', (code, signal) => {
      const tail = readDeployTail();
      const curVersion = (() => { try { return fs.readFileSync(DEP + '/version', 'utf8').trim(); } catch { return ''; } })();
      const ok = code === 0 && (curVersion === sha || tail.includes('up-to-date (' + sha + ')'));
      if (ok) {
        pendingRemove(sha);
        // 如果之前处于失败/告警状态且这次成功，按恢复通知（脚本内部判断是否真的从异常恢复）
        notify('recover', { sha, from: 'webhook', commit: commitMsg });
        return;
      }
      if (code === 0 && tail.includes('skip: another deploy running')) {
        // 另一个部署正在跑（flock 锁等待超时）：不算失败、不发告警，标为 running 交由 watchdog 下轮重试。
        // 正常情况下部署脚本会等锁并接管本次提交，这里只是兜底。
        const list = readPending().map(it => (it.sha === sha
          ? { ...it, state: 'running', last_error: 'deploy locked (another deploy running)', last_ts: Date.now(), last_at: new Date().toISOString() }
          : it));
        writePending(list);
        return;
      }
      if (code === 0 && tail.includes('superseded by origin/')) {
        // 拿到锁时该提交已被更新的 main 取代：不算失败，不告警；由后续提交（或 watchdog 兜底）部署最新 main。
        pendingRemove(sha);
        logLine('superseded ' + sha.slice(0, 7));
        return;
      }
      // 失败：保留 pending 由 watchdog 重试；本次先发告警，后续同 sha 不再重复发
      const list = readPending().map(it => (it.sha === sha
        ? { ...it, state: 'failed', last_error: `exit=${code}${signal ? ' signal=' + signal : ''}`, last_ts: Date.now(), last_at: new Date().toISOString() }
        : it));
      writePending(list);
      notify('fail', {
        sha,
        from: 'webhook',
        commit: commitMsg,
        exit_code: code === null ? 'null' : code,
        detail: tail
      });
    });
  });
});

server.listen(PORT, HOST, () => {
  console.log('retrosyn-webhook listening on ' + HOST + ':' + PORT);
});
