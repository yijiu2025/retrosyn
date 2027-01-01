# retrosyn

有机合成分析与实验记录软件（retrosyn）总仓库。

**一句话定位**：项目化、移动优先的有机合成分析与实验记录应用。Android（Tauri 2）+ PWA 共用一套 Vue 前端；
**本地离线可用**（查看/编辑路线、实验记录、草稿），**远程分析按需联网**（单步/多步搜索、LLM 工艺分析）。

## 当前线上状态（2026-12-31）

| 组件 | 版本 / 提交 | 线上地址 | 代码仓库 |
| --- | --- | --- | --- |
| 云端后端（Fastify + MySQL + Redis） | `b9b1654`（含 `5c9fbb5`） | <http://103.236.82.211:5005> | `yijiu2025/retrosyn-backend` → `backend/` |
| 管理后台（CoreFlow，静态站） | **v3.0.7**（`f1fdedf2`） | <http://103.236.82.211:5007> | `yijiu2025/CoreFlow`（`Desktop/nodeServers`） |
| 模型服务（retrosyn-infer，便携版） | **v0.3.15**（`6086944`） | 用户本机 `http://127.0.0.1:8001` | `yijiu2025/retrosyn-infer` → `model-backend/` |
| 客户端前端（Vue 3 + Vite + Tauri 2） | 开发中 | — | `frontend/`（独立 git 仓库，有未提交本地改动） |
| 更新分发 / 根仓库 | `endpoint.json` release `0.3.15` | <https://yijiu2025.github.io/retrosyn-infer/endpoint.json>（主，GitHub Pages 发布 `model-backend/docs/public/endpoint.json`）；<https://yijiu2025.github.io/retrosyn/endpoint.json>（旧地址兼容镜像） | `yijiu2025/retrosyn-infer` → `model-backend/docs/public/endpoint.json`；根仓库 `endpoint.json` 同步 |

- 模型服务便携包：`dist/RetroSyn-Node-0.3.15.zip`（1,033,199 字节，sha256 `ae2ec632783dc193dd923d32fbb8802834520faae6ad5e77c2a6996c53c19366`）。
- 模型服务文档站：<https://yijiu2025.github.io/retrosyn-infer/>（VitePress，`.github/workflows/docs-pages.yml`）；容器镜像双库：`docker.io/qirly/retrosyn-infer` + `ghcr.io/yijiu2025/retrosyn-infer`（`.github/workflows/docker.yml`）。
- 关键信息（服务器/密钥/部署脚本/恢复说明）备份在 `backup-20261231/`（**已 gitignore，含明文密钥**，迁移到 Mac 时整目录拷走）。
- 详细现状与记录见 [docs/retrosyn/23-project-status.md](./docs/retrosyn/23-project-status.md)。

## 目录结构

| 目录 | 内容 | 状态 |
| --- | --- | --- |
| `frontend/` | 前端（Vue 3.5 + TS + Vite + Pinia + LiquidGlass-Vue + Tauri 2 Android/PWA）；手机优先，桌面大屏适配 | 开发中（独立 git 仓库，工作区有未提交改动） |
| `model-backend/` | 模型服务（Python 3.10 便携 + FastAPI + RetroChimera/ForwardChimera；RSIP v1 统一 `POST /`；`/admin`；零 `.env`） | **v0.3.15 已发布**，本机 `runtime/` 已装好 |
| `backend/` | 云端后端（Fastify 独立工程，含 `retrosyn` 应用模块；push main 自动部署） | 已上线，设备身份/派单/充值/审计已加固 |
| `docs/retrosyn/` | 架构、数据、页面/按钮、目录函数、计划与反馈记录（01–23） | 已整理 |
| `scripts/` | `update-endpoint.py`（改 endpoint.json，主写 `retrosyn-infer` 并兼容同步根仓库）、`auto-release.py`、`server-deploy/`（服务器部署脚本源） | 已整理 |
| `dist/` | 模型服务便携包构建产物（本地产物，不入 git） | 仅保留 0.3.15，4.9M |
| `backup-20261231/` | 本机关键信息备份（密钥/SSH/工具/部署脚本/恢复说明） | **含密钥，禁止入库** |
| `.tmp/` | 运维小工具（`rs_ssh.py` / `rs_put.py` / `rs_sftp.py` / `github_release_upload.py` 等，gitignored） | 仅保留工具 |

