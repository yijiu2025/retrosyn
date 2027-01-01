# 22 · 发版与自动部署流程（模型服务 / 云端后端 / 管理后台）

> ✅ 已落地并实测（2026-12-30，模型服务 v0.3.10 / CoreFlow v3.0.3 / 云端后端 `7552700`）。
> 本文是后续发版的**唯一操作手册**：先确认版本号 → 按顺序执行 → 用给出的命令验证。
> 密钥与密码一律不写进仓库，只写「在哪里取」。

---

## 0. 一张图看清四个仓库怎么联动

```
本地代码                     GitHub                       服务器（103.236.82.211）
─────────                    ────────                     ────────────────────────
model-backend/  ──push──►  retrosyn-infer（tag vX.Y.Z）
  build-portable.py            └─ Release 资产 zip
  update-endpoint.py  ──►  retrosyn-infer  docs/public/endpoint.json ──► GitHub Pages
                               https://yijiu2025.github.io/retrosyn-infer/endpoint.json ──► 模型服务端「检查更新 / 一键更新」
                           └► retrosyn（根仓库 endpoint.json，兼容镜像）──► GitHub Pages（旧地址）

backend/        ──push main──►  retrosyn-backend  ──webhook──► retrosyn-deploy.sh
                                                              ├─ npm run migrate:prod
                                                              ├─ pm2 restart retrosyn-backend
                                                              ├─ 健康检查 8388 /v1/health/ready
                                                              └─ 同步 release/admin|auth 到静态站

CoreFlow/scaffold ──tag──►  CoreFlow（Release vX.Y.Z）──GitHub Actions──►
                                 回写 retrosyn-backend release/admin ──push──► 同一条 webhook 链路
```

| 仓库 | 本地路径 | GitHub | 版本号载体 |
| --- | --- | --- | --- |
| 根仓库（部署脚本 + 项目文档；endpoint 兼容镜像） | `E:\retrosyn` | `yijiu2025/retrosyn` | 兼容镜像 `endpoint.json` |
| 更新元数据主源 | `E:\retrosyn\model-backend\docs\public\endpoint.json` | `yijiu2025/retrosyn-infer` | `endpoint.json` 的 `release.version`（随文档站 Pages 发布） |
| 模型服务 | `E:\retrosyn\model-backend` | `yijiu2025/retrosyn-infer` | `app/config.py` `VERSION` + tag `vX.Y.Z`；另有容器镜像（`docker.yml` 双推 GHCR + Docker Hub）与文档站（`docs-pages.yml` → `https://yijiu2025.github.io/retrosyn-infer/`） |
| 云端后端 | `E:\retrosyn\backend` | `yijiu2025/retrosyn-backend` | 无独立版本号，按 main 提交 SHA 部署 |
| 管理后台（scaffold） | `C:\Users\22701\Desktop\nodeServers` | `yijiu2025/CoreFlow` | tag `vX.Y.Z` + Release |
| 一条龙登录页（oauth21） | `C:\Users\22701\Desktop\nodeServers\oauth21` | `yijiu2025/oauth-web` | tag `vX.Y.Z` + Release |

**发版确认制（硬规则）**：任何正式版本（模型服务 Release、CoreFlow/oauth-web Release、`endpoint.json` 的 `release` 段）**发布前必须先和用户确认版本号**，得到明确同意才执行 `auto-release.py` / `update-endpoint.py --release-version`。不设定时巡检、不因普通 push 自动发版（`scripts/auto-release.py` 文件头已写明）。

---

## 1. 模型服务（retrosyn-infer）发版与自动更新

模型服务的「更新」是一条**自更新链路**：本地服务启动后读固定公开地址 `https://yijiu2025.github.io/retrosyn-infer/endpoint.json`（`model-backend/docs/public/endpoint.json` 随 Pages 发布；多源兜底），拿 `release` 段 → 管理后台提示 → 用户点「立即更新」→ 下载 zip → 校验 sha256 → 备份 → 覆盖受管文件 → 重启；失败自动回滚。机制细节见 [20-update-mechanism.md](./20-update-mechanism.md)。

### 1.1 发版前先把版本号统一到三处

| 位置 | 改成 |
| --- | --- |
| `model-backend/app/config.py` | `VERSION = "X.Y.Z"` |
| `model-backend/app/admin_ui/index.html` | 资源查询串 `?v=a.b.c`（每次发版递增，防浏览器缓存） |
| `model-backend/README.md` / `README.en.md` | `Version note` 与「版本口径」的版本号 |

> 常见坑：只打 tag 不改 `app/config.py`，结果服务自报旧版本、`update_available` 永远为 false。发版前 `grep -n "^VERSION" app/config.py` 自查。

### 1.2 发版步骤（在 `E:\retrosyn\model-backend` 下执行）

