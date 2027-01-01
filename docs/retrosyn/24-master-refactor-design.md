# 24 · 极致工程化重构总设计（五大目标 · 分阶段落地）

> 📐 **设计稿 · 待评审**（2027-01-01）。本文把「性能 100× / 代码量 −90% / BUG 清零 / 无约束重新设计 / 顶级工程标准」五个目标翻译成**可测量、可验收、可回滚**的工程方案。
> **范围说明**：本文覆盖项目集群全貌；若只处理模型后台单项目，请以 `model-backend/docs/engineering/master-refactor-design.md` 为准（ baselines、BUG 清单与阶段计划均按该仓库单独测算）。
> 前置文档：[03 总体架构](./03-architecture.md)、[11 开发计划](./11-roadmap-and-testing.md)、[17 模型侧框架](./17-model-side-framework.md)、[19 后台审计](./19-admin-ui-audit.md)、[22 发版部署](./22-release-and-deploy.md)、[23 项目现状](./23-project-status.md)。

---

## 0. 承诺边界（先说真话，再给方案）

顶级工程师的第一条标准是**不报虚数**。五个目标必须按「作用对象」拆开，否则不可验收：

| 目标 | 可实测达成的对象 | 不能literal达成的对象 | 本文采用的验收口径 |
| --- | --- | --- | --- |
| 性能 100× | 局部 DOM diff（已实测 >10000×）、静态传输 gzip（≈75~80%）、轮询放大倍数（可降低 5~20×）、重复构建产物体积（−95.9%） | 端到端推理耗时（由 GPU/模型计算主导，前端改动贡献 0）；公网 RTT | 按**分项路径**给基线→目标→测量脚本，不声称整体 100× |
| 代码量 −90% | **部署产物字节数**：实测 611.9 MB → 25.0 MB（−95.9%，功能零损失） | **手写源码行数**：零功能损失下，组件化+单一数据源预计 −55~70%；硬砍到 10% 等于换栈重写，必有行为回归风险 | 区分「产物体积」与「手写源码」，分别设门禁 |
| 所有潜在 BUG 提前解决 | 可枚举、可复现、可构造测试的风险面 | 未知未知（unknowable unknowns） | 建立「审计清单 + 自动化门禁 + 混沌演练」三层防线 |
| 无约束重新设计 | 目标态架构、协议、目录、迁移路径 | 直接推倒线上稳定版本 | 目标态 + 双写/影子流量迁移，不停机 |
| 顶级工程标准 | 度量驱动、每次改动可回滚、回归门禁、诚实暴露问题 | — | 每阶段必须有基线、验收、回滚三件套 |

---

## 1. 现状基线与测量方法

### 1.1 三仓库 + 线上拓扑（2027-01-01 实测）

| 组件 | 仓库 / 路径 | 技术栈 | 线上形态 |
| --- | --- | --- | --- |
| 计算面 | `E:/retrosyn/model-backend`（`yijiu2025/retrosyn-infer`） | Python 3.10 / FastAPI + 多进程模型 worker + 原生 ESM 管理后台 | 本地便携版 `127.0.0.1:8001`；`VERSION=0.3.16`，资源 `?v=0.6.13` |
| 控制面 | `E:/retrosyn/backend`（`yijiu2025/retrosyn-backend`） | Node 22 / Fastify + MySQL + Redis | `103.236.82.211`，pm2 `retrosyn-backend`，push `main` → webhook 自动部署 |
| 业务前端 | `backend/webapps/retrosyn/` | Vite 构建产物（由 CoreFlow `release/admin` 同步） | 静态托管，当前 `index.html` 仅引用 2 个入口文件 |
| 分发与运维 | `E:/retrosyn` 根仓库 | `endpoint.json` + `scripts/server-deploy/` | 部署锁 `flock -w 600`、watchdog、失败/恢复邮件 |

### 1.2 代码量基线（脚本：`python -B` 遍历，排除 `node_modules`/`runtime`/`data`/`__pycache__`）

