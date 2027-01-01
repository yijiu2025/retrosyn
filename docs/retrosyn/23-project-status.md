# 项目现状与整理汇总（2026-12-31）

> 本文件记录 2026-12-31 这一轮收尾整理的结果：线上状态、代码改动、Linux 调试结论、备份、清理与待办。
> 详细发版步骤见 [22-release-and-deploy.md](./22-release-and-deploy.md)，设备身份设计见 [18](./18-user-binding-and-compute-contribution.md) §10。

---

## 1. 三仓库与线上版本

| 组件 | 版本 / 提交 | 说明 |
| --- | --- | --- |
| 云端后端 `backend/`（`yijiu2025/retrosyn-backend`） | `main` 最新 `b9b1654`（含 `5c9fbb5`） | push main 自动部署；线上 `DEPLOY_OK b9b1654`；管理静态站同步成功 |
| 管理后台 CoreFlow（`yijiu2025/CoreFlow`，本地 `C:/Users/22701/Desktop/nodeServers`） | **v3.0.7**（`f1fdedf2`） | Actions `Publish RetroSyn admin bundle` success → 回写 `release/admin` |
| 模型服务 `model-backend/`（`yijiu2025/retrosyn-infer`） | **v0.3.15**（`6086944`，tag `v0.3.15`） | 便携包 `dist/RetroSyn-Node-0.3.15.zip`，1,033,199 字节，sha256 `ae2ec632783dc193dd923d32fbb8802834520faae6ad5e77c2a6996c53c19366` |
| 根仓库（`yijiu2025/retrosyn`） | `main` | `endpoint.json` release `0.3.15`（`size=1033199`）；本轮整理提交见 §7 |
| 更新分发 | `endpoint.json` release `0.3.15` | `http://103.236.82.211:5005`，管理后台 `:5007` |

线上 `retrosyn_provider` 活跃行仅 `id=3`（`prv_a5795da7a4114db2`，`owner_user_id=1`，`device_code=RS-26C9-1818-7F78`）；
重复匿名行 `id=6`（`prv_9cbe6b88fc144228`）与旧软删行 `id=1` 已软删。

## 2. 本轮已完成的代码改动（均已提交并上线）

### 2.1 设备身份固定（云端 `5c9fbb5` + 模型服务 `68c6d3b` / `6086944`）

- 云端以永久设备码 `X-RetroSyn-Device-Code` 为唯一身份（`retrosyn_provider.device_code`），`device-identity.service.js` 统一查找：
  优先托管行；匿名行登录时原地升级为托管行（`publicId` 不变）；四个入口幂等复用同一行；跨账号返回 `forbidden`。
- 模型服务 `logout()` 不再换发匿名令牌、不清 `node_id`；`ensure_node_token` 先走 `/my-devices/register`。
- 管理看板 `overview()` 只返回在线（90s 心跳）节点，并新增 `providersOffline` / `providersAnonymous` / `deviceCode`；
  `Console.vue` 只渲染 `onlineProviders`，支持全屏展示（Teleport + `fixed inset:0` + Esc 退出）。
- 详见 [18](./18-user-binding-and-compute-contribution.md) §10。

### 2.2 并发部署自动串行（根仓库 `77aa599` / `6c1cf2e`，已上线服务器）

问题：CoreFlow 回写 `b9b1654` 的 webhook 与后端 `5c9fbb5` 的部署并发，出现 `deploy locked (another deploy running)`，需人工补部署。

修复（源码 `scripts/server-deploy/`，服务器 `/usr/local/bin/retrosyn-deploy.sh`、`/opt/retrosyn-deploy/{webhook-server.js,watchdog.py,notify.py}`、`/usr/local/bin/retrosyn-rollback.sh`，旧脚本备份 `*.bak.20261231205324`）：