```bash
# 1) 自检：语法 + 编译（至少覆盖改动文件）
python -m compileall -q app core scripts

# 2) 提交并打 tag（tag 必须在 main 上，与 config.py 版本一致）
git add -A && git commit -m "chore(release): vX.Y.Z"
git tag -a vX.Y.Z -m "RetroSyn 模型服务 vX.Y.Z"
git push origin main vX.Y.Z

# 3) 打便携包（产物在 E:\retrosyn\dist\RetroSyn-Node-X.Y.Z.zip）
python scripts/build-portable.py --out ../dist/RetroSyn-Node-X.Y.Z --zip
#   记下输出里的完整 sha256

# 4) 在 GitHub 建正式 Release 并上传 zip（tag 已有则建 Release，资产名与 zip 同名）
#    仓库：yijiu2025/retrosyn-infer，tag vX.Y.Z，勾选正式版（不勾 prerelease）

# 5) 更新公开更新元数据（必须带 --release-sha256，客户端会强制校验）
cd E:\retrosyn
python scripts/update-endpoint.py http://103.236.82.211:5005 \
  --release-version X.Y.Z \
  --release-notes "一句话更新说明" \
  --release-url https://github.com/yijiu2025/retrosyn-infer/releases/download/vX.Y.Z/RetroSyn-Node-X.Y.Z.zip \
  --release-sha256 <第 3 步输出的 sha256>
```

可选参数：`--admin http://...` 改管理后台地址、`--notice "..."` 改公告、`--release-min-version` 低于该版本强制更新、`--release-force` 强制更新。不传 `--release-version` 不会覆盖已有 `release` 段。

### 1.3 发版后验证

```bash
# a) 根仓库 endpoint.json 已更新（GitHub Pages 约 20~60 秒生效）
python -c "import urllib.request,json;print(json.load(urllib.request.urlopen('https://yijiu2025.github.io/retrosyn-infer/endpoint.json'))['release'])"

# b) 本机服务（重启后）检查更新接口：current/latest 与 notes/sha256/mirrors 都应齐全
#    接口需管理会话：curl -H "Authorization: Bearer <管理令牌>" "http://127.0.0.1:8001/admin/api/update/check?force=1"
#    （管理令牌由登录接口签发，或本地调试时用 app/services/auth.py 的 issue_session() 生成）

# c) 下载地址可达（GitHub 302 跳转即正常）
curl -s -o /dev/null -w "%{http_code}\n" -r 0-100 "<release.download_url>"
```

### 1.4 端点发现顺序（2026-12-30 修复后）

`app/services/endpoint_discovery.py` 的 `ENDPOINT_URLS` 现为：

1. `https://yijiu2025.github.io/retrosyn-infer/endpoint.json`（主源，`docs/public/endpoint.json` 随 Pages 发布，实测最稳）
2. `https://raw.githubusercontent.com/yijiu2025/retrosyn-infer/main/docs/public/endpoint.json`
3. `fastly / testingcf / gcore / cdn.jsdelivr.net`（对 `@main` 边缘缓存滞后，**只作兜底**）
4. `ghproxy.net` / `gh-proxy.com`

规则：
- 「上次成功的源优先」**不会**再提升 jsDelivr 类滞后源（`_is_lagging_source` 黑名单）。
- 某源返回的配置**缺少 `release` 段**视为陈旧，先记为兜底继续试后面的源；找到带 `release` 的实时源立即采用；全部源都缺时才退回兜底（保证离线/断网时地址仍可用）。
- 每个源追加分钟级 `?t=` 参数穿透 CDN 缓存。

> 若日后要加新源，注意两个坑：① 滞后镜像必须加入 `_LAGGING_SOURCE_HINTS`，否则会被 `prev_ok` 顶到第一位；② 不要在 `prev_ok` 逻辑里无差别提升，否则一次命中旧缓存就长期拿不到新版。

---

## 2. 云端后端（retrosyn-backend）发布与自动部署

后端**没有版本 tag，push 到 `main` 即上线**（自动部署）。

### 2.1 链路

```
git push origin main（yijiu2025/retrosyn-backend）
   → GitHub push webhook（仓库 Settings → Webhooks，事件 push，secret 只有服务器与 GitHub 有）
   → http://103.236.82.211:5005/__deploy/webhook
   → nginx（retrosyn-deploy.conf）反代到 127.0.0.1:9188（retrosyn-webhook.service）
   → 校验 X-Hub-Signature-256、仅 refs/heads/main、40 位 after SHA，delivery 去重
   → /usr/local/bin/retrosyn-deploy.sh <sha>
   → 日志写 /opt/retrosyn-deploy/deploy.log
```

服务器部署脚本 `/usr/local/bin/retrosyn-deploy.sh` 做的 10 件事：