| 范围 | 文件数 | 行数 / 体积 | 说明 |
| --- | --- | --- | --- |
| `model-backend/app/**/*.py` | 58 | 18,577 行 / 789 KB | 网关、服务层、管理路由 |
| `model-backend/app/admin_ui`（JS/CSS/HTML） | 90 | 9,141 行 / 1,402 KB | 76 个无构建 ES Module，无压缩、无 gzip |
| `backend/src/**/*.js` | 556 | 100,501 行 / 4.0 MB | API / app / framework / models |
| `backend/webapps/retrosyn/assets` | **653** | **6,378,536 行 / 611.9 MB** | **仅 16 个文件 / 25.0 MB 从 `index.html` 可达** |
| `backend/migrations` + `scripts` | — | 12,133 行 | 迁移与运维脚本 |
| 根仓库 `scripts` + `docs` | 34 | 6,362 行 | 部署脚本与设计文档 |

> **关键发现（P0 即可兑现）**：`backend/webapps/retrosyn/assets` 累计了约 24~31 次 Vite 历史构建的哈希文件（`index` 129 份、`RouteDetailView` 31 份、`StepDetailView` 31 份…），`index.html` 只引用 `index-C1eFPi5t.js` 与 `index-DpvAYztJ.css`。按引用图做可达性分析：**可达 16 文件 / 25.0 MB，陈旧 637 文件 / 586.9 MB，可无损削减 95.9%**。

### 1.3 性能基线（本机实测，非估算）

| 路径 | 当前值 | 瓶颈归因 |
| --- | --- | --- |
| 管理后台静态传输 | `admin.css` 104,863 B、`models.js` 34,446 B、`app.js` 10,342 B；**Content-Encoding: 无，Cache-Control: no-store** | gzip 后可分别降至 21,338 / 9,935 / 3,807 B（−71%~−80%）；每次刷新全量重下 1.34 MB |
| 分区渲染判重 `paintZone` | FNV-1a 32 位逐字符哈希，46 KB HTML ≈ **232 µs/区/次** | 已改 WeakMap 精确比对 ≈ **0.014 µs/区/次**（>10000×，且消除碰撞） |
| 首屏请求数 | `auth/status` + `whoami` + `update/check` + `update/notify` + `cloud/status` + 页面 load ≈ **6+ 并发请求** | 串行依赖少但请求放大；外网 `update/check` 超时最长 12 s |
| 轮询放大 | 概览/模型/算力/任务 5 s；模型加载中 1.2 s；日志 8 s；调试 6 s | 单标签 12~50 req/min；N 个标签线性放大；每轮全量 JSON + 全量 HTML 生成 |
| 后端 DB 访问 | `store.py` 每次调用 `_connect()` 新建 SQLite 连接 | 高频轮询下连接建立与 PRAGMA 开销累积 |
| 推理耗时 | 模型加载秒~分钟级，单次推理百毫秒~秒级 | **管理后台任何优化对推理 P50/P95 影响为 0**；优化须落在调度/队列/缓存/模型进程 |

### 1.4 测试方法固化（P0 建立基线仓库 `.bench/`）

- 前端：`node .bench/cdp_perf.mjs` —— CDP 采集 `Performance.getMetrics`（ScriptDuration / LayoutDuration / RecalcStyleDuration）、首屏导航时间、每轮静默刷新 CPU 时间、传输字节数。
- 后端：`python -B .bench/api_bench.py` —— 对 `/admin/api/{overview,users,models,logs,about}` 做 100 次串行 + 20 并发压测，输出 P50/P95/P99、响应体大小。
- 产物：`python -B .bench/reachability.py` —— 从 `index.html` 做静态引用图可达性分析，输出可清理文件清单（**先 dry-run，后清理**）。
- 功能等价：页面/按钮/接口清单快照（[06](./06-ui-pages-and-buttons.md)、[19](./19-admin-ui-audit.md)）作为回归基线。

---

## 2. 目标 → 可验收指标（DoD）