- `retrosyn-deploy.sh`：`flock -w 600` 等待锁（`RETROSIN_LOCK_WAIT_S` 可调），超时才退出 6；拿锁后若 `origin/main` 已前进则 `skip: ... superseded by origin/...`（回滚脚本用 `RETROSIN_ALLOW_OLDER=1` 绕过）。
- `webhook-server.js`：锁未拿到记为 `running` 交 watchdog 重试，不再记 failed；`superseded` 丢弃 pending；线上已是该提交则清 pending 返回 `<note>already at version</note>`。
- `watchdog.py`：`run_deploy` 捕获输出，重试/poll 分支识别 `superseded` / `up-to-date` 清 pending；`sha == 当前版本` 时清掉历史 failed 记录。
- 实测：持锁 6s 时部署等待后接管并 `up-to-date` 去重；旧提交 `f51552b` 触发 `skip: ... superseded by origin/main (b9b1654...)`；`pending.json` 已清空。

### 2.3 Linux 兼容修复（**改动未提交、未发版**，见 §6）

> 在云端 Linux 服务器 `/root/rs-node-test` 调试发现并修复，测试环境已按要求清空；这些修复目前只在本地 `model-backend/` 工作区。

1. `start.sh` 新增 `sys_python()`：只接受 Python ≥ 3.7（服务器 Anolis 自带 3.6.8 不支持 `from __future__ import annotations`，会被跳过并继续自举便携 Python 3.10）。
2. `start.sh` 自举解压布局判断修正：`data/bootstrap/extract/bin/python3` 存在则整目录 `mv extract runtime`，否则 `mv extract/python runtime`，避免 `runtime/python` 被误建成目录导致 `Is a directory`（exit 126）。
3. `scripts/bootstrap.py`：
   - `_pip_install_stream` 加 `--retries 5 --timeout 60`；
   - `_find_torch_wheel_url` 改为平台感知：Linux 只接受 `manylinux`/`linux` 轮子，不再无条件跳过 `manylinux`（此前导致快速锁定永远失败、回退 pip 直连且大文件超时）；
   - `_install_torch` 末尾优先 `pkg_thread_download` 多线程下载到 `data/bootstrap/wheels/`，再 `--no-index --find-links` 离线安装，失败才回退 pip 直连。
4. `scripts/build-portable.py`：zip 写入用 `ZipInfo.from_file` 并给 `*.sh` 设 `0o100755 << 16`，保留 unix 可执行位（macOS/Linux 解压后 `./start.sh` 不再 Permission denied）。

**调试期间确认的安装器行为**：安装页会轮询 `/api/status` 当心跳，`PAGE_ALIVE_TIMEOUT` 内无轮询会被判「用户关闭安装页面」自动取消；无桌面/脚本化安装时需保持页面打开或定时 `curl http://127.0.0.1:8001/api/status`。

## 3. 备份（迁移 Mac 用）

目录：**`E:/retrosyn/backup-20261231/`**（已 gitignore，**含明文密钥，注意安全**）

- `README-恢复说明.md`：线上版本表、服务器/地址、密钥位置、仓库与发布、关键设计、验证命令
- `ssh_pass.txt`：服务器 root 密码（`103.236.82.211:37387`）
- `prod-secrets.json`：DB_PASS / REDIS_PASSWORD / APP_SECRET / SESSION_SECRET / FIREWALL_SECRET / SUPERADMIN_PASSWORD
- `endpoint.json`、`server-deploy/`（7 个部署脚本）
- `tools/`：`rs_ssh.py`、`rs_put.py`、`rs_sftp.py`、`github_release_upload.py`

根仓库 `.gitignore` 已加 `backup-*/`。Mac 上需 `pip3 install paramiko`；GitHub 令牌走 `git credential fill`，不落盘。
（Mac 上测试模型服务：等用户登录后单独进行；Linux 测试环境 `/root/rs-node-test` 已清空。）

## 4. 清理记录（本轮释放磁盘）