1. `flock` 单实例锁；`git fetch --depth 1 --force` 拉 `<sha>` 到 `/opt/retrosyn-src`，校验 SHA 与 `DEP/version` 相同则直接 `up-to-date` 跳过。
2. 备份到 `rollback-<ts>`（失败 `trap` 自动回滚并重启旧版，日志出现 `ROLLBACK`）。
3. 同步源码到 `/opt/retrosyn-backend`（保留 `.git/node_modules/logs/data/public/storage/.env.production/ecosystem.config.cjs/webapps/dist-deploy`，剔除开发专用文件）。
4. `npm install --omit=dev --ignore-scripts`。
5. `npm run migrate:prod`（**幂等**，会按 `sequelize_meta` 增量执行新迁移）。
6. `pm2 restart retrosyn-backend`（实际监听 `127.0.0.1:8388`）。
7. 健康检查 `curl http://127.0.0.1:8388/v1/health/ready` 必须含 `"status":"ok"`，否则回滚。
8. 把仓库 `release/admin` → `/opt/retrosyn-admin/admin`（5007 静态站）、`release/auth` → `admin/auth`，打印 `ADMIN_STATIC_SYNC_OK`，删临时 `release/`。
9. 幂等同步 `backend/deployment/nginx/retrosyn-admin.conf` → `/www/server/panel/vhost/nginx/retrosyn-admin.conf`：`cmp -s` 有差异才写，先备份 `.bak.deploy`，`nginx -t` 失败即恢复备份并触发回滚，通过后 `nginx -s reload` 打印 `NGINX_CONF_SYNC_OK`。
10. 运行 `backend/deployment/nginx/probe_admin_link.py`（兼容 Python 3.6）：校验 `/challenge.html` 的 chunk 全 200、`POST /api/firewall/v1/challenge/issue` 到达后端、反代指向 `127.0.0.1:8388` 且 HTTP 下 `fw_verified nosecure`，失败即回滚并打印 `ADMIN_LINK_PROBE_OK`；最后写 `/opt/retrosyn-deploy/version` 和 `DEPLOY_OK <sha>`。

> 补充：服务器上还有 `retrosyn-autodeploy.timer`（每分钟主动拉取），但当前是 `inactive`；即**现在只靠 webhook 触发**，不轮询。webhook 偶发漏投时见 2.3。

### 2.2 发版步骤（在 `E:\retrosyn\backend` 下）

```bash
# 1) 提交前必须过 lint（改动文件至少 0 error）与语法检查
npx eslint $(git status --porcelain | awk '{print $2}' | grep -E '\.js$')
git add -A && git commit -m "feat(retrosyn): ..."
git push origin main

# 2) 等 20~60 秒，在服务器查日志
#    SSH：端口 37387，root，密码从 E:/retrosyn/.tmp/.ssh_pass 读（不入库）
python E:/retrosyn/.tmp/rs_ssh.py 'tail -30 /opt/retrosyn-deploy/deploy.log; cat /opt/retrosyn-deploy/version'
```

成功判据：日志末尾出现 `ADMIN_STATIC_SYNC_OK` 与 `DEPLOY_OK <sha>`；`pm2 list` 里 `retrosyn-backend` 为 `online`。

```bash
# 3) 生产验证（外网 5005，免登录也能判断「路由存在与否」）
curl -s http://103.236.82.211:5005/v1/health/ready            # status ok + database/redis up
curl -s -o /dev/null -w "%{http_code}\n" http://103.236.82.211:5005/api/retrosyn/v1/my-devices
#   401 = 路由存在但需登录（正常）；404 = 未部署或路由没注册
```

> 健康检查刚重启瞬间可能 `Connection refused`（pm2 启动有几百毫秒空窗），脚本会重试；若最终仍失败会回滚到 `rollback-<ts>`。

### 2.3 手动部署 / 回滚 / 排查

| 场景 | 做法 |
| --- | --- |
| webhook 没触发 | SSH 上手动执行 `/usr/local/bin/retrosyn-deploy.sh <完整40位sha>`；或等 watchdog 1 分钟内轮询抬升+补部署（`/opt/retrosyn-deploy/notify.log` 有 `poll catch-up` 记录） |
| 某版本有问题 | 把 main 回退提交（`git revert`）再 push；或服务器上执行 `/usr/local/bin/retrosyn-deploy.sh <旧sha>`（脚本按 SHA 拉取，不依赖 main 当前指向） |
| 看部署是否在跑 | `systemctl status retrosyn-webhook`；`tail -f /opt/retrosyn-deploy/deploy.log` |
| 看失败告警记录 | `tail -40 /opt/retrosyn-deploy/notify.log`；`cat /opt/retrosyn-deploy/alert-state.json`；`cat /opt/retrosyn-deploy/pending.json` |
| 查看成功部署历史 | `/usr/local/bin/retrosyn-rollback.sh --list`（数据在 `/opt/retrosyn-deploy/good-history`，同一 sha 只保留最近一次，最多 50 条） |
| 手动回退上一版本 | `/usr/local/bin/retrosyn-rollback.sh --last`（自动取上一个成功版本）；回退成功后写 `rollback-pin.json`，被回退提交不会被 webhook/watchdog 再推上线 |
| 回退指定版本 | `/usr/local/bin/retrosyn-rollback.sh --to <sha>`（须在 good-history 中；任意可 fetch 的 sha 加 `--force`） |
| 查看/解除回退锁 | `/usr/local/bin/retrosyn-rollback.sh --status`；`--unpin` 解除（或 push 新提交，部署成功自动解除） |
| 测试告警通道 | `python3 /opt/retrosyn-deploy/notify.py test`（成功会发一封测试邮件并写 `notify.log`） |
| 临时停告警 | `systemctl stop retrosyn-alert.timer retrosyn-webhook`（或把 `alert.env` 的 `ALERT_ENABLED=0`，仅停邮件不发） |
| 看后端日志 | `pm2 logs retrosyn-backend --lines 100` |
| 查数据库迁移记录 | 用 `/opt/retrosyn-backend/.env.production` 里的 DB 账号，`MYSQL_PWD=... mysql -h127.0.0.1 -uroot retrosyn -e "select name from sequelize_meta order by name desc limit 5"`（用户名/密码以该文件为准，不写死） |
| 外网入口确认 | webhook 外部探测返回 401 `missing signature` 说明已到达 webhook 服务（正常） |