| 编号 | 目标 | 验收指标 | 门禁 |
| --- | --- | --- | --- |
| G1 | 性能 100× | ① DOM diff 单项 >10000×（已达成）；② 静态传输字节 −75%+；③ 轮询请求数 −80%+（聚合+增量）；④ 概览首屏可交互时间 −50%+；⑤ 静态资源缓存命中率 >95% | 每阶段跑 `.bench` 对比，不允许回退 |
| G2 | 代码 −90% | ① 部署产物字节 −95.9%（P0 即达成，已验证可达）；② 手写源码 −55~70%（P3~P4 组件化后按行数核对）；③ **功能清单 100% 保留**（逐按钮/逐接口回归） | 少一个按钮或改一个接口契约即判定不通过 |
| G3 | 潜在 BUG 清零 | ① 第 6 节审计清单全部关闭；② `ast.parse` / `node --check` / ESLint / Ruff 零错误；③ XSS/路径穿越/SSRF/越权 4 类安全用例 100% 通过；④ 并发与回滚演练通过 | 未关闭 P0/P1 禁止进入下一阶段 |
| G4 | 重新设计 | 第 3 节目标态落地；旧接口保持兼容层至少 2 个版本 | 双写一致率 100%，灰度可一键切回 |
| G5 | 顶级工程标准 | 每阶段有基线、验收、回滚；变更可观测；文档与代码同步 | 未按模板提交不予合并 |

---

## 3. 目标态总体架构（重新设计）

### 3.1 分层与数据流

```
┌────────────────────────── 呈现面（Presentation） ──────────────────────────┐
│  Vite + TypeScript + 组件化 SPA（管理后台 / 业务前端共用设计系统）          │
│  单一状态容器（数据归一化 + 选择器）+ 渲染器（虚拟列表 / 脏区更新）         │
│  Transport：REST 聚合读 + 命令写 + SSE 增量推送（断线自动重连 + 游标续传）  │
└───────────────────────────────┬────────────────────────────────────────────┘
                                │ 1 个聚合读 / 1 条 SSE 流（替代 N 个 5s 轮询）
┌───────────────────────────────▼────────────────────────────────────────────┐
│  BFF / 聚合层（控制面内，Fastify 与 FastAPI 各自一份薄适配）                 │
│  • 页面级聚合：/admin/api/view/:page 一次返回该页全部所需数据                 │
│  • 增量协议：{ cursor, changes[], snapshot? }，无变化返回 304 / 空差异        │
│  • 统一错误模型 + 追踪 ID + 限流/熔断                                        │
└──────────┬─────────────────────────────────────────────┬────────────────────┘
           │ 命令 / 读模型                                │ 事件流
┌──────────▼─────────────┐                   ┌───────────▼─────────────────┐
│ 服务层（单一事实源）    │                   │ Event Bus（进程内 + Redis）  │
│ • Schema 单一数据源     │ ────发布──────▶   │ model.state / job.progress / │
│ • 配置/鉴权/计费/调度   │                   │ provider.busy / update.state │
│ • Repository 抽象      │                   └───────────┬─────────────────┘
└──────────┬─────────────┘                               │
┌──────────▼─────────────────────────────────────────────▼────────────────────┐
│ 数据面：SQLite(WAL, 单写连接) / MySQL + Redis + 对象存储                     │
└───────────────────────────────┬─────────────────────────────────────────────┘
                                │ RSIP v1 / Provider Pull
┌───────────────────────────────▼─────────────────────────────────────────────┐
│ 计算面：FastAPI 秒起 API + 常驻模型 worker + 调度器 + 自更新/回滚             │
└─────────────────────────────────────────────────────────────────────────────┘
```

### 3.2 关键设计决策（ADR 摘要）

| ADR | 决策 | 理由 | 代价 / 缓解 |
| --- | --- | --- | --- |
| ADR-1 | **渐进式重构 + 兼容层**，不推倒重写 | 线上已有用户、密钥、设备码、积分流水、部署脚本；重写必然破坏数据 | 兼容层保留 2 个版本，按页灰度切换 |
| ADR-2 | **页面级聚合读 + 增量游标**替代 N 个 5s 轮询 | 请求数从 O(页面模块数) 降为 O(1)，且无变化不传 payload | 需维护变更版本号 / dirty 标记 |
| ADR-3 | **Command / Query 分离**：写走明确命令接口并推进游标，读走聚合视图 | 消除「写后忘了刷新哪一页」与多接口状态不一致 | 写命令返回新游标，前端立即可用 |
| ADR-4 | **Schema 单一数据源**：`_SCHEMA_META` / `runtime_config.SCHEMA` / `boot_config.SCHEMA` 合并生成校验、默认值、前端表单 | 现在存在三份 schema，是重复代码与「开关放错位置」的根因 | 需一次性迁移校验逻辑与兼容性测试用例 |
| ADR-5 | **Vite + TypeScript 构建**，产物内容哈希 + `immutable` 长缓存，HTML `no-store` | gzip/brotli 精准压缩 + 缓存命中，解决 1.34 MB 无压缩重下 | 保留 `scripts/build-admin.mjs` 单命令构建，不改变启动方式 |
| ADR-6 | **装饰性 UI 与策略控制分离**的布局约束写入设计系统与自动化检查 | 用户明确指出「信息展示的地方不应该设置开关」；同类问题靠人肉检查会复发 | 统计卡组件不接受交互 slot；CI 检查 `.stat` 内无 `button`/`switch` |
| ADR-7 | **SQLite WAL + 单写连接 + 读连接池**；MySQL 侧保留事务与迁移 | 消除每请求建连开销，降低锁竞争 | 写锁统一经 `_WRITE_LOCK`，迁移需双写验证 |
| ADR-8 | **部署产物清理 + 构建产物 GC**纳入 CI | 611.9 MB 中 586.9 MB 是历史残留，且拖慢部署与备份 | 只删未被当前 `index.html` 引用图覆盖的文件，保留最近 1 份备份 |