> 三个子仓库各自独立 git，根仓库通过 `.gitignore` 排除 `/backend/`、`/frontend/`、`/model-backend/`；
> 根仓库负责 `docs/`、`endpoint.json`（旧地址兼容镜像）、`scripts/`；更新标志主源在 `model-backend/docs/public/endpoint.json`，随文档站发布到 `https://yijiu2025.github.io/retrosyn-infer/endpoint.json`。

## 快速开始

### 模型服务（model-backend，用户本机）

```bash
cd model-backend
# Windows：双击 start.bat；Linux/macOS：./start.sh
# 已装好环境时直接后台启动：
./start.sh --no-open          # 或 Windows: start.bat
# 管理后台 http://127.0.0.1:8001/admin ；健康检查：
curl http://127.0.0.1:8001/v1/health
```

- 模型权重目录：本机配置为 `F:\retrochimera\models`（`data/infer.sqlite3` 里 `rs:MODELS_DIR`，也可在后台「设置」改）。
- 首次加载某模型时会重建 `data/rule_cache/`（已清理，不随仓库/包分发；约多等 30~120 秒，之后命中缓存 ~30 秒加载）。
- 详细说明：[model-backend/README.md](./model-backend/README.md)（安装、Linux 兼容、权重下载、接口、GPU 换装、FAQ）。

### 云端后端（backend，服务器自动部署）

```bash
cd backend
cp .env.example .env        # 按需填写 DB / Redis / 密钥
npm install
npm run migrate
npm run setup:admin         # 首次创建管理员（按脚本提示）
npm run dev                 # http://127.0.0.1:3000
```

独立部署：`backend/` 自带 `Dockerfile`、`docker-compose.yml`、`docker/`、`.env.docker.example`。
生产由 GitHub webhook 自动部署到 `103.236.82.211`（`/opt/retrosyn-backend`，pm2 `retrosyn-backend`），流程见文档 22。

## 发版与部署（硬规则）

1. **任何正式 Release / `endpoint.json` 的 `release` 段变更前，必须先与用户确认版本号**；每次先 `git pull --ff-only origin main`。
2. 模型服务版本号三处一致：`app/config.py VERSION`、`app/admin_ui/index.html ?v=`、`README.md` / `README.zh-CN.md`；
   构建 `python scripts/build-portable.py --out ../dist/RetroSyn-Node-X.Y.Z --zip`，把 sha256/size 填进 `model-backend/docs/public/endpoint.json`（并同步根仓库 `endpoint.json`）。
3. 后端：push `main` → webhook（`/__deploy/webhook` → 127.0.0.1:9188）→ `/usr/local/bin/retrosyn-deploy.sh <sha>`；
   并发部署会自动串行（flock 等待 + superseded 跳过），失败自动回滚并邮件告警。
4. 管理后台：CoreFlow 打 tag + Release → Actions 回写 `release/admin` → webhook 同步静态站 `/opt/retrosyn-admin/admin`。

完整清单：[docs/retrosyn/22-release-and-deploy.md](./docs/retrosyn/22-release-and-deploy.md)（先看这个）。

## 文档

- 总入口：[docs/retrosyn/README.md](./docs/retrosyn/README.md)
- 项目现状与清理汇总：[docs/retrosyn/23-project-status.md](./docs/retrosyn/23-project-status.md)
- **发版与自动部署流程**：[docs/retrosyn/22-release-and-deploy.md](./docs/retrosyn/22-release-and-deploy.md)
- 更新机制（endpoint.json / 一键更新）：[docs/retrosyn/20-update-mechanism.md](./docs/retrosyn/20-update-mechanism.md)
- 设备身份固定与算力贡献：[docs/retrosyn/18-user-binding-and-compute-contribution.md](./docs/retrosyn/18-user-binding-and-compute-contribution.md)
- 三仓库/目录与 GitHub 计划：[docs/retrosyn/14-repo-and-github-plan.md](./docs/retrosyn/14-repo-and-github-plan.md)

## 约定

- 全仓 LF（`.gitattributes` 强制）；仅 `*.cmd` / `*.bat` 用 CRLF。
- 提交遵循 Conventional Commits（中文）；`main` 主干 + `feature/*` 短支线；不提交 `.env*`、密钥、`backup-*/`、`.tmp/`。
- 服务器 / 数据库 / SSH 等敏感信息在 `backup-20261231/README-恢复说明.md` 与 `.tmp/`，不在仓库明文回显。