**告警链路（2026-12-31 加）**：
- 发信只覆盖「失败 + 恢复」两类，正常部署成功不发邮件。
- webhook 收到 push 后把 `{sha, delivery, commit_msg, state, at, retries}` 写入 `pending.json`；子进程退出后判成功（`version==sha` 或日志 `up-to-date (<sha>)`）→ 清 pending + 若处于告警态则发恢复邮件；失败 → pending 标 `failed` + 发失败邮件（同 sha 同一阶段去重）。
- `retrosyn-alert.timer` 每分钟跑 `watchdog.py`：① 处理 pending 的重试/放弃（3 次、2/4/8 分钟退避）；② 轮询 `git ls-remote` 对比 `version`，若落后且 `deploy.log` 90 秒内无新写入（webhook 丢失特征）→ 自动补部署并通知；③ 线上版本更新后清理旧 pending 并在告警态下补恢复邮件。
- 已在线 sha 的重复投递走快速路径（`note: already at version`），不再起部署子进程。
- `notify.py` 用 Python 标准库 `smtplib`，零第三方依赖；发信失败不阻塞 webhook，只记 `notify.log`。

**并发部署自动串行（2026-12-31 加，`77aa599`）**：
- `retrosyn-deploy.sh` 的 `flock` 由 `-n`（占用即跳过、退出码 0）改为 `-w 600` 等待：先到的部署持锁执行，后到的等锁结束再进入，靠脚本自身 `up-to-date` 检查去重，不再出现 `skip: another deploy running` 丢提交。
- 拿到锁后若目标 SHA 已被更新的 `origin/main` 取代（乱序/并发投递），打印 `skip: <sha> superseded by origin/main (<head>)` 并 exit 0（回滚脚本用 `RETROSIN_ALLOW_OLDER=1` 绕过，允许部署历史版本）。
- `webhook-server.js`：`superseded`/锁等待超时不再把 pending 标成 `failed`、不发告警；`already at version` 快速路径顺手清掉同 SHA 的旧 pending。
- `watchdog.py`：`run_deploy` 捕获 `superseded`/`up-to-date` 时丢弃 pending 并补 `recover`；`pending` 里 `sha == 当前版本` 的任意状态记录直接清理（修掉并发锁遗留的 `failed` 记录）。
- 线上已安装新版脚本并实测：持锁时后到部署会等待（6s 锁 → 等待后接管并 `up-to-date` 去重）；旧提交触发 `superseded` 保护；旧 pending 已清空。

**自动回退与手动回退（2026-12-31 加）**：
- 部署脚本对**所有失败路径**自动回滚：`do_rollback()` 恢复 `rollback-<ts>` 备份、重启 pm2、保持 `version` 指向旧版本、打印 `ROLLBACK to <old>` + `DEPLOY_FAILED <new> <- <old> (原因)` 并以非 0 退出（此前健康检查失败直接 `exit 1`，不会执行 ERR trap，等于不回滚；已修）。覆盖：复制前/复制中/npm/migrate/重启/健康检查/静态同步任一阶段失败。
- 每次成功部署写入 `good-history`（`日期 时间 <sha> <提交标题>`），同一 sha 只保留最近一条，最多 50 行。
- **手动回退**：`retrosyn-rollback.sh --last`（或 `--to <sha> [--force]`）会调用部署脚本按目标 sha 部署，成功后写 `rollback-pin.json`（`blocked_sha`=被回退的版本、`remote_main`=回退时远端 main），并清掉被回退版本的 pending、发「已手动回退」邮件。
- **回退锁**：`rollback-pin.json` 存在时，`retrosyn-deploy.sh` 拒绝部署被锁定的 sha（日志 `BLOCKED by rollback-pin`，退出码 4）；`watchdog.py` 跳过该 sha 的重试与 catch-up 轮询；直到 push 新提交部署成功（自动删 pin）或 `--unpin`。
- 演练钩子（仅测试用，生产不设）：`RETROSIN_DEPLOY_SELFTEST_FAIL=1|early|phase` 会在健康检查前/备份后复制前/复制中注入失败，用于验证回滚路径；`deploy.log` 会留下 `SELFTEST:` 记录。

**部署注意**：
- 新增迁移必须幂等（先 `SHOW TABLES` / `describeTable` 再建表建列建索引），因为回滚/重复部署会重跑。
- 改了 `release/admin` 或 `release/auth` 目录的内容不会自动同步到服务器，必须走第 3 节的流水线（它推回 `release/admin` 并触发同一条 webhook）。

---

## 3. 管理后台（CoreFlow scaffold）发版与自动同步

生产管理后台静态站 `/opt/retrosyn-admin/admin`（nginx 5007）里的文件**不是直接放的**，而是由 GitHub Actions 从 CoreFlow 构建后回写 `retrosyn-backend` 的 `release/admin`，再被 webhook 自动部署同步过去。

### 3.1 链路