### 3.3 核心接口契约（目标态）

```
GET /admin/api/view/:page?cursor=<n>
→ 200 {
    "cursor": 1024,
    "page": "users",
    "changed": ["stats", "policy", "rows"],
    "data": { ... },          // 仅 changed 对应的数据；cursor 未变时 204
    "trace_id": "..."
  }

GET /admin/api/events?cursor=<n>           // SSE，推送 {cursor, page, kind}
POST /admin/api/command/<name>             // 统一写命令，返回 {ok, cursor, data}
```

兼容策略：旧 `/admin/api/users`、`/settings`、`/overview` 等全部保留，内部复用同一查询函数，视图层只做组装；前端按页灰度切到 `/view/:page`。

---

## 4. 性能 100× 工程方案（分路径量化）

| # | 路径 | 基线 | 目标 | 手段 | 测量 |
| --- | --- | --- | --- | --- | --- |
| P1 | 分区 HTML 判重 | 232 µs/区/次 | 0.014 µs | WeakMap 原文精确比对（**已落地**） | Node microbench |
| P2 | 静态传输体积 | 1,402 KB 未压缩、no-store | ≈280 KB gzip + 命中缓存 | GZipMiddleware / brotli；内容哈希 `immutable`；HTML `no-store` | `curl -H 'Accept-Encoding: gzip'` |
| P3 | 轮询请求放大 | 12~50 req/min/标签 | ≤3 req/min/标签（**≥5~16×**） | 聚合视图 + SSE + 后台状态变更主动推送；页面隐藏暂停 | CDP Network 计数 |
| P4 | 首屏请求数 | 6+ | 2（`whoami` + `/view/:page`），更新检查移后台 | 合并 auth/status 与 whoami；`update/check` 不阻塞首屏 | CDP Network waterfall |
| P5 | 重复重绘 | 数据表全表 `innerHTML` | 仅脏行/虚拟化视口 | keyed diff + `DocumentFragment`；>500 行启用虚拟滚动 | `Performance.getMetrics` |
| P6 | SQLite 连接开销 | 每调用建连 | 单写连接 + 读连接复用 | Repository 统一连接管理；WAL + busy_timeout | `api_bench.py` P95 |
| P7 | 推理链路调度（独立域） | 队列等待 / 模型冷启 | 空闲预热 + 优先级队列 + 多节点均衡 | 已有繁忙度上报与均衡派单，补齐 lease 过期回队与冷启预测 | 压测与灰度节点 |

> **说明**：P1 单项已 >10000×；P2+P3+P4 叠加可使「管理后台轮询+首屏」综合开销达到一个数量级以上改善。**推理 P50/P95 不属于管理后台优化作用域**，需单独以模型吞吐为目标立项。

---

## 5. 代码量 −90% 方案（功能一个不能少）

### 5.1 削减来源分解