| 位置 | 清理内容 | 释放 |
| --- | --- | --- |
| 云端服务器 | `/root/rs-node-test`、`/tmp/rs-deploy-new`、`/tmp/fake-deploy.sh`、`/tmp/dtest.out`、误建 `/root/C:` | 服务器 `df` avail 约 20G |
| `model-backend/data/` | `rule_cache/*.pkl`（4 个，运行时自动重建）、`.browser_opened`、`bootstrap/pick-dialog.ps1`（自动重建）、空 `logs/`、`state/.worker_token`、日志/临时报告等 | **约 2.5 GB** → 164K |
| `model-backend/` | `core/tests/`（29 个跟踪文件，751K）、`scripts/test-install.{sh,bat}`、`core/.pytest_cache`、所有 `__pycache__`（不含 `runtime/`） | 约 1 MB + git 跟踪精简 |
| `frontend/.tmp/` | 127 张截图 + 多个 Chrome CDP 缓存目录（chrome-cdp* 约 2.9G）+ 临时 miora/mjs | **约 2.9 GB** |
| 根目录 | `了解整个项目概览.miora`（Miora 工具临时产物 5.8K） | 5.8K |
| 根 `.tmp/` | 早前已删 devtest / backup / 旧 zip / 一次性脚本；仅留 6 个运维工具 + `.ssh_pass` | — |
| `dist/` | 早前已删 0.3.9–0.3.14 旧构建；仅留 `RetroSyn-Node-0.3.15/` 与 zip | 4.9M |

保留（勿删）：`model-backend/runtime/`（5.2G，Windows 便携 Python 3.10 + 依赖，删了要重装才能运行）、
`model-backend/data/infer.sqlite3`（159K，本机账号/配置/设备码/云端登录态）、`frontend/node_modules`（587M）、
`frontend/dist`（27M 构建产物）、`backup-20261231/`。

当前占用：`E:\retrosyn` 约 **6.6 GB**（model-backend 5.2G + frontend 620M + backend 884M + dist 4.9M + 其他）。

## 5. 本机环境校验（2026-12-31 21:50 完成）

| 检查 | 结果 |
| --- | --- |
| `runtime/python.exe -m compileall -q app scripts core/retrochimera` | exit 0（无语法错误） |
| `runtime/python.exe scripts/bootstrap.py --check` | `deps ok=true`、`missing=[]`、`torch=2.2.2+cu121`、GPU RTX 4070 可用、`ready=true` |
| `bash -n start.sh`、`py_compile bootstrap.py build-portable.py` | 通过 |
| `cmd //c start.bat` 后台托盘启动（pythonw PID 36084 宿主 + 11316 网关） | `127.0.0.1:8001` LISTENING；`GET /v1/health` → `{"status":"ok","version":"0.3.15"}`；`GET /admin` 200；`POST /` `action=health` ok |
| `backend/` `node --check index.js`、`node_modules` | 通过（本地无服务进程，线上为服务器 pm2） |
| 线上 `http://103.236.82.211:5005/v1/health/ready` | `status=ok`，database/redis up，loaders 11/11 completed |
| 线上 `http://103.236.82.211:5007/` | 200 |
| 线上 `https://yijiu2025.github.io/retrosyn-infer/endpoint.json` | 200，`release.version=0.3.15`、`download_url`/`sha256` 非空（主源，2027-01-01 迁到 `retrosyn-infer` 仓库 Pages） |
| 旧 `https://yijiu2025.github.io/retrosyn/endpoint.json` | 200，仅兼容镜像（同一份 release 段） |
| 三仓库 `git status` | 根仓库 / model-backend / frontend 全部干净（2027-01-01 已提交 frontend 全部改动） |
| 端口检查 | 本机 `8001` 由模型服务监听；`5005/5007/8388/9188` 仅在服务器 |

> 备注：用 `cmd //c start.bat` 从 Git Bash 调用时，批处理里的中文行会被错误解析（实际直接双击不受影响）；但服务已正常后台启动。

## 6. 待办 / 注意事项