```
CoreFlow 打 tag vX.Y.Z 并创建正式 Release
   → GitHub Actions：.github/workflows/retrosyn-admin-publish.yml
       Node 24，working-directory: scaffold
       安装 challenge-client（file:../packages/challenge-client）
       VITE_API_BASE=http://103.236.82.211:5005  →  npx vite build
       注入 <base href="/" />
       用 secret RETROSYN_PUBLISH_TOKEN clone retrosyn-backend
       替换 release/admin → 提交 chore(release): sync scaffold admin bundle vX.Y.Z [skip ci] → push main（重试 5 次）
   → retrosyn-backend 收到 push → 同上 webhook → 第 2 节第 8 步把 release/admin 同步到 /opt/retrosyn-admin/admin
```

登录页（oauth21，`yijiu2025/oauth-web`）对称：`.github/workflows/retrosyn-auth-publish.yml` 写 `release/auth`（`<base href="/auth/" />`，`VITE_API_BASE_URL=http://103.236.82.211:5005`）。

### 3.2 发版步骤

```bash
cd C:\Users\22701\Desktop\nodeServers

# 1) 提交前跑类型与样式守卫（改 scaffold 必跑）
cd scaffold && npm run typecheck && cd ..

# 2) 提交、打 tag、推送
git add -A && git commit -m "feat(retrosyn-admin): ..."
git tag vX.Y.Z
git push origin main vX.Y.Z

# 3) 在 GitHub 建正式 Release（发版确认制：vX.Y.Z 需用户确认）
python E:\retrosyn\scripts\auto-release.py --repo C:/Users/22701/Desktop/nodeServers --tag vX.Y.Z
#    可先 --dry-run 预览；脚本会校验 tag 在 main 上，已存在正式 Release 则 SKIP
```

`auto-release.py` 的 `REPOS` 同时含 `nodeServers`（CoreFlow）与 `nodeServers/oauth21`（oauth-web），不带 `--repo` 时巡检两者最新 tag。

### 3.3 发版后验证

```bash
# 1) 等 Actions 完成（约 1~3 分钟）：Publish RetroSyn admin bundle 为 success
curl -s "https://api.github.com/repos/yijiu2025/CoreFlow/actions/runs?per_page=3" | \
  python -c "import sys,json;[print(r['name'],r['status'],r['conclusion']) for r in json.load(sys.stdin)['workflow_runs']]"

# 2) 回写提交已到 retrosyn-backend
cd E:\retrosyn\backend && git fetch origin main -q && git log --oneline -2 origin/main
#   应看到 chore(release): sync scaffold admin bundle vX.Y.Z [skip ci]

# 3) 服务器静态资源已更新（文件名带内容哈希，会变）
#    ls -la /opt/retrosyn-admin/admin/assets/ | grep -i Console
#    grep -o "新面板关键字" /opt/retrosyn-admin/admin/assets/Console-*.js | head -1
#    curl -s -o /dev/null -w "%{http_code}\n" -H "Host: 127.0.0.1:5007" http://127.0.0.1:5007/
```

`workflow_dispatch` 也能手动触发发布，但**推荐永远走 tag + Release**，否则 `release/admin` 的提交信息没有版本号，无法追溯。

---

## 4. 根仓库（retrosyn）endpoint.json 与脚本

- 更新元数据主源在 `model-backend/docs/public/endpoint.json`（`https://yijiu2025.github.io/retrosyn-infer/endpoint.json`）；根仓库 `endpoint.json` 仅作兼容镜像同步。字段：`api_base` / `oauth_base` / `admin_base` / `notice` / `release` 段，无任何密钥。
- 改地址/发版本：`python scripts/update-endpoint.py http://新地址:5005 [--admin http://...] [--notice "..."]`（不传 `--release-version` 就不会动 `release` 段）；脚本会主写 `retrosyn-infer/docs/public/endpoint.json` 并同步根仓库 `endpoint.json`。
- 发版本段：见 1.2 第 5 步。
- `scripts/auto-release.py`：给 CoreFlow / oauth-web 创建正式 Release（`--dry-run` 可预览）。
- `scripts/localize-auth-ui.py`：登录页本地化脚本。
- 脚本从本机 git credential manager 取 GitHub Token，**不落盘、不回显**；脚本本身可以提交入库，**`.tmp/` 与任何密码/Token 文件禁止提交**（`.tmp/` 内 `prod-secrets.json`、`*.sh` 含服务器信息，只留在本机）。

```bash
cd E:\retrosyn
git pull --ff-only origin main     # update-endpoint.py 会自己提交并推送 endpoint.json，本地需先同步
```

---

## 5. 服务器速查