| 来源 | 基线 | 目标 | 削减 | 功能影响 |
| --- | --- | --- | --- | --- |
| A. 陈旧构建产物 | 611.9 MB / 653 文件 | 25.0 MB / 16 文件 | **−95.9%**（实测可达） | 零：`index.html` 引用图不变 |
| B. 手写前端源码 | 7,475 行 JS / 76 文件 | ≈3,000 行 TS/组件 | −60% | 零：按 14 页 × 全按钮矩阵回归 |
| C. 三份配置 Schema | `runtime_config` + `_SCHEMA_META` + `boot_config` 重复定义 | 单一 schema 生成默认值/校验/表单 | −70% 相关代码 | 零：兼容性用例覆盖旧键名 |
| D. 页面间重复逻辑 | 轮询、弹窗、表格、统计卡、空态、错误横幅各页复制 | 共享 hooks + 设计系统组件 | −50% 相关代码 | 零 |
| E. 后端重复路由样板 | `admin.py` 70+ 路由手写参数解析与日志 | 命令注册表 + 统一错误/审计装饰器 | −30~40% | 零：保持路由路径与响应字段不变 |

**合计**：部署产物 −95.9%（已实测），手写源码预计 −55~70%。**若要求手写源码本身也 −90%，唯一路径是换用声明式低代码/框架并放弃部分现有自定义交互——这与「功能一个不能少」冲突，需你明确取舍。**

### 5.2 功能等价性保障矩阵

- 页面清单：概览、用量统计、任务中心、模型管理、安装模型、接入指南、Key 管理、接口文档、模型调试、账号与同步、算力共享、运行日志、系统设置、关于（14 页，逐页截图快照）。
- 交互清单：全部 `data-nav`、`data-global`、`data-uact`、`data-doc-*`、`data-ac`、`data-ab` 动作点（自动化 DOM 快照对比）。
- 接口清单：`admin.py` 现有全部路由 + 响应字段契约（OpenAPI 快照 diff，只允许新增字段，不允许删除/改类型）。
- 业务不变量：Key 鉴权、Key 积分原子扣减与流水守恒、设备码身份、Provider 租约与繁忙度、自更新备份/回滚、部署锁与幂等。

---

## 6. 潜在 BUG 全量审计与预防体系

### 6.1 本轮已修复（8 项，均已验证）

| # | 文件 | 缺陷 | 修复与验证 |
| --- | --- | --- | --- |
| 1 | `core/util.js` | `confirmDialog` 取消/关闭不可感知，开关状态与实际配置脱节 | 返回 `Promise<boolean>`；CDP 实测取消后开关回滚 |
| 2 | `core/util.js` | `openModal` 未清理旧 `modalCloseHook`，弹窗钩子串台 | 每次打开先清空 |
| 3 | `core/state.js` | 加载失败横幅直插 `e.message`，可注入 HTML | `esc()` 转义 |
| 4 | `core/state.js` / `pages/about.js` | 异步更新检查跨页返回后覆盖当前页面 | `state.page` 守卫 |
| 5 | `core/state.js` | FNV 32 位哈希判重存在碰撞风险 | WeakMap 精确比对 |
| 6 | `app/services/self_update.py` | 未拦截 Windows 盘符路径 `C:/...`，且边校验边解压留半安装 | 先全量校验再落盘；恶意 zip 测试通过、`main.py` 未被改写 |
| 7 | `app/services/store.py` | 积分扣减超余额只 clamp 余额，流水 `delta` 不一致 | 按实际扣减写流水；实测 -100/余额 30 → delta=-30、余额 0 |
| 8 | `app/api/routes/admin.py` / `pages/users.js` | 充值/扣减提示用请求值而非实际值 | 返回 `delta`，前端按真实值提示 |

### 6.2 待排查风险清单（按严重度，逐项关闭）