- **Linux 兼容修复已提交到 model-backend `main`（`e25685d`），但未重新打包/发版**：线上 v0.3.15 的便携包（`dist/RetroSyn-Node-0.3.15.zip`）仍是旧代码，不含这些修复。如需让便携包带上，**必须与用户确认新版本号（如 v0.3.16）后** `build-portable --zip` + 发 Release + 更新 `endpoint.json`（版本号确认制）。
- macOS 实测待用户在 Mac 登录后进行（备份目录 `backup-20261231/` 需拷贝过去）。
- **更新标志已迁到 `retrosyn-infer` 的 GitHub Pages**（`docs/public/endpoint.json` → `https://yijiu2025.github.io/retrosyn-infer/endpoint.json`）：`endpoint_discovery.ENDPOINT_URLS` 8 源、前端 `ENDPOINT_URLS` 4 源、`scripts/update-endpoint.py` 双写主源+旧兼容镜像。**v0.3.15 已发布的便携包内仍是旧 8 源（指向 `yijiu2025/retrosyn`）**，要等下次发版才能原生读到新源；旧源目前仍有兼容镜像，`update_available`/下载不受影响。
- **次级发现源（raw/jsDelivr/ghproxy）必须带 `docs/public/` 路径**：`retrosyn-infer` 的工作流文件在 `docs/public/endpoint.json`，仓库根没有 `endpoint.json`；漏写会 404，只剩主源/旧 Pages 兜底（已修，见 `3c6bb22`/`beb1186`/`dc48994`）。
- `docs/retrosyn/14-repo-and-github-plan.md` 中的旧路径/旧版本描述如与现状冲突，以本文件与 22 为准。

## 7. 本轮提交

| 仓库 | 提交 | 内容 |
| --- | --- | --- |
| 根仓库 | `f8e8fe6` | docs 18/22：设备身份固定、看板在线节点与 v0.3.15/v3.0.7 发版记录 |
| 根仓库 | `ff54775` | 修正 endpoint.json `size=1033199` |
| 根仓库 | `77aa599` | fix(deploy)：并发部署自动串行（flock 等待 + superseded 跳过 + watchdog 清理旧 pending） |
| 根仓库 | `6c1cf2e` | docs(deploy)：记录并发部署自动串行修复 |
| 根仓库 | `2b226ff` | chore: ignore `backup-*/` |
| 根仓库 | `e66cad3` | docs: 根 README 完善 + 新增 23 项目现状汇总 + 文档地图同步 |
| model-backend | `e25685d` | chore: 删除测试文件（core/tests、test-install.*）、清理运行期缓存；补 Linux 兼容修复与 README（已 push origin/main） |
| backend | `5c9fbb5` | feat: 设备身份固定与管理看板仅展示在线节点（已部署 `b9b1654`） |
| CoreFlow（nodeServers） | `f1fdedf2` | v3.0.7 管理面板仅在线节点 + 全屏 |

## 8. 清理后磁盘占用（本机 `E:\retrosyn` 约 6.7 GB）

| 目录 | 清理后 | 说明 |
| --- | --- | --- |
| `model-backend/runtime` | 5.2 GB | Windows 便携 Python 3.10 + 依赖（含 torch 2.2.2+cu121 4.3G），**保留** |
| `backend` | 884 MB | 含 node_modules（另一条线，未动） |
| `frontend` | 620 MB | 含 node_modules 587M + dist 27M；`.tmp` 已删 |
| `dist` | 4.9 MB | 仅 `RetroSyn-Node-0.3.15/` 与 zip |
| `docs` / `scripts` / `backup-20261231` / `.tmp` | < 1 MB 合计 | 备份 90K、工具 36K |
| `model-backend/data` | 164 KB | 仅 `infer.sqlite3`（159K）；`rule_cache` 已清空，首次加载模型自动重建 |

## 9. 2027-01-01 更新标志迁移与更新全链路实测

### 9.1 本轮提交（均已 push）