| 项 | 值 |
| --- | --- |
| 主机 | `103.236.82.211`，SSH 端口 `37387`（root 密码存本机 `E:\retrosyn\.tmp\.ssh_pass`，不入库） |
| 辅助脚本 | `E:\retrosyn\.tmp\rs_ssh.py`（`SSH_PASS=$(cat .ssh_pass) python rs_ssh.py '<cmd>'`）、`rs_sftp.py` |
| 云端后端 | `/opt/retrosyn-backend`，pm2 名 `retrosyn-backend`，监听 `127.0.0.1:8388` |
| 部署工作区 | `/opt/retrosyn-src`（源码）、`/opt/retrosyn-deploy`（`version` / `deploy.log` / `deliveries` / `webhook.secret` / `webhook-server.js` / `notify.py` / `watchdog.py` / `alert.env` / `alert-state.json` / `pending.json` / `notify.log` / `rollback-*`） |
| webhook 服务 | systemd `retrosyn-webhook.service`，`127.0.0.1:9188`；定时拉取 `retrosyn-autodeploy.timer` 当前 inactive |
| 部署 watchdog | systemd `retrosyn-alert.timer`（每分钟，enabled/active）→ `/opt/retrosyn-deploy/watchdog.py`：webhook 丢失兜底、失败重试（最多 3 次，2/4/8 分钟退避）、恢复通知 |
| 告警邮件 | `/opt/retrosyn-deploy/alert.env`（`ALERT_ENABLED=1`、`ALERT_TO=241849626@qq.com`，SMTP 凭据复用 `/opt/retrosyn-backend/.env.production` 的 `SMTP_*`，不复制密码）；发信器 `/opt/retrosyn-deploy/notify.py`；脚本仓库源 `E:\retrosyn\scripts\server-deploy\` |
| 外网入口 | 后端 API `http://103.236.82.211:5005`；webhook `http://103.236.82.211:5005/__deploy/webhook`；管理后台 `http://103.236.82.211:5007` |
| nginx 配置 | `/www/server/panel/vhost/nginx/retrosyn-admin.conf`（5007，事实源 `backend/deployment/nginx/retrosyn-admin.conf`，部署时幂等同步）、`retrosyn-deploy.conf`（8387：`/__deploy/webhook → 9188`，其余 → 8388） |
| 管理静态站 | `/opt/retrosyn-admin/admin`（由部署脚本从 `release/admin` 同步） |

---

## 6. 每次发版的检查清单

```
□ 版本号已与用户确认（正式 Release / endpoint release 段必做）
□ 模型服务：config.py VERSION、index.html ?v=、README 版本口径三处一致
□ 模型服务：build-portable 输出的 sha256 已填进 update-endpoint.py；Release 资产已上传
□ 模型服务：endpoint.json 生效后，/admin/api/update/check?force=1 返回 latest/notes/sha256/mirrors
□ 云端后端：改动文件 eslint 0 error、node --check 通过、新迁移幂等
□ 云端后端：push 后 deploy.log 出现 ADMIN_STATIC_SYNC_OK + DEPLOY_OK <sha>，health ready 为 ok
□ 管理后台：scaffold `npm run typecheck` 通过；Release 后 Actions success；release/admin 回写提交到达；静态站关键字可查
□ 根仓库：endpoint.json 与文档变更已推送到 main（GitHub Pages 生效）
□ 没有把 .tmp/、.env*、密码、Token 提交进任何仓库
```

---

## 7. 历史记录（本次发版顺带核对出来的）

| 时间 | 事件 |
| --- | --- |
| 2026-12-26 | 云端后端 webhook `730081806` 创建，push→自动部署链路历史成功多次（`deploy.log` 有多次 `DEPLOY_OK`，一次失败 `ROLLBACK` 后重试成功） |
| 2026-12-27 | 生产部署 `ab4df07`，管理静态站为 CoreFlow v3.0.2，库迁移停在 `20261226000005-credit-config-announce` |
| 2026-12-30 | 发现 3 个问题：① 后端新代码未提交未部署（新路由 404、4 个迁移未执行）；② 模型服务更新检查命中滞后 jsDelivr 源拿不到 release 段；③ 已发布 v0.3.9 zip 落后工作区两处修复 |
| 2026-12-30 | 修复并上线：后端 `7552700` 自动部署成功（4 迁移 + 健康检查 + 静态同步）；CoreFlow v3.0.3 回写 `3f3e8ab` 自动部署成功（问题反馈面板上线）；模型服务 v0.3.10 发布（tag/Release/zip `1307e22d…`/endpoint.json/端点顺序修复），本机 `update/check` 已验证 |
| 2026-12-31 | 后端 `856d2bc`：充值区可搜索注册用户（`GET /retrosyn/credits/users`）、审计事件过滤 `reconcile.ok`；模型服务修复心跳 `NameError`（`6baec47`）；管理后台 CoreFlow v3.0.6（iOS 风格重设计 + 搜索充值 + 审计去噪）；模型服务 v0.3.12（`9601b35`，含 §31 更新提示 `?v=0.6.4`，zip sha256 `e66a8a39…`，endpoint release 更新至 0.3.12） |
| 2026-12-31 | 模型服务 v0.3.13（`7a82925`）：管理后台独立更新页 `?v=0.6.5`（§32），`/update/check` 透传 `size`、`update-endpoint.py --release-size`；zip 1003915 字节 sha256 `5c1a7d7b…`，endpoint release 更新至 0.3.13（`8763b21`）；发版前本地 `0.3.12` 对 endpoint `0.3.13` 验证 `update_available:true`（当前运行服务仍为 0.3.12 时 `size` 为 None，重启后生效） |
| 2026-12-31 | 模型服务 v0.3.14（`d9b1653`，模型调试页 + 本地队列全流程/繁忙度上报/多设备均衡派单，前端 `?v=0.6.8`）：zip 1032714 字节 sha256 `d1d695ac…`，endpoint release 更新至 0.3.14（`bce79ee`）；同步提交云端后端 `provider.service.js` 均衡派单与 `admin-overview.service.js` load 字段 |
| 2026-12-31 | 云端后端 `2c6b0da` 首次 webhook 投递因 GitHub→服务器超时失败（500），用 GitHub API 重投 delivery 后自动部署成功（`DEPLOY_OK 2c6b0da…`）；随后加部署 watchdog + 告警邮件（`retrosyn-alert.timer` + `notify.py` + `watchdog.py`），收件人 241849626@qq.com，覆盖「失败/放弃/恢复」三类，演练与重复投递快速路径验证通过 |
| 2026-12-31 | 加部署回退：`retrosyn-deploy.sh` 修复所有失败路径自动回滚（`do_rollback` + `DEPLOY_FAILED`），新增 `good-history`；新增 `retrosyn-rollback.sh`（`--list/--last/--to/--status/--unpin`）与 `rollback-pin.json` 回退锁（阻断 webhook/watchdog 把被回退版本推回）；watchdog 支持 `pinned` 跳过与 `superseded` 清理；演练覆盖 early/phase/heal-gate 三阶段自动回滚与手动 `--last` 回退/解锁恢复，最终线上仍为 `2c6b0da` |
| 2026-12-31 | CoreFlow v3.0.7（`f1fdedf2`）：管理面板仅展示在线节点 + 全屏展示；模型服务 v0.3.15（`6086944`，`?v=0.6.9`）：设备节点身份固定（登出/失效不清 `node_id`、不换发匿名节点、登录走设备登记）；zip 1033199 字节 sha256 `ae2ec632…`，endpoint release 更新至 0.3.15（`1000c5a`）；云端后端 `5c9fbb5` 设备码唯一 publicId 与看板在线过滤，自动部署 `DEPLOY_OK`；回写提交 `b9b1654` 静态同步完成（首次 webhook 与 `5c9fbb5` 并发出现 `deploy locked`，手动 `retrosyn-deploy.sh b9b1654` 补部署成功）|