| 级别 | 区域 | 潜在风险 | 排查与修复策略 |
| --- | --- | --- | --- |
| **P0** | 自更新 `_apply_zip` | 符号链接条目、超大单条目解压炸弹、`_run` 回滚边界 | 拒绝 `S_IFLNK`；单条目与总解压体积上限；回滚前后 hash 校验 |
| **P0** | 鉴权与令牌 | `X-Admin-Token` 在前端 `sessionStorage`；管理后台同源 iframe 登录的 postMessage 校验 | 增加 `Origin` 白名单与 nonce；令牌绑定会话；敏感操作二次确认 |
| **P0** | SSRF / 外链 | `provider_server`、自定义推理 URL、镜像地址 | 统一 SSRF 守卫（私网/元数据/十进制 IP/IPv6 映射/重定向）；外链仅允许白名单 HTTPS |
| **P0** | 部署链路 | webhook 重复投递、部署锁超时、回滚脚本竞态 | 幂等键 + `flock` + watchdog 状态机单测 + 故障注入演练 |
| **P1** | 积分与配额 | 并发扣减/退费/管理员调增的流水守恒；失败退费漏记 | 属性测试（随机并发序列）验证 `Σdelta == balance` |
| **P1** | 设备身份 | 匿名行升级托管行、跨账号绑定、离线后重连 | 幂等用例 + 数据库唯一约束 `(device_code)` |
| **P1** | 前端竞态 | 所有异步 `load()` / 命令回调的跨页返回、重复点击、慢请求覆盖新请求 | 统一 `AbortController` + `state.page` + 请求序号（已部分具备，P1 全覆盖） |
| **P1** | 事件监听泄漏 | 每次 `paint()` 重建 DOM 后旧监听随节点回收，但 `document`/`window` 级监听需只绑一次 | 静态审计 + 长时运行内存曲线 |
| **P1** | SQLite / MySQL | 迁移幂等性、WAL checkpoint、长事务阻塞 | 迁移重放测试 + 慢查询日志 |
| **P2** | 窄屏与可访问性 | 表格横向滚动、焦点丢失、`aria-label` 覆盖 | Playwright 390×844 截图回归 + axe 基础检查 |
| **P2** | 文案与信息架构 | 「统计区放控制」类不协调再次出现 | 设计系统约束 + CI 禁止 `.stat` 内交互元素 |

### 6.3 自动化防线（CI 门禁）

1. **静态**：`ast.parse` / `node --check` / Ruff / ESLint / `grep` 规则（`.stat` 内无 `button|switch`、无未 `esc` 的动态属性、无硬编码内网 IP）。
2. **契约**：OpenAPI 响应 schema 快照 diff + 前端 action 清单 diff。
3. **单元与属性**：投料表公式、积分流水守恒、zip 路径/符号链接、SSRF 守卫、部署锁状态机。
4. **E2E**：CDP/Playwright 覆盖 14 页 × 桌面/窄屏 × 关键交互；每次发版前跑。
5. **混沌演练**：断网、后端重启、下载中断、更新失败回滚、并发部署、双写不一致。

---

## 7. 分阶段落地计划

> 每阶段遵循同一模板：**目标 → 改动范围 → 验收 → 回滚 → 门禁**。所有阶段均在本地/测试环境验证后才进入生产；涉及 `VERSION`、endpoint.json、线上服务器的操作须单独确认。

### P0 · 无损清理与基线固化（风险最低，可立即执行）

- **目标**：兑现 −95.9% 产物削减 + gzip/缓存 + 可重复基线。
- **范围**：`backend/webapps/retrosyn/assets` 按引用图清理（保留最近 1 份备份）；`model-backend/app/main.py` 加 `GZipMiddleware`，静态资源内容哈希 + `immutable`，HTML 保持 `no-store`；新增 `.bench/` 三脚本。
- **验收**：可达性分析显示 0 个缺失引用；gzip 生效且压缩率 ≥70%；14 页 E2E 通过；产物 611.9 MB → ≈25 MB。
- **回滚**：清理前将 `assets/` 打包备份至 `.tmp/assets-backup-<date>.tar.gz`（不入 git）；静态配置改动 revert 一个提交。

### P1 · 缺陷清零与安全加固

- **目标**：关闭 6.2 中全部 P0/P1。
- **范围**：`_apply_zip` 符号链接与体积上限；统一 SSRF 守卫；会话/Origin 加固；前端全页 `AbortController` + `state.page` 守卫；积分流水属性测试；部署状态机单测。
- **验收**：安全用例 100% 通过；并发积分/部署演练通过；CI 门禁全绿。
- **回滚**：按阶段独立提交，单项可 revert；配置类改动留旧路径开关。

### P2 · 后端聚合读 + 增量协议

- **目标**：轮询请求 −80%+，首屏请求 6+ → 2。
- **范围**：新增 `/admin/api/view/:page`、`/admin/api/events`（SSE）、`/admin/api/command/<name>`；内部复用现有查询函数；旧路由保留为兼容层。
- **验收**：`api_bench.py` 显示 P95 不劣化；`/view/users` 与旧 `/users` 数据逐字段一致；CDP 统计 5 分钟请求数下降 ≥80%。
- **回滚**：前端保留旧轮询路径，按特性开关一键切回。

### P3 · 前端构建管线与组件化