| 仓库 | 提交 | 内容 |
| --- | --- | --- |
| model-backend | `9e6be3d` | docs：README 拆分为 `README.md`（英文）/ `README.zh-CN.md`（中文），顶部互切 |
| model-backend | `ab3aadd` | feat(update)：更新标志迁到 `docs/public/endpoint.json`（随 `docs-pages` 发布），补全 v0.3.15 `download_url`/`sha256`/`size`/`notes` |
| model-backend | `e0c539e` | docs：去掉 `README.zh-CN.md` 顶部重复的文档站行 |
| model-backend | `3c6bb22` | fix(update)：`ENDPOINT_URLS` 次级源补全 `docs/public/` 路径（raw/jsDelivr/ghproxy 不再 404） |
| 根仓库 | `c5882ea` | feat(update)：`scripts/update-endpoint.py` 主写 `retrosyn-infer/docs/public/endpoint.json` 并兼容同步旧 `endpoint.json`；根 `endpoint.json` 补 v0.3.15 元数据；文档 20/22/接口文档同步 |
| 根仓库 | `dc48994` | docs：次级发现源地址补全 `docs/public` 路径 |
| frontend | `cd77c50` | feat(web)：用户全部未提交改动（注册/忘记密码/SSO、笔记编辑、工具面板 OCR/画结构/检索等、公告、设备与模型设置、endpoint 源切换） |
| frontend | `beb1186` | fix(web)：`endpoint.ts` / `vite.config.ts` 次级源补全 `docs/public` 路径 |

### 9.2 线上更新标志验证

- `docs-pages.yml` 最近成功运行：`53114602879`（`e0c539e`，success）；`https://yijiu2025.github.io/retrosyn-infer/endpoint.json` 200，`release.version=0.3.15`，`download_url=https://github.com/yijiu2025/retrosyn-infer/releases/download/v0.3.15/RetroSyn-Node-0.3.15.zip`、`sha256=ae2ec632…c19366`、`size=1033199`。
- 次级源（raw / fastly.jsdelivr / ghproxy / gh-proxy）带 `docs/public/endpoint.json` 路径均 200；仓库根 `endpoint.json` 404（不存在，勿加回）。
- Release 资产 HEAD 302 到 `release-assets.githubusercontent.com`；`ghproxy.net` / `gh-proxy.com` 镜像 HEAD 200。

### 9.3 更新服务与全链路实测（2027-01-01 08:44–08:50）

| 测试 | 结果 |
| --- | --- |
| 真实工作区 `endpoint_discovery.fetch(force=True)` | `ok=true`，`source=https://yijiu2025.github.io/retrosyn-infer/endpoint.json`，`errors=[]` |
| 真实工作区 `self_update.check_info(force=True)` | `current=0.3.15`、`latest=0.3.15`、`update_available=false`、`can_auto_update=true`、`mirrors=3` 项、`offline=false` |
| 真实工作区 `self_update.status()` | `status=idle`、`current=0.3.15`、`can_auto_update=true`、`residual_files=[]` |
| 沙箱（`ROOT=VERSION=0.3.14`）`check_info` | `update_available=true`、`latest=0.3.15`、来源新 Pages |
| 沙箱 `begin_update(force=True)` → 轮询 | `downloading`（第 1/3 源下载成功，4.6s）→ `applying`（已备份）→ `applied`（12.4s 完成）；`app/config.py` 变为 `VERSION = "0.3.15"`，受管目录被 zip 覆盖，`models/`、`data/` 受保护文件未动；下载包校验 sha256 通过（zip 内 `endpoint_discovery.py` 为旧 8 源、`README.md` 为旧合并版，符合 v0.3.15 发布内容） |
| 沙箱 `rollback_update()` | `ok=true`，`status=rolled_back`，`app/config.py` 回到 `0.3.14`，备份与下载包已清理（`has_backup=false`） |
| 沙箱 `cancel_update()` | 空闲时 `ok=false, reason="当前没有进行中的更新"`；下载中取消 → `ok=true`，`status=cancelled`，版本仍为 `0.3.14`，残留已清 |
| 沙箱 `cleanup_update_residuals(keep_backups=1/0)` | 残留 `.zip/.part/.tmp` 与多余备份被删除，保留最近 1 份 / 全清 |
| `_validate_url` | 仅 `https://` 与回环 `http://127.0.0.1` 通过，`http://example.com` 与 `ftp://` 被拒 |
| FastAPI `TestClient`（管理会话 `auth.issue_session()`） | 无凭据 `/admin/api/update/status` → 401 `ADMIN_UNAUTHORIZED`；带 Bearer：`/update/check?force=true` 200（`update_available=true`、`source` 新 Pages、`mirrors=3`）；`/update/notify` 200；`/update/status`、`/update/cancel`、`/update/cleanup`、`/update/rollback`（无备份 → `ok:false, reason=没有可回退的备份`）、`/update/apply`（返回 `downloading`）均正常 |