| 2027-01-01 | 云端后端：新用户注册赠送积分开关（`9e05b1f`，默认关闭、后台配置开启即生效）+ 站内到账消息；CoreFlow 开关型字段渲染（`2ce90c5b`）；模型服务 v0.3.16（`087dfc7`，`?v=0.6.10`）：本地 API Key 独立积分系统（`ac4d146`） + 管理后台登录来源 `model-admin`（云端设备/登录日志显示「模型服务后台」）；云端后端 `2d0ae6c`：`resolveLoginClient` 白名单加 `model-admin`、`session_tokens.login_client` 迁移（`20270101000001`）与设备列表投影；CoreFlow v3.0.8（`70ab51e7`）：登录日志筛选/文案加「模型服务后台」+ 设备类型 `deviceKind` 识别 `model-admin`；自动部署 `DEPLOY_OK 2d0ae6c`、回写 `f675dc8` 部署 `DEPLOY_OK`；zip 1063305 字节 sha256 `6d9f279e…`，endpoint release 0.3.16 |
| 2027-01-01 | 登录链路根除：`387f004` 5007 nginx 配置入库（`backend/deployment/nginx/retrosyn-admin.conf`）+ 部署后链路探针（`probe_admin_link.py`，兼容 Python 3.6），`ba1ccb5` 去除客户端绝对时钟硬门槛（登录 `OAUTH21_STRICT_TIMESTAMP` / 签名 `SIGN_STRICT_TIMESTAMP` 可恢复严格模式，防重放由 nonce 原子去重承担）+ `fw_verified` 按请求协议决定 `Secure`；自动部署 `DEPLOY_OK ba1ccb5`、`ADMIN_LINK_PROBE_OK`；模型后台新增 `auth/manifest.json`（70 文件 SHA-256），静态门禁升至 7 项 |
| 2027-01-01 | CoreFlow v3.0.10（`05d8b0ce`）：预取懒加载判据与 vue-router 完全对齐（承接 v3.0.9 `a1cae38f` 弱网菜单切换优化）；CoreFlow publish workflow 自动构建回写 `retrosyn-backend` `release/admin`（`f4c5269`，157 个文件，入口 `main-CIseK5Dt.js`），webhook 自动部署 `DEPLOY_OK f4c5269`、`ADMIN_LINK_PROBE_OK`，线上 5007 静态资源全部 200 |

---

## 8. 模型服务 Docker 镜像与文档站（2027-01-01 起）

### 8.1 容器镜像双库发布（`.github/workflows/docker.yml`）

- **触发**：push `main`、push tag `v*`、`workflow_dispatch`；`linux/amd64` CPU 镜像（PyTorch 2.2.2 CPU，无 CUDA）。
- **两个公开库同一次构建推送**：
  - `ghcr.io/yijiu2025/retrosyn-infer`（`GITHUB_TOKEN`，权限 `packages: write`）
  - `docker.io/qirly/retrosyn-infer`（secrets `DOCKERHUB_USERNAME=qirly` + `DOCKERHUB_TOKEN`，与 `oauth-web` 同一账号）
