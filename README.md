# retrosyn

有机合成分析与实验记录软件（retrosyn）总仓库。

## 目录结构

| 目录 | 内容 | 状态 |
| --- | --- | --- |
| `frontend/` | 前端（Vue 3.5 + TS + Vite + Pinia + LiquidGlass-Vue + Tauri 2 Android/PWA）；手机优先，桌面大屏适配 | 待初始化 |
| `model-backend/` | 模型提供后端（Python 3.9 + FastAPI + RetroChimera；多用户；RSIP v1；`/admin`；`--connect`） | 待初始化 |
| `backend/` | 服务器后端（基于 CoreFlow 复制的独立 Fastify 后端，可单独部署；后续新增 `retrosyn` 应用模块） | 已复制基础工程 |
| `docs/retrosyn/` | 架构、数据、页面/按钮、目录函数、计划与反馈记录 | 已整理 |

## 快速开始（backend）

```bash
cd backend
cp .env.example .env        # 按需填写 DB / Redis / 密钥
npm install
npm run migrate
npm run setup:admin         # 首次创建管理员（按脚本提示）
npm run dev                 # http://127.0.0.1:3000
```

独立部署：`backend/` 自带 `Dockerfile`、`docker-compose.yml`、`docker/`、`.env.docker.example`，可独立构建镜像。

## 文档

- 总入口：[docs/retrosyn/README.md](./docs/retrosyn/README.md)
- **发版与自动部署流程（先看这个）**：[docs/retrosyn/22-release-and-deploy.md](./docs/retrosyn/22-release-and-deploy.md)
- 更新机制（endpoint.json / 一键更新）：[docs/retrosyn/20-update-mechanism.md](./docs/retrosyn/20-update-mechanism.md)
- 三仓库/目录与 GitHub 计划：[docs/retrosyn/14-repo-and-github-plan.md](./docs/retrosyn/14-repo-and-github-plan.md)
- 开发规范：`.claude/skills/fullstack-rules`（v2.14.0，位于原 CoreFlow 工作区；开发时按该 skill 执行）

## 约定

- 全仓 LF（`.gitattributes` 强制）；仅 `*.cmd` / `*.bat` 用 CRLF。
- 提交遵循 Conventional Commits（中文）；`main` 主干 + `feature/*` 短支线；不提交 `.env*` 与密钥。