- 沙箱位于 `E:/retrosyn/.tmp/upd-sandbox`，测完已删除；真实工作区未执行 apply/rollback（v0.3.15 zip 早于今日代码，直接 apply 会覆盖新 `endpoint_discovery.py`/README）。
- 注意：`start_checker` 与 `/admin/api/update/*` 的 `launcher_managed`/`os._exit(42)` 重启路径本轮未真机跑（沙箱未设 `RETROSIN_LAUNCHER=1`）；下次发新版本时一并端到端验证。

## 10. 2027-01-01 README 改为中文主文件、英文同步镜像

按「中文为主，中英文要同步」调整模型服务 README 约定，替代 §9.1 中 `9e6be3d` 的「`README.md` 英文 / `README.zh-CN.md` 中文」方案：

| 项 | 调整后 |
| --- | --- |
| 中文（主文件 / 权威版本） | `model-backend/README.md`（原 `README.zh-CN.md` 内容迁入，顶部切换 `**简体中文** \| [English](README.en.md)`） |
| 英文（同步镜像） | `model-backend/README.en.md`（16 章完整镜像，与中文 855 行 / 854 行逐节对齐；声明中文为主，冲突以中文与代码为准） |
| 已删除 | `README.zh-CN.md`（`git mv` + 重写） |

同步更新的引用与清单（使改英文 README 也能触发文档站、更新时也能带上两份 README）：

- `model-backend`：`.github/workflows/docs-pages.yml`（paths `README.en.md`）、`app/services/self_update.py`（`MANAGED_FILES`）、`scripts/build-portable.py`（`INCLUDE_FILES`）、`README-快速开始.txt`、`SUPPORT.md`、`CONTRIBUTING.md`、`.github/PULL_REQUEST_TEMPLATE.md`、`docs/README.md`、`docs/engineering/development.md`、`docs/engineering/release.md`、`docs/engineering/docker-publish.md`、`docs/reference/faq.md`。
- 根仓库：`README.md`（版本三处一致口径）、`docs/retrosyn/20-update-mechanism.md`（备份/受管清单）、`docs/retrosyn/22-release-and-deploy.md`（版本载体与 docs 触发路径）。
- 说明：§9.1 中 `9e6be3d` / `e0c539e` 为历史记录，保留原文不改；`core/` 下 vendored 文件与 `docs/installer-fixes-2026-12-27.md` 历史记录不动。

## 11. 2027-01-01 模型服务后台登录与用户前端登录分别记录（v0.3.16 / CoreFlow v3.0.8）

用户需求：模型管理后台登录和用户前端登录要能在 CoreFlow「登录设备」里分别记录，模型后台使用不同的显示名（已确认显示名「模型服务后台」，版本 `v0.3.16` / `v3.0.8`）。