- **目标**：76 个手写 ESM → Vite + TypeScript 组件；手写源码 −55%+。
- **范围**：设计系统（统计卡禁止交互 slot、策略行、表格、弹窗、开关、空态）；按页迁移；`scripts/build-admin.mjs` 产出带内容哈希的静态包，启动时仍由 FastAPI 托管。
- **验收**：14 页 × 全按钮矩阵与 P0 截图快照逐项一致；产物 gzip 后 ≤300 KB；`node --check`/TS 类型检查零错误。
- **回滚**：保留 `app/admin_ui_legacy/` 一份，启动配置可切换目录。

### P4 · 状态与渲染引擎重构

- **目标**：接 P2 增量流，实现脏区更新与虚拟列表；彻底消除全表重绘。
- **范围**：单一状态容器 + 归一化实体表 + 选择器；keyed diff 渲染器；>500 行表格虚拟化；`AbortController` 统一生命周期。
- **验收**：日志 5000 行滚动 60 FPS；静默刷新 ScriptDuration 下降 ≥70%；无内存泄漏（10 分钟运行堆稳定）。
- **回滚**：渲染器特性开关回退 P3 渲染路径。

### P5 · 数据层与推理链路性能

- **目标**：DB 与调度性能；补齐推理侧可观测性。
- **范围**：SQLite WAL + 连接复用；MySQL 慢查询治理；模型冷启预热与队列优先级；Provider lease 过期回队与多节点均衡压测。
- **验收**：`api_bench.py` P95 −50%；双节点压测无单节点饿死；失败/回滚演练通过。
- **回滚**：DB 参数与环境开关可回退；迁移脚本向前兼容。

### P6 · 全栈验收、灰度与发版

- **目标**：生产落地。
- **范围**：影子流量对比 → 1 页灰度 → 全量；`VERSION` 升版、endpoint.json、便携包 zip、GitHub release、webhook 部署、邮件通知；文档同步。
- **验收**：线上 24 h 无 P0/P1 告警；更新/回退演练成功；功能清单 100%。
- **回滚**：`retrosyn-rollback.sh` 回退上一版本；前端切 `legacy` 开关。

### 阶段门禁总览

```
P0 ──▶ P1 ──▶ P2 ──▶ P3 ──▶ P4 ──▶ P5 ──▶ P6
 │      │      │      │      │      │      └─ 线上灰度 + 24h 观察
 │      │      │      │      │      └──────── DB / 调度压测
 │      │      │      │      └─────────────── 脏区渲染 + 虚拟列表
 │      │      │      └────────────────────── Vite/TS 组件化
 │      │      └───────────────────────────── 聚合读 + SSE
 │      └──────────────────────────────────── BUG 清零 + 安全加固
 └─────────────────────────────────────────── 产物 −95.9% + 基线固化
```

---

## 8. 关键实现示例

### 8.1 聚合读 + 增量游标（FastAPI，P2）

```python
# app/api/routes/admin_views.py（目标态新增，旧路由保持不变）
from typing import Any, Dict
from fastapi import APIRouter, Depends
from app.api.deps import admin_guard
from app.services import view_bus

router = APIRouter(prefix="/admin/api", dependencies=[Depends(admin_guard)])

@router.get("/view/{page}")
def read_view(page: str, cursor: int = 0) -> Dict[str, Any]:
    """一次返回页面所需全部数据；cursor 未变化时返回 204 空体。"""
    return view_bus.view(page, cursor=cursor)  # {"cursor", "changed", "data"}
```

```python
# app/services/view_bus.py：写命令统一推进游标，读视图复用既有查询函数
CURSOR_KEY = "view:cursor"

def bump(page: str) -> int:
    from app.services import store
    n = int(store.kv_get(CURSOR_KEY) or 0) + 1
    store.kv_set(CURSOR_KEY, n)
    return n

def view(page: str, cursor: int = 0) -> dict:
    from app.services import store
    cur = int(store.kv_get(CURSOR_KEY) or 0)
    if cursor >= cur:
        return {"cursor": cur, "changed": [], "data": None}
    # 直接复用现有 list_users / overview / ...，避免第二套查询逻辑
    return {"cursor": cur, "changed": ["*"], "data": _load(page)}
```

### 8.2 设计系统约束：统计卡禁止交互（P3）