- **标签**：`latest`（仅 main）、分支名、`vX.Y.Z`（tag）、`sha-<短提交>`。
- **与发版的关系**：`docker.yml` 只发镜像，不建 Release、不写 `endpoint.json`；便携包 Release 仍按 §1.2 执行。
- **令牌轮换**：`DOCKERHUB_TOKEN` 为 Docker Hub PAT，若在对话/日志中出现过须吊销重建，并同步更新 `retrosyn-infer` 与 `oauth-web` 两仓库的 secret。
- 镜像内默认 `RETROSIN_AUTO_DOWNLOAD_MODELS=uspto50k`、`RETROSIN_HOST=0.0.0.0`、`/app/models`、`/app/data`；容器说明见 `model-backend/docs/DOCKER.md` 与文档站 `/guide/docker.html`。

### 8.2 文档站（`.github/workflows/docs-pages.yml`）

- VitePress（`model-backend/package.json`，`npm ci` → `npm run docs:build`，`DOCS_BASE=/retrosyn-infer/`）→ `actions/deploy-pages@v4`，Pages Source 已设为 **GitHub Actions**。
- 线上地址：`https://yijiu2025.github.io/retrosyn-infer/`（含 `/endpoint.json` 更新标志）；触发路径：`docs/**`、`README.md`、`README.en.md`、`package.json`、`package-lock.json`、`.github/workflows/docs-pages.yml`。
- 站点结构：指南 8 篇（简介 / 快速开始 / Windows 安装 / Linux-macOS 安装 / 模型权重 / 管理后台 / Docker / GPU）、参考 4 篇（接口 / 模型 / 配置 / FAQ）、工程 4 篇（镜像发布 / 发版 / 开发 / 安全）、`payment.html` 赞助页（`docs/public/donate/` 二维码）。
- 站点配置唯一来源：`model-backend/docs/.vitepress/config.mjs`（改目录先改它）；`docs/DOCKER.md` 等仓库内文档用 `../` 链接代码文件，已用 `ignoreDeadLinks: [/\.\.\//]` 放行。
- 仓库 Topics/描述已设置（`retrosynthesis, cheminformatics, rdkit, pytorch, fastapi, docker, machine-learning, drug-discovery, chemistry, python, ai4science, inference-server`），许可识别为 MIT。
| 2027-01-02 | CoreFlow `8d95c589` + 后端 `606ff63` 框架层绝对一致（199 文件逐字节一致）：彻底移除跨应用换签 `grantAppSession` 与 `/apps/:appId/console/session`；调度器新增应用级 `defaultTasks` 扩展点，RetroSyn 三个定时任务下沉至 `src/app/retrosyn/scheduler/`（顺带修复 `community-result-expire` 配置键与文件名不匹配导致的静默未启动）；`model-retrosyn` 应用声明 `session.multiDevice=true, maxSessions=20` 支持多设备不互踢，框架通用 `getAppConfig(appId)?.session?.multiDevice` 双同步；`DEPLOY_OK 606ff63`、`ADMIN_LINK_PROBE_OK`；模型后台 `66f6ccd` 登录弹窗显示名对齐「模型服务后台」（`v0.3.17` 尚未发正式 Release） |
| 2027-01-02 | 入口与框架层回归 CoreFlow 上游原样：CoreFlow `9841a361` + 后端 `65cda41` 回退 `defaultTasks` 扩展点，`src/app.js` 与 `src/framework`（199 文件）两仓库逐字节一致；RetroSyn 3 个任务默认配置改由应用层 `src/app/retrosyn/services/scheduler-defaults.service.js` 在 `config.js.init`（10-apps loader，早于 `startScheduler`）幂等补齐 `data/scheduler_config.json` 缺失键、不覆盖运维配置；线上 6 个任务（3 框架 + 3 RetroSyn）全部被发现启动，`ADMIN_LINK_PROBE_OK` |
| 2027-01-02 | 公共层消除单应用硬编码：CoreFlow `1d12eafd` + 后端 `b7a4427` 删除 `src/api/guard.js` 的 `ALLOWED_APP_SCOPE_BRIDGES`（`model-retrosyn → retrosyn` 写死表），改为复用框架声明式 `resolvePermissionAppId` 做会话归属判据；公共守卫不认识任何具体应用名，`model-retrosyn` 仅靠 `config.js` 的 `permission_app_id` 获得桥接；同时把 `src/api/admin/v1/apps.js` 恢复与 CoreFlow 逐字节一致（保留通用只读 `GET /apps/:appId/console`，不含换签）；CoreFlow 新增声明式桥接单测（47/47 通过）；两仓库 `src/framework/**`、`src/api/**`、`src/app.js` 617 个共同入库文件中所有公共代码逐字节一致（仅 13 个部署/元信息文件为派生应用差异）；`DEPLOY_OK b7a44274`、`ADMIN_LINK_PROBE_OK` |
| 2027-01-02 | 模型服务正式发版 `v0.3.18`（`fafd9d3`，`?v=0.6.18`）：含 P2 聚合读 + SSE 增量事件（轮询降幅 >95%）、`model-retrosyn` 独立登录客户端与多设备不互踢、后台性能/缓存/安全修复；便携包 `RetroSyn-Node-0.3.18.zip` 1088092 字节 sha256 `6a2be822fb4d887d4247aa1b3cdff55daed162e97d1ffa767c7067c1d721b736`；`endpoint.json` 主源与兼容镜像同步至 `0.3.18`，Pages 生效、下载 302、本机 `/v1/health` 与 `/admin/api/update/check?force=1` 均返回 `0.3.18` |