| 仓库 | 改动 | 提交 / 产物 |
| --- | --- | --- |
| 云端 `backend` | `LOGIN_CLIENT` 新增 `model-admin`（`resolveLoginClient` 白名单接受，显式值优先于设备码兜底）；`api/admin/v1/logs.js` 筛选 enum + 导出文案「模型服务后台」；`session_tokens` 新列 `login_client`（迁移 `20270101000001-session-tokens-add-login-client.js`，幂等）；`createSession` 写 `login_client` 与 `sessionData.loginClient`；`getSession` DB 恢复 / `refreshSessionCore` / `liveSessionToRow` / `session-repo` 属性 / 自助 `formatDeviceList` 投影 `loginClient`；管理端会话列表自动透出 `login_client` | `2d0ae6c` → 自动部署 `DEPLOY_OK 2d0ae6c…`（迁移已执行） |
| 模型服务 `model-backend` | `cloud_sync.py` 新增 `ADMIN_LOGIN_CLIENT = "model-admin"`；`_bind_session` 发 `X-RetroSyn-Client: model-admin`，`_request`/`adopt_tokens` 支持 `client`（普通同步仍 `model-service`）；`main.py` 同源 `/api` 代理对认证类路径（`oauth2.1`/`auth v1`/`user v1`/`verify v1`）标记 `model-admin`；`admin.py` `cloud_adopt_token` 透传 `client`；`admin_ui/core/app.js` 登录请求体 `client: 'model-admin'`；版本 0.3.16（`?v=0.6.10`、README/文档同步） | `087dfc7` + tag `v0.3.16`；zip 1063305 字节 sha256 `6d9f279e…`；GitHub Release 上传；endpoint release 0.3.16（size 1063305） |
| `CoreFlow`（管理后台） | `types.ts` 的 `LogFilters.client` 加 `'model-admin'`、`MyDeviceRow.loginClient?`、`UserSessionRow.login_client?`；`loginLogSummary.ts` `LOGIN_CLIENTS` 加「模型服务后台」；`logFilters.ts` 描述兼容；`login-log` 筛选下拉加「模型服务后台」；`Profile.vue` / `Devices.vue` / `UserProfileDrawer.vue` 的 `deviceKind`：`model-admin` → 「模型服务后台」 | `70ab51e7` + tag `v3.0.8` → Release 发布 → Actions 成功 → 回写 `f675dc8` → 自动部署 `DEPLOY_OK f675dc8…` |

设计口径：
- 设备列表按 `(app_id, device_id)` 合并为一行；`app_id` 语义为：`retrosyn` = 用户客户端 / 使用模型的地方，`model-retrosyn` = 模型服务后台（独立 OAuth 客户端，`permission_app_id='retrosyn'` 复用权限域）。因此同一台机器上的用户前端与模型服务后台登录是**两条独立设备卡片**，不再被合并；代表行带出各自 `login_client`（`web` / `model-service` / `model-admin`），旧行无 `login_client` 按 `web`（浏览器）显示。
- 生产开启 `session.cookieScopedByApp: true` 后，`sidCookieCandidates()` 按 `permission_app_id` 认领同权限域兄弟客户端 cookie（`/api/retrosyn/*` 可认 `sid_model-retrosyn`，`/api/admin/*` 仍只认 `sid_admin`），避免模型后台登录后被判 401 误弹本地管理密码门。
- 登出入口（`auth/v1/logout`、`oauth2.1/logout`、`admin/v1/session/logout`）传 `revokeLongLived: true`，同步删除 Redis `session`/`refresh`/`session_family`/`user_sessions`/`user_refresh` 并 DB `revoked=true`，杜绝凭 `sid_r` 调 `/auth/v1/refresh-session` 复活会话；模型后端登出校验云端返回码，业务请求不再携带 `sid_r`。
- 旧模型端（<0.3.16）仍发 `model-service`，不影响；云端已先部署，`model-admin` 枚举/白名单已生效后再发模型端与 CoreFlow。
- 本机管理密码登录（`/admin/api/auth/login`）是本地鉴权不写云端日志，不受影响；云端登录日志来源筛选项已含「模型服务后台」，历史记录不变。

验证：backend `node --check` + eslint 0 error；model-backend `compileall` 通过；scaffold `typecheck`（vue-tsc + 7 项检查）通过、`vitest run` 8 文件 45 用例全过、`vite build` 成功；5007 静态站 `Devices-*.js` / `logFilters-*.js` 含「模型服务后台」；`/v1/health/ready` 与 5007 首页 200；endpoint.json Pages 线上为 0.3.16。