```ts
// admin-ui/components/StatStrip.tsx —— 组件 API 层杜绝「信息展示里放开关」
export interface StatItem { label: string; value: string; foot?: string }
export function StatStrip({ items }: { items: StatItem[] }) {
  return <div className="stats-strip">{items.map(i => (
    <div className="stat" key={i.label}>
      <div className="stat-label">{i.label}</div>
      <div className="stat-big">{i.value}</div>
      {i.foot && <div className="stat-foot">{i.foot}</div>}
    </div>
  ))}</div>;
} // 无 children / 无 action slot：从类型层面禁止按钮与开关进入统计卡
```

### 8.3 CI 门禁规则（P0 即可启用）

```bash
# scripts/check-admin-ui.sh
set -e
# 1) 语法
find app/admin_ui -name '*.js' -exec node --check {} +
# 2) 统计卡不得含交互控件
if grep -rnE 'class="stat"[^>]*>.*(<button|class="switch")' app/admin_ui/pages/; then
  echo "FAIL: 统计展示卡内不应放置按钮或开关"; exit 1
fi
# 3) 界面不得出现内网地址
if grep -rnE '103\.236\.82\.211|127\.0\.0\.1:8001' app/admin_ui/; then
  echo "FAIL: 界面出现服务器/内网地址"; exit 1
fi
```

### 8.4 产物清理 dry-run（P0，务必先 dry-run）

```python
# .bench/reachability.py（示意）：只删引用图不可达文件
# 1. 从 webapps/retrosyn/index.html 提取 assets/ 引用
# 2. BFS 扫描每个可达 JS/CSS 中的 assets/<hash>.js 动态导入
# 3. 输出 assets/stale.txt；人工核对后按清单删除，保留最近一份备份
```

---

## 9. 风险、决策门禁与下一步

| 决策点 | 选项 | 建议 | 需用户确认 |
| --- | --- | --- | --- |
| 目标态前端栈 | Vite + TS 组件化 / 保持原生 ESM 继续精简 | Vite + TS（可兑现 −60% 手写代码与缓存/压缩） | 是 |
| 代码 −90% 口径 | 产物字节 −95.9% / 手写源码 −55~70% / 强行源码 −90% | 前两者（零功能损失） | 是 |
| 聚合协议 | 新增 `/view/:page` + SSE，旧接口兼容层保留 2 版本 | 是 | 是 |
| 实施起点 | 先 P0+P1（低风险立即收益） | 是 | 是 |
| 发版 | 本轮不改 `VERSION`；P0/P1 完工后单独确认 `0.3.17` | 是 | 是 |

**建议立即启动顺序**：P0（产物清理 + gzip/缓存 + 基线脚本）→ P1（缺陷清零）。这两步零功能风险，已实测可立即兑现 **−95.9% 部署产物**与 **−71%~−80% 静态传输**，并关闭全部 P0/P1 风险；P2~P5 待确认架构决策后再排期推进。

---

## 10. 实现思路 / 注意事项 / 潜在坑点

- **实现思路**：先量化基线，再按「无损收益 → 安全清零 → 协议收敛 → 组件化 → 渲染/数据优化 → 灰度」逐级推进；每一级都保留可一键切回的旧路径，避免一次性大爆炸重写。
- **注意事项**：① `backend/webapps/retrosyn/assets` 清理必须先做引用图可达性分析与备份，不可按时间或文件名批量删；② FastAPI 开启 gzip 后 `Cache-Control: no-store` 只能保留在 HTML 与登录相关接口，静态资产改为内容哈希 + `immutable`；③ 聚合接口必须复用既有查询函数，禁止复制第二套 SQL/业务逻辑；④ 涉及生产 `VERSION`、endpoint.json、服务器 webhook 的发版仍需单独确认。
- **潜在坑点**：① Vite 构建产物若仍写回被同步脚本全量覆盖的 `webapps/retrosyn`，清理成果会被下一次构建再次污染，需同步改造 CoreFlow 发布脚本为「先清目录再发布」；② SSE 在 Windows 便携版与 WebView2 下的断线重连需带游标续传，否则会重复推送；③ SQLite WAL 与已有备份脚本的在线拷贝需先 `wal_checkpoint`，否则备份可能缺最新事务；④ 「统计卡禁止交互」如果只靠 CSS 约束会复发，必须从组件 API 与 CI 规则两处同时锁死。
