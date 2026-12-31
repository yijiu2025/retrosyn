# 17 · 模型侧（retrosyn-infer）框架设计

> 实现状态：已落地（2026-12-24）。`model-backend/` 即 `retrosyn-infer`：只负责逆合成模型（单步预测 / 多步搜索 / 正向可行性 / 化学工具 / OCR），不认识业务数据、不存 LLM Key。
>
> **定位：本地自用 API 为主，共享算力（Provider）为辅。** 用户部署并启动后打开 `/admin` 管理后台；前端（或 CoreFlow）只要配置好 `baseUrl + apiKey + model` 即可像大模型 API 一样调用。

---

## 1. 总体架构

```
                        ┌──────────────────────────────────────────────┐
                        │            retrosyn-infer 网关 (:8001)        │
  前端 / CoreFlow ─────▶│  FastAPI：鉴权 / 路由 / 作业队列 / 用量统计     │
  (Bearer Key)          │  · /v1/health  /v1/models  /v1/models/load    │
                        │  · /v1/predict /v1/search  /v1/jobs/...       │
                        │  · /v1/chem/*  /v1/me                         │
                        │  · /admin + /admin/api/*（本机管理后台）       │
                        │  · ProviderAgent（出站连接后台，共享算力）      │
                        └───────┬──────────────┬──────────────┬────────┘
                                │ 内部 HTTP     │              │ 出站 HTTPS
                                ▼               ▼              ▼
                    ┌────────────────┐  ┌────────────────┐  ┌─────────────────────┐
                    │ model_worker   │  │ model_worker   │  │ 后台 CoreFlow        │
                    │ uspto50k :8111 │  │ pistachio :8112│  │ /provider/register   │
                    │ 单模型常驻      │  │ ...            │  │ /provider/heartbeat  │
                    │ + 规则子进程    │  │                │  │ /provider/claim      │
                    └────────────────┘  └────────────────┘  │ /provider/jobs/:id/* │
                                                            └─────────────────────┘
```

### 1.1 为什么按「模型 = 独立子进程」组织

- RetroChimera 加载时会 spawn 规则子进程，**Windows 下 spawn 必须在单线程阶段完成**（多线程进程里会死锁）。所以每个模型由网关按需 `Popen` 一个全新的 `model_worker` 进程：进程先单线程加载模型 → 再启动 HTTP（uvicorn 线程）。
- 一个模型一个进程 ⇒ **换模型不用重启网关**，也不会因为某个模型加载失败/崩溃把整个服务拖垮。
- **常驻不重复加载**：加载过的模型保持常驻（默认常驻数可配），后续请求只带 `model` 参数直接路由到对应 worker，不重复加载。
- 内存可控：32GB 机器实测 `uspto50k` 约 2.1GB（树 RSS，1 个规则进程）、`pistachio` 约 9.9GB；默认只预加载 `uspto50k`，其它按配置预加载 / 按需加载 / 在后台手动加载。

### 1.2 进程与端口

| 进程 | 端口 | 说明 |
| --- | --- | --- |
| 网关 `app.main` | `RETROSIN_PORT`（默认 8001） | 唯一对外入口；秒起（不 import torch） |
| `model_worker --model uspto50k` | `8111`（`RETROSIN_WORKER_PORT_BASE+1`） | 只监听 127.0.0.1 |
| `model_worker --model pistachio` | `8112` | 同上 |
| `model_worker --model uspto_full` | `8113` | 同上 |
| 正向模型 | 挂在同一 worker 内（热加载） | `forward_pistachio`，可行性过滤用 |

---

## 2. 模型生命周期与切换

状态机：`unloaded → loading → ready / failed → (unload) → unloaded`

| 操作 | 入口 | 说明 |
| --- | --- | --- |
| 启动时预加载 | `RETROSIN_PRELOAD_MODELS=uspto50k`（或 `pistachio,uspto50k` / `all` / `none`） | 也存数据库，后台「模型管理」可改，重启生效；`all` 会加载所有已安装逆向模型 |
| 手动加载 | `POST /v1/models/load {"model":"pistachio"}` 或后台「加载」 | 同步等待就绪（uspto50k≈25s，pistachio≈132s），返回状态；缺权重返回 503 + 人话 |
| 按需加载（懒加载） | 请求里带 `model` 且该模型未加载，`lazy_load=true` 时自动起 | 请求进入排队，`progress.phase = 等待加载模型`，加载完成后继续执行 |
| 卸载 | `POST /v1/models/unload {"model":...}` 或后台「卸载」 | 优雅关闭规则子进程并回收进程；超时 `taskkill /T /F` 兜底 |
| 请求选模型 | 所有推理请求带 `model` 参数；不传用 `default_model` | 前端/后端只需像大模型 API 一样传模型名 |
| 常驻上限 | `max_resident`（默认 2） | 超过时自动卸载「最久未用且空闲」的非默认模型；都在忙则报 `MAX_RESIDENT` |
| 空闲卸载 | `idle_unload_s`（默认 0=不自动卸载） | 避免「每次都要重新加载模型」 |
| 内存守卫 | `memory_guard`（默认开） | 启动前检查可用内存 < 预估需求 50% 时拒绝并给出原因，防止把系统拖死 |

**正向模型（forward_pistachio）**：作为逆向模型的附件，在 worker 内热加载（`POST /admin/api/models/{key}/forward/load`）；多步搜索 `use_forward_filter=true` 时自动确保已加载。

**worker 崩溃检测**：监控线程每秒检查子进程退出码与 state 文件；ready 后每 5 秒健康检查，连续失败标记 `failed`（含原因），下次请求/加载自动重建；失败原因在 `/v1/models` 和后台可见。

---

## 3. 对外 API（RSIP v1，`/v1`）

鉴权：`Authorization: Bearer <key>`。
- `RETROSIN_INFER_TOKEN` 非空时：服务令牌或后台「账号池」里创建的 API Key 均可，缺/错返回 401。
- 为空（本地默认）：不校验，匿名记为 `local`（仍可创建用户 Key 做用量归属/配额）。
- `/v1/health` 始终公开。
- 错误统一 `{ "error": "人话消息", "detail": "同上", "code": "MODEL_NOT_READY", "message": "同上" }`（兼容旧 `detail` 与 Node 端读取 `error`）。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/v1/health` | 服务/协议版本、默认模型、各模型就绪/加载中数量、队列、共享状态 |
| GET | `/v1/models` | 模型目录 + 实时状态/进度/已加载/大小/预估内存/当前默认 + `runtime`（兼容旧字段）+ `data[]`（OpenAI 风格 `{id, object:"model"}`） |
| POST | `/v1/models/load` | `{model, forward?}` 同步加载/切换，缺权重 503 |
| POST | `/v1/models/unload` | `{model}` 卸载 |
| POST | `/v1/predict` | **同步便捷接口**（像大模型 API 一样一问一答）：`{model?, smiles, num_results?}` → `{ok, model, reactions:[{reaction, reactants, product, probability}], job_id, elapsed_ms}` |
| POST | `/v1/search` | **同步便捷接口**：`{model?, smiles, algorithm?, max_routes?, max_calls?, time_limit?, ...}` → `{ok, model, ...search结果}` |
| POST | `/v1/jobs` | 异步作业：`{kind:"predict"|"search", params:{smiles, model?, ...}, model?, client_request_id?}` → `{job_id, status:"queued", model}` |
| GET | `/v1/jobs/{id}` | 状态/进度/结果/错误（`status: queued|running|done|failed|cancelled`） |
| POST | `/v1/jobs/{id}/cancel` | 取消（排队中立即取消；执行中返回后丢弃结果） |
| GET | `/v1/me` | 当前 Key 归属、今日用量、每日配额 |
| POST | `/v1/chem/parse|depict|descriptors|ocr` | 化学工具（RDKit / OCR），与模型无关 |

**作业队列**：每个模型一个 FIFO 队列 + 单消费者线程（单 GPU 串行）；同一队列里 `predict` 优先于 `search`；`client_request_id` 幂等去重；作业内存保留 `RETROSIN_JOB_TTL_S`（默认 1h）；网关重启后旧 job 404（CoreFlow 标 stale）。

**前端接入方式**：在「我的 · 推理服务」或后端 `RETROSIN_INFER_URL=http://<模型机>:8001`、`RETROSIN_INFER_TOKEN=<Key>`；请求带 `model`（`uspto50k` / `pistachio` / `uspto_full`）即可，其余与普通大模型 API 一致。

---

## 4. 共享算力（上报后台，Provider 模式）

定位：**本地优先**。仅当开启共享且在线的空闲窗口才向后台上报与接单；本地请求随时抢占，社区任务可释放回队。

### 4.1 出站协议（模型侧 → 后台 CoreFlow）

基地址：`serverUrl + /api/retrosyn/v1`，头 `Authorization: Bearer <provider token>`。

| 方法 | 路径 | 载荷 |
| --- | --- | --- |
| POST | `/provider/register` | `{node_name, protocol_version:1, models:[...]}` |
| POST | `/provider/heartbeat`（默认 10s） | `{node_name, status, accepting_jobs, idle_only, models:[{key,state}], load:{running,queued}, current_job, stats:{claimed,done,failed,released}}` |
| POST | `/provider/claim`（长轮询，挂起 ≤20s） | `{models:[...], max_wait_s:20}` → `{job:{job_id, kind, params, lease_id, lease_expires_at}}` 或 `null` |
| POST | `/provider/jobs/{job_id}/progress` | `{lease_id, progress:{phase,percent,elapsed_s}}`（同时续约） |
| POST | `/provider/jobs/{job_id}/result` | `{lease_id, result}` |
| POST | `/provider/jobs/{job_id}/fail` | `{lease_id, error}` |
| POST | `/provider/jobs/{job_id}/release` | `{lease_id, reason}` |

后台尚未实现这些端点时：`404` → 状态 `unsupported`（提示「后台暂未开放算力节点接口」），`401/403` → `unauthorized`（Token 无效），连接失败 → `offline`，均按退避（5→10→20→40→60s）自动重试，**不崩溃、不影响本地 API**；后台「算力共享」页实时显示状态、消息与最近心跳/接单记录。后台补上端点后只需在后台填 Token、点「保存并重连」即可生效。

### 4.2 调度规则

- `shared=true` 才接单；`idle_only=true` 时：本地有排队/运行作业、模型正在加载/加载中，则 `accepting_jobs=false` 暂不 claim；社区任务执行中本地来了作业 → 发送 `release` 回队并中止本地执行（本地优先）。
- 只接「共享模型列表」内的任务（默认 = 已就绪模型），模型未加载时先走懒加载（受 `lazy_load` 约束）。
- 社区任务走同一个 JobManager，`source="community"`，计入用量分析（与本地请求分开统计）。
- 租约失败（409/410）→ 丢弃本地结果并记录日志；后台重派时用 `client_request_id=provider job_id` 幂等。

### 4.3 配置项（后台可改，存 SQLite）

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `provider_enabled` | false | 是否上报共享算力 |
| `provider_server` | 空 | 后台地址（如 `http://1.2.3.4:3000`） |
| `provider_token` | 空 | 后台下发的 provider token（界面掩码显示） |
| `provider_idle_only` | true | 仅空闲时接单 |
| `provider_models` | `[]`=全部已就绪 | 允许共享的模型 |
| `provider_max_concurrency` | 1 | 同时执行的社区任务上限 |
| `node_name` | 主机名 | 节点展示名 |

---

## 5. 本地管理后台 `/admin`

`http://127.0.0.1:8001/admin`。首次访问设置管理密码（PBKDF2 哈希存 SQLite），会话令牌 7 天有效。风格参考 WorkBuddy2API：左侧分组导航 + 顶部状态条 + 卡片式数据面板 + 表格/用量条/进度条。

| 页面 | 内容 |
| --- | --- |
| **概览** | 四张状态卡：服务与模型池（已加载/加载中/失败/未安装数量与圆点）、今日请求（总量+成功率+7 日迷你柱图）、平均耗时（+P95）、算力共享（在线/离线/未启用/未支持+今日接单）。模型池列表（进度条/加载/卸载/设默认）；最近请求；**接入信息**（Base URL、Key 掩码、模型名、curl 示例，一键复制） |
| **用量分析** | 周期切换 今日 / 7 天 / 30 天；核心指标（请求数、成功率、平均耗时、P95、平均排队）；每日请求柱状图；按模型分布条 + 表格（请求/成功/失败/成功率和耗时/占比）；按类型与来源；24 小时分布；**按 API Key / 用户用量条**（对应参考图「账号池用量」） |
| **模型管理** | 每个模型卡：名称/说明/目录/大小/预估内存/状态/进度/默认标记/正向模型状态；按钮 加载 / 卸载 / 设为默认 / 重置失败；全局配置：预加载列表、懒加载开关、最大常驻数、空闲卸载分钟、内存守卫 |
| **算力共享** | 连接状态卡（状态徽标、服务器、节点名、最近心跳、今日接单/成功/失败）+ 表单（启用开关、服务器地址、Token、仅空闲、共享模型、最大并发、节点名）+ 按钮 保存并重连 / 立即重连 / 暂停接单；最近社区任务表 |
| **任务中心** | 过滤（全部/运行中/排队/已完成/失败 + 本地/社区）；表格：job_id、类型、模型、来源、状态、进度、耗时、时间、操作（详情 JSON / 取消）；自动刷新 |
| **账号池（API 密钥）** | 统计卡（可用/停用、今日请求、成功率）；服务令牌状态（来自环境变量，不可改）；用户 Key 表：名称、前缀掩码、角色、状态、每日配额、今日用量、累计、最近使用、操作（轮换/停用/启用/删除）；新建 → **密钥仅展示一次**可复制 |
| **日志** | 最近系统事件/模型生命周期/Provider 重连/作业失败原因，级别标签、时间倒序、自动刷新 |
| **模型调试** | 选模型与模式（predict / search / feasibility / forward）同步测试（首次可触发同步加载，不受懒加载开关影响），展示耗时拆分、各模式结果（候选反应/路线/产物命中/可行性评分）；服务与队列统计、模型池与 Worker 健康、运行环境与关键配置、最近错误、调试历史（可查看与回填） |
| **设置 · 接入** | 环境与运行参数只读展示（端口、模型目录、规则进程数、数据目录、版本）；接入指南（curl / fetch / Python 示例）；数据目录说明 |

---

## 6. 用量分析数据模型（SQLite：`data/infer.sqlite3`）

| 表 | 字段 |
| --- | --- |
| `usage_events` | id, ts, day(本地 YYYY-MM-DD), hour, user_id, user_name, model, kind(predict/search), source(api/sync/community/admin), status(done/failed/cancelled), duration_ms, queue_ms, error, job_id |
| `users` | id, name, role(user/admin), key_hash, key_prefix, key_hint, quota_daily(0=不限), disabled, created_at, last_used_at, rotate_count |
| `kv` | key, value（模型/共享/预加载等运行时配置覆盖） |
| `events` | id, ts, level, source, message（日志页；保留最近 2000 条） |

所有请求（`/v1/predict`、`/v1/search`、`/v1/jobs`、社区任务）执行结束都写一条 `usage_events`，是概览、用量分析、账号池「今日用量」的唯一数据源。

---

## 7. 异常处理清单

| 场景 | 表现 |
| --- | --- |
| 模型权重未下载 | 加载返回 503「模型目录不存在或不完整」；`/v1/models` 标 `unavailable/installed=false`；服务本身正常 |
| worker 启动失败/加载异常 | state 文件记录错误 → 网关 `failed` + 原因；可重试加载；已排队作业立即 failed 并带原因 |
| worker 中途崩溃 | 监控线程发现退出码 → `failed`；下次请求/加载自动重建 worker |
| 模型未加载且关闭懒加载 | 作业 failed：`MODEL_NOT_READY`「模型未就绪（…）—— 先调用 POST /v1/models/load 或在管理后台加载」 |
| 内存不足 | `INSUFFICIENT_MEMORY` 给出预估需求与当前可用；不启动 worker |
| 常驻已满且都忙 | `MAX_RESIDENT` 提示先卸载；不影响已运行作业 |
| 后端不可达/401/404/5xx | Provider 状态切换 + 退避重连 + 日志；**本地 API 完全不受影响** |
| 任务超时 | 同步接口 504；作业 failed `TIMEOUT`，可取消/重提 |
| 推理异常 | 作业 failed 写 `error` 与用量记录（error 截断 500 字） |
| 网关重启 | 旧作业 404（CoreFlow 标 stale）；模型重新按预加载配置拉起 |

---

## 8. 配置项总表（全部 Web 设置，零 `.env`）

所有用户可见设置均在管理后台「设置」页修改，存入 `data/infer.sqlite3` 的 `kv` 表（`rs:<短名>`），不读取 `.env` 或用户环境变量。管理密码通过首次访问 `/admin` 设置（PBKDF2 哈希），云端通信密钥通过主动登录通用 oauth21 登录页获取，不存在静态服务令牌。

| Web 设置项 | 默认 | 说明 |
| --- | --- | --- |
| 监听地址 / 服务端口 | 127.0.0.1 / 8001 | 网关与管理后台监听 |
| 模型权重目录 | `models/` | 相对单文件夹或本机绝对路径，支持中文路径 |
| Worker 端口起点 | 8110 | worker 内部端口起始（+1..+4） |
| 规则子进程数 / 正向规范化子进程 | 1 / 2 | 按机器内存调整 |
| 公开 OpenAPI 文档 / 公开详细健康信息 | false / false | 动态开关，无需重启 |
| 单 Key 每分钟上限 / 并发上限 | 600 / 4 | 防刷限速与并发控制 |
| 匿名节点存在上报 / 异常与 Bug 自动上报 | true / true | 无需登录即可脱敏上报；每台设备永久设备码贯穿全链路，Web 可查看并复制，服务端按设备码+错误指纹去重并每日清理 |
| 保留 CLI 图文件 / 临时结果保留秒数 | false / 86400 | 默认零落盘 |
| 用量明细保留天数 / 最大行数 / 内存作业保留秒数 | 30 / 100000 / 3600 | 滚动清理 |
| 正向过滤批大小 | 4 | 可行性过滤每批候选反应数 |

即时生效的模型加载 / 共享算力 / API Key 设置分别在「模型配置」「算力共享」「Key 管理中心」页面完成；`data/` 固定为单文件夹内相对路径，不提供配置入口。OCR 由前端浏览器本地完成，模型服务不接收图片上传。

---

## 9. 目录结构

```
model-backend/
├─ app/
│  ├─ main.py                # 网关 FastAPI（组装路由、生命周期、中间件）
│  ├─ config.py              # Web 设置（SQLite kv）+ 内置默认值
│  ├─ errors.py              # AppError / 统一错误响应
│  ├─ api/
│  │  ├─ deps.py             # Bearer API Key / 管理后台密码会话鉴权
│  │  └─ routes/{health,models,chem,jobs,admin,unified}.py  # 唯一对外接口 POST /
│  ├─ admin_ui/              # 本机管理后台（含 Web「设置」页）
│  ├─ services/
│  │  ├─ catalog.py          # 模型目录/安装检测/端口分配
│  │  ├─ runtime_config.py   # 内置默认 + SQLite 覆盖（即时生效）
│  │  ├─ store.py            # SQLite：usage/users/kv/events
│  │  ├─ event_log.py        # 内存日志总线 + logging Handler
│  │  ├─ rules_limit.py      # 规则子进程数补丁（早于 retrochimera import）
│  │  ├─ model_manager.py    # worker 进程池/状态机/加载/卸载/内存守卫
│  │  ├─ worker_client.py    # 网关 ↔ worker HTTP
│  │  ├─ job_manager.py      # 作业队列/调度/执行/取消/统计
│  │  ├─ provider_agent.py   # 共享算力出站代理
│  │  ├─ runtime_info.py     # CPU/内存/GPU(nvidia-smi) 信息
│  │  ├─ model_runtime.py    # 上游模型加载/推理/搜索（worker 内使用）
│  │  └─ chem_toolkit.py
│  ├─ workers/model_worker.py  # 单模型常驻进程
│  └─ api/routes/...         # 上述路由
├─ start.bat / start.sh      # 单文件夹便携启动（零 .env）
├─ data/                     # gitignored（infer.sqlite3 / logs / state）
├─ core/                     # RetroChimera 源码
└─ models/                   # 权重目录（默认；Web「设置 · 模型权重目录」可改）
```

---

## 10. 落地实测与已知限制（2026-12-24，RTX 4070 12GB / 34GB RAM / 16 核）

| 项目 | 实测 |
| --- | --- |
| 网关冷启动 | 约 6s 内 `/v1/health` 返回 200（网关不 import torch） |
| `uspto50k` 加载 | 22.6~26.8s，树 RSS ≈ 2.08GB，显存 ≈ 0.9~1.4GB |
| `pistachio` 加载 | 124.9s，树 RSS ≈ 9.88GB |
| `forward_pistachio` 加载 | 1.6~1.8s，显存 ≈ 0.3~0.5GB（只挂到第一个已就绪逆向模型的 worker） |
| `/v1/predict`（uspto50k） | 0.46~7.7s（首次含预热），2 条候选反应 |
| `/v1/search` 不带过滤 | 0.6~0.9s（max_routes=2 / max_calls=20 / time_limit=25 / max_depth=2） |
| `/v1/search` 带可行性过滤 | 19~28s，2 条路线，acceptance_rate ≈ 0.55 |

**已知限制：12GB 显存下的可行性过滤 OOM（已通过分块修复）**

- 现象：`use_forward_filter=true` 时 syntheseus 原版 `ForwardReactionFilterModel._get_acceptance`
  把当次**全部**候选反应（一次搜索可到 55 条）一次性交给正向模型；正向模型内部
  `augmentation_size=10 × beam_size=20`，等于同时解码 550+ 条序列，单次调用分配 20GB+
  显存 ⇒ `CUDA out of memory`，且异常后显存被 torch 缓存占住，后续请求全部失败。
- 修复：`app/services/model_runtime.py` 的 `wrap_with_forward_filter` 改为 `_ChunkedForwardFilter`，
  按 `RETROSIN_FORWARD_FILTER_BATCH`（默认 8）分块校验；实测峰值约 4GB，结果一致，20s 内完成。
- 仍然建议：显存 < 8GB 时不要同时常驻多个逆向模型 + 正向模型；可调小
  `RETROSIN_FORWARD_FILTER_BATCH`（如 4）或先卸载其它模型。
- 服务端另有两层兜底：worker 推理异常时检测 OOM → `gc.collect()` + `torch.cuda.empty_cache()`
  并返回中文可操作提示；`unload_forward` 也会清 CUDA 缓存。

**其它已知事项**

- Node 后台（3000 端口）目前没有 `/api/retrosyn/v1/provider/*` 端点，ProviderAgent 会进入
  `unsupported` 并退避重连（5→10→20→40→60s），不影响本地 API；后台补齐这些端点后会自动上线。
- 模型进程只在 127.0.0.1 监听（端口 8111/8112/8113/8114），外部只能访问网关 8001；
  每个 worker 带 `X-Worker-Token` 校验。

---

## 11. 统一推理 API、SSE 与上游功能盘点（2026-12-24 落地）

### 11.1 WebSocket 结论与主链路选型

- WebSocket 本身开销中等（每连接几十~几百 KB，需心跳/重连/反向代理 upgrade，uvicorn 需 `websockets` 或 `wsproto`），
  本机瓶颈是**单 GPU 串行推理**，与连接协议无关。
- 单步预测 0.5~8s 适合同步 HTTP；多步搜索数十秒~分钟级用「轮询 或 SSE」足够。
- 因此**不做 WebSocket**：新增 `GET /v1/jobs/{id}/events`（SSE，单向进度流，支持 `Last-Event-ID` 断点续传），
  前端无需改协议栈，用 `fetch + ReadableStream` 或 `EventSource` 即可接入。
  ⚠️ 实现细节：不能在 SSE 生成器里 `await request.is_disconnected()`（Starlette 会挂起等待下一条 ASGI 消息，
  首帧后卡死）；客户端断开由 uvicorn 取消生成器（`CancelledError`）收尾。

### 11.2 统一入口 `POST /v1/infer`

| 能力 | 实现 |
| --- | --- |
| 统一入口 | `POST /v1/infer`，body `{model?, mode?: "predict"\|"search"\|"feasibility", ...}`；省略 `mode` 时按参数自动判定（含 `steps`/`reactants` → feasibility；含搜索参数 → search；否则 predict） |
| 统一信封 | `{ok, mode, model, job_id, elapsed_ms, result}`；`/v1/predict`、`/v1/search` 保留为兼容别名，拆回旧返回形状，零破坏 |
| 参数集中校验 | 新增 `app/schemas/infer.py` 的 `MODE_SCHEMAS`：各 mode 的允许字段、默认值、边界、枚举全部一处维护；worker `/search` 的 `allowed` 由 `allowed_fields("search")` 派生，不再两处漂移 |
| SSE 进度 | `GET /v1/jobs/{id}/events`，事件 `snapshot/progress/log/done/failed/cancelled`，`Last-Event-ID` 续传，作业日志新增阶段记录 |
| feasibility | `mode="feasibility"`（等价于 `/v1/jobs` 的 `kind="feasibility"`）：正向模型对 steps 的「前体→产物」复算，返回 `{overall_score, step_count, passed_steps, steps[], issues[], top_k}`；补齐 09 号文档规划但未落地的正向评分能力 |
| 模型路由 | feasibility 作业默认路由到当前已挂载正向模型的 worker（`ModelManager.forward_owner()`）；`ensure_forward_ready(wait=True)` 会轮询等到正向模型 ready，避免刚开过滤即失败 |

### 11.3 上游（retrochimera / syntheseus）功能使用盘点

**结论：不是全部都用上了。** 当前模型服务只覆盖「推理服务化」所需的核心子集；
训练/数据处理类与部分化学工具仍在 `core/` 里未被调用。

| 上游能力 | 位置 | 当前状态 |
| --- | --- | --- |
| `RetroChimeraModel` 集成单步预测（smiles_transformer + template_localization、models.json 权重融合、CUDA streams 并行子模型） | `core/retrochimera/inference/retrochimera.py` | ✅ 已用（`/v1/predict`、`/v1/infer mode=predict`） |
| `ForwardChimeraDeNovoModel` 正向预测 | `core/retrochimera/inference/smiles_transformer_forward.py` | ✅ 已用（可行性过滤 + **本次新增 `mode=feasibility` 独立评分**） |
| `RuleApplicationServer` 规则应用子进程 + `chem/rules.py`、`chem/rewrite.py`、`chem/fixing.py` | `core/retrochimera/chem/` | ✅ 逆向模型内部已用（规则子进程数由 `RETROSIN_RULE_WORKERS` 控制） |
| R-SMILES 根对齐（`utils/root_aligned.py`）、`get_products` 过滤 | `core/retrochimera/` | ✅ 模型内部已用 |
| `syntheseus` Retro*/BFS 搜索、`iter_routes_time_order` 路线抽取、`BaseMolInventory` | `syntheseus/search/` | ✅ 已用（`mode=search`） |
| `ForwardReactionFilterModel` + `FilteredBackwardReactionModel` | `syntheseus/reaction_prediction/filters/` | ✅ 已用（继承为 `_ChunkedForwardFilter` 分块，避免 12GB 显存 OOM） |
| `chem/descriptors.py` 指纹 / Tanimoto / 分子嵌入 | `core/retrochimera/chem/descriptors.py` | ❌ 未用（模型侧只用 `app/services/chem_toolkit.py` 的 RDKit 基础描述符） |
| `BasicTemplateClassificationModel` / `TemplateLocalizationModel` / `RetroChimeraEditModel` / `RetroChimeraDeNovoModel` 单独调用 | `core/retrochimera/inference/` | ❌ 未单独暴露（前两者仅作为 `RetroChimeraModel` 子模型内部使用；Edit/DeNovo 未加载权重） |
| `syntheseus` MCTS / PDVN_MCTS | `syntheseus/search/algorithms/mcts/` | ❌ 未用（需要 policy/value 模型，当前权重缺少对应训练产物） |
| `syntheseus.cli.search` 的 `limit_iterations / limit_graph_nodes / prevent_repeat_mol_in_trees / stop_on_first_solution / expand_purchasable_target / num_top_results / reaction_model_use_cache` | `syntheseus/cli/search.py` | ⚠️ 部分（`time_limit`/`limit_reaction_model_calls`/`max_expansion_depth` 已映射；其余未暴露到 API） |
| 训练 / 预处理 / 数据拆分 / 模板抽取 / 集成为 `core/retrochimera/cli/*.py`（10 个脚本）与 `cli/config/*.yaml` | `core/retrochimera/cli/` | ❌ 未用（模型服务是纯推理侧，训练离线进行） |
| `core/retrochimera/{data,encoders,models,layers,opennmt,utils}` | 同上 | ❌ 未直接调用（通过已加载的 checkpoint 间接使用） |

**按需可再暴露**：`chem/descriptors.py` 的指纹/Tanimoto 相似度（可用于物料库检索与路线打分）、
`chem/fixing.py` / `chem/utils.py` 的化学结构修复（可并入 `/v1/chem/*`）。
训练类 CLI 与 MCTS 对模型服务没有收益，保持不接入。

### 11.4 管理后台交互与模型状态竞态修复（2026-12-25）

- **前端点击丢失 / 任务中心打不开**：
  - `paintJobs()` 开头 `if (!root || !data) return;` 但 `#jbRoot` 从未创建 → 任务中心永远空白；
  - `paintModels(data, false)` 静默刷新时无条件重建 `root.innerHTML` 却不重新绑定事件 → 刷新一次后加载/卸载/保存按钮全变死键（算力共享页同理）。
  - 修复为「容器一次挂载 + 事件委托只绑一次 + 卡片/配置分区局部更新（hash 签名去重）+ 操作 busy 状态跨刷新保持 + 切页请求序号丢弃旧响应」；模型 `loading` 时刷新间隔缩短到 2s。
  - 用无头 Chrome 真实鼠标点击回归 7 项：模型管理渲染 → 打开任务中心 → 切回 → 静默刷新后保存配置 → 卸载 uspto50k → 加载 uspto50k → 恢复 ready，全部通过。
- **「加载 uspto_full 时 pistachio 变 failed」根因**：
  - `ModelManager._health_sweep()` 在锁外取 `slot.state == "ready"` 后调用 `worker_health`（含 0.3s + 2.7s 二次确认）；若期间用户/常驻驱逐完成 `unload()`，残留探测结果会在**不复核状态与 pid 的情况下**把刚 `unloaded` 的 slot 覆盖成 `failed`（实测卸载 pistachio 后 0.2s 即出现「模型 pistachio 进程异常，已标记 failed」）。
  - 修复：锁定同一 `pid`，在写 `failed` 前于锁内复核 `slot.state == "ready" and slot.pid == pid`；`_adopt_from_state` 同样复核。真实进程崩溃仍会正确标 `failed`。
- **常驻上限驱逐透明化**：`_evict_if_needed()` 返回被驱逐的 key 列表，`POST /admin/api/models/{key}/load` 响应增加 `evicted` 字段，前端 toast 明确提示「常驻上限已满，已自动卸载 xxx」（默认 `max_resident=2`，且默认模型不会被驱逐）。
- **`ModelManager.load()` 加载中取消竞态**：用户点「卸载」终止正在加载的 worker 时，后台 `load()` 线程可能随后把 `slot` 覆盖成 `failed`（实测 `uspto_full` 卸载后出现 `worker 进程退出（exit=1）`）。修复：记录本轮 `my_pid`，所有写 `slot.state` 的位置都在锁内复核 `slot.state == "loading" and slot.pid == my_pid`，取消则静默退出。
- **已知问题：`uspto_full` 权重加载卡在 30%**：两次复现（00:06、00:11）均在 `smiles_transformer` 初始化后、进入 4.3GB `template_localization/combined.ckpt` 时卡死（CPU/磁盘读为 0，内存稳定 1.49GB，进程的日志与 state 文件不再更新）。`pistachio`（3.7GB ckpt）可正常加载（约 230s）。疑似该 checkpoint 在 Windows/torch 2.2 下的加载问题，需后续单独排查校验；与后台按钮交互无关。
- **网关重启后「worker token 无效」**：`ModelManager._worker_token` 原先每次进程启动随机生成，重启后接管的常驻 worker 仍持有旧令牌导致所有推理报 503 `WORKER_ERROR`。修复为持久化到 `data/state/.worker_token`（首次生成、后续复用），实测网关重启后 uspto50k 仍 ready 且 `/v1/infer` 635ms 正常返回。

### 11.5 硬件预判、可用模型收敛与注册上报（2026-12-25 落地）

- **硬件探测与推荐**（`app/services/hardware.py`）：读取 CPU 型号/核数、实时内存、`nvidia-smi` 显存、模型目录/数据目录磁盘，结合 `catalog.ModelSpec` 的峰值内存/显存/能力档位，给出每个模型的 `can_run_now`、`can_run_idle`、`recommended` 与原因；`GET /v1/hardware`、`GET /admin/api/hardware` 暴露，后台「模型管理」顶部展示设备画像与推荐首选，卡片显示「硬件推荐 / 可调用 / 资源不足」。
- **加载前硬预判**：`ModelManager._guard_resources()` 与 `_ensure_forward()` 调用 `hardware.assert_can_load()`，按「峰值 + 安全余量（内存 0.8GB / 显存 0.5GB）」实时校验，不足直接 503 `INSUFFICIENT_MEMORY` / `NO_GPU` 且带结构化 `detail`，**绝不启动 worker**；`memory_guard=false` 时仅去掉余量，仍按裸峰值硬拦。执行顺序改为「先按常驻上限淘汰、再预判」，避免误拒。
- **纠正 uspto_full 30% 误判**：分步诊断证实 4.56GB checkpoint 单独 `torch.load` 仅 1.8s，真正耗时是 `RuleApplicationServer` 编译 228,127 条规则库（约 191s；pistachio 14.6 万条约 100s+）。主线程阻塞在管道 `recv`，故只看主进程 CPU/磁盘会误判为死机；`_progress_now` 的 model 阶段预估时长需按规则库规模校准。
- **本地可用模型与禁止切换**（`app/services/access.py`）：新增 `local_models` / `allow_model_switch`（默认 `false`）配置；`GET /v1/models/available` 返回 `assigned_model / models / allow_model_switch / device`；推理入口与 `/v1/jobs` 仅允许指派模型（或开启开关后允许 `models` 白名单内模型），`/v1/models/load|unload` 默认 403 `MODEL_SWITCH_DISABLED`，模型变更统一走管理后台。
- **注册模型上报**（`provider_agent.registration_payload()`）：注册/心跳只携带「后台登记 ∩ 已安装 ∩ 硬件可运行」的 `registered_models / shared_models`，附逐模型内存·显存·加载时长·能力估算与 `hardware` 摘要，服务端据此按节点情况配置调度；社区任务若请求未注册模型直接 403 `MODEL_NOT_REGISTERED`。
- 回归：7 项策略单元测试全过（禁止切换、白名单、内存/显存/无 GPU 拦截、注册上报与社区任务校验），HTTP 403 与管理端接口均验证通过。

### 12. 正向模型独立进程与独立预测 API（2026-12-25 落地）

- **上游结论：正向模型本来就是独立的**。`retrochimera/inference/__init__.py` 中的
  `ForwardChimeraDeNovoModel` 继承 `SmilesTransformerForwardModel` +
  syntheseus `ExternalForwardReactionModel`，与 `RetroChimeraModel` 是不同类、
  不同 checkpoint（figshare 66654872，约 835MB）、不同构造入口；上游界面把它当
  「可行性过滤」判别器用，并无必须挂在逆向进程内的约束。此前内嵌在逆向 worker 内
  只是本项目实现选择，现已拆开。
- **拆分方案**：
  - `app/services/forward_runtime.py`：抽出纯推理逻辑 `normalize_reactants` /
    `predict_batches` / `forward_predict` / `score_steps`，以及给逆向搜索用的
    `ForwardHTTPProxy`（实现 `forward_model(bags, num_results=k)` 约定，按
    `RETROSIN_FORWARD_FILTER_BATCH=8` 分块调用独立 worker）。
  - `app/workers/forward_worker.py`：独立常驻进程（端口 8114，token 鉴权，只绑
    `127.0.0.1`），单线程加载权重后再起 HTTP，提供 `/health`、`/status`、
    `/predict`、`/predict/batch`、`/score`、`/unload`、`/shutdown`。
  - `ModelManager` 将 `forward_pistachio` 纳入独立 `_ModelSlot`（`tier="forward"`），
    复用同一套持久化 token、state 文件接管、健康巡检、加载前内存/显存预判、
    懒加载与 LRU/空闲卸载策略；不占用逆向模型常驻名额、不作为可选逆合成模型、
    不参与注册上报；`admin.js` 的「模型管理」改为独立正向模型卡片。
  - `ModelHost` 不再持有正向权重；多步搜索 `use_forward_filter=true` 时通过
    `RETROSIN_FORWARD_PORT` 注入 `ForwardHTTPProxy`，逆向进程内零正向权重。
- **新增统一推理模式 `mode="forward"`（别名 `POST /v1/forward`，作业 `kind="forward"`）**：
  - 入参：`reactants`（`"A.B"` 或字符串数组，必填）、`top_k`（1–50，默认 5）、
    可选 `product`（目标产物 SMILES，用于命中校验）。省略 `mode` 且只带
    `reactants` 时自动判定为 `forward`；`reactants + smiles` 仍判定为 `feasibility`。
  - 返回：`result.products: [{smiles, probability}]`（同时给 `top_products` 别名），
    传 `product` 时附带 `matched` / `score` / `status` / `issues`。
  - `mode="feasibility"` 与 `mode="forward"` 只依赖独立正向模型，不再需要加载
    任何逆向模型，也不受「使用者不可切换模型」约束；社区任务仍仅支持逆合成模型。
- **实测**：独立正向 worker 1.8s 加载完成；`POST /v1/forward` 对「乙酸酐 + 水杨酸」
  预测 top-1 为阿司匹林（0.4543 / 0.4081，随机根增强导致小幅波动）；带 `product`
  校验返回 `status=ok, score=0.4081`；`mode=feasibility` 与 `search` 可行性过滤
  均改走独立 worker。

- **稳定性**：Windows 上 loky 默认 8 个 SMILES 规范化子进程与规则子进程并存时偶发 `TerminatedWorkerError`，独立正向 worker 默认降到 2 个（`RETROSIN_FORWARD_CANON_WORKERS`）；`ModelManager.load()` 增加 `_load_start_lock` 串行化「内存预判 + 启动」，避免两个 worker 同时 import torch 导致内存超配。
- **回归**：`/v1/forward`、`/v1/infer mode=forward`（带/不带 `product`）、`mode=feasibility`（不加载逆向模型即可评分）、`/v1/jobs kind=forward`、`mode=search use_forward_filter=true` 均通过；阿司匹林预测 top-1 命中，feasibility `overall_score=0.398`，搜索过滤 `acceptance_rate=0.5655`、2 条路线；后台概览与模型池已显示独立正向模型卡片。

### 13. 正向模型内存泄漏/估值修正与默认模型一致性（2026-12-25 收尾）

- **现象**：独立正向 worker 在一次 `use_forward_filter=true` 搜索后 RSS 涨到 14GB、显存占用近 10GB，系统可用内存跌到 0.9GB，两个 worker 的 loky SMILES 规范化子进程均被 Windows OOM killer 终止（`TerminatedWorkerError`）。
- **根因**：正向模型每输入 10 次根增强 × 20 beam，batch=8 即 1600 条 Beam 序列；PyTorch CUDA caching allocator 在 WDDM 上把峰值显存常驻为进程私有内存，且原 `catalog.FORWARD_MODEL` 估算仅 1.8GB/1.0GB，资源守卫会误放行。
- **修复**：
  - `forward_runtime.default_batch_size()` 默认 8 → 4（可在 `.env` 调 `RETROSIN_FORWARD_FILTER_BATCH`）；
  - `forward_worker` 三个推理端点 `finally` 调用 `_release_cache()`（`gc.collect()` + `torch.cuda.empty_cache()`）；
  - `catalog.FORWARD_MODEL` 估算修正为 `est_memory_gb=4.0` / `est_vram_gb=3.0`（含安全余量 4.8GB / 3.5GB）；
  - `/v1/health` 的 `default_model` 改用 `access.assigned_model()`，与实际指派给调用方、可调用的模型保持一致（此前显示后台配置的 `pistachio`，而 `/v1/models/available` 指派 `uspto50k`）。
- **回归**：`predict` / `forward` / `feasibility` / `search + use_forward_filter=true` 全通过；搜索过滤 `acceptance_rate=0.5503`、2 条路线；结束后系统可用内存 14.7GB、空闲显存 10.0GB。默认模型设为 `uspto50k`，`uspto50k` 与 `forward_pistachio` 常驻 ready。

### 14. 四模型统一调度、可用模型主动获取与概况页实时硬件推荐（2026-12-25）

- **四模型同时常驻/调用**：`max_resident` 默认 3（仅计逆合成模型，独立正向进程不占名额），因此 3 个逆合成 + 1 个正向共 4 个进程可同时 ready；每个模型拥有独立 FIFO 队列与消费线程，API 层支持并发调用。是否能全部同时加载仍由 `hardware.assert_can_load()` 按实时内存/显存硬守卫判定（本机 RTX 4070 12GB 无法同时装下四个，合计估算约 16.8GB 显存）。
- **统一入口通过参数选择模型**：`POST /v1/infer` 的 `model` 参数可指定四个模型中的任一个；`forward_pistachio` 仅接受 `mode=forward|feasibility`，逆合成模型仅接受 `predict|search`，错配返回 400 `MODEL_KIND_MISMATCH`。
- **主动获取 + 未启动直拒**：`access.local_models()` 收敛为「已登记 ∩ 已安装 ∩ state=ready ∩ worker 健康」，`/v1/models/available` 只返回已启动模型（包含启动耗时与最近调用耗时）；`lazy_load` 默认 false、`allow_model_switch` 默认 true，请求未启动模型直接 403 `MODEL_NOT_READY`，不自动拉起；`/v1/models/load|unload` 始终 403，状态变更仅限管理后台。
- **耗时统计**：统一信封新增 `call_ms` / `queue_ms` / `load_seconds`；`_ModelSlot` 新增 `last_call_ms` / `last_called_at`，由 `JobManager._record` 写入；后台概况页与模型卡片显示「启动耗时 / 调用耗时」，任务中心新增「启动耗时」列。
- **概况页实时硬件推荐**：`/admin/api/overview` 复用 `hardware.recommendations()`，前端概况页显示 CPU / 实时内存 / 实时显存 / 推荐首选与四模型逐项评估；后端每次请求实时探测（GPU 5 秒缓存），前端每 5 秒静默刷新。
- **预加载语义**：`preload_models` 指网关启动时自动在后台加载并常驻的模型（默认 `uspto50k`），避免首次调用等待；未预加载模型需管理员手动加载，未启动时调用报错。后台卡片徽章与配置说明已补充 tooltip。
- **回归**：`predict(model=uspto50k)` / `forward(model=forward_pistachio)` / `feasibility` / 未启动模型 403 / 模型类型错配 400 / `/v1/models/load` 403 / 耗时字段 / 概况页截图均通过；另修复 `main.py` 请求校验错误含 bytes 时的 500（改用 `jsonable_encoder` 返回 422）。

### 15. 模型调试页与 loky 规范化子进程崩溃修复（2026-12-31）

- **模型调试页**：管理后台「接入与开发」组新增「模型调试」（`app/admin_ui/pages/debug.js`，`?v=0.6.6`）。表单选模型 + 模式（predict / search / feasibility / forward）同步调用 `POST /admin/api/debug/run` 并展示结果（predict 候选反应与概率、search 路线与总概率/起始原料、forward 产物与命中标记、feasibility 评分与问题），同页展示模型后端运行状况（`GET /admin/api/debug/status`：服务/队列/硬件统计、模型池与 Worker 健康、运行环境与关键配置、最近错误、调试历史 localStorage）。调试调用以 `source=admin` 入队（来源标签「调试调用」），不受 `lazy_load` 开关影响：`debug_run` 直接 `mgr.load(model_key, reason="debug")` 并在 `job_manager.submit` 中以 `admin` 分支绕过 `access.resolve_model` 的已就绪门禁；predict `result` 补 `target`。页内所有地址经 `cleanMsg` 折叠为「后台服务」。
- **loky `TerminatedWorkerError` 根因（重要）**：网关以 `pythonw.exe` 常驻时，`model_manager` 用 `sys.executable` 拉起 worker → worker 即 `pythonw.exe` → worker 内 loky 经 `CreateProcess` 启动 `pythonw.exe ... --multiprocessing-fork` 规范化子进程，**在 pythonw 下一启动就被系统终止**（标准库 `multiprocessing.spawn` 在 win32 有 `WINENV/_base_executable` 处理，loky 没有）。与规范化进程数（实际 1~2）、内存（avail 7.1GB）无关；`python.exe` 下正常、`pythonw.exe` 下失败，把 `loky.backend.spawn._python_exe` 改为 `python.exe` 立即通过。修复：`proc.child_python()` 在 Windows 下把 `pythonw.exe` 换为同目录 `python.exe`，`model_manager` 启动 worker、`cli_search` 启动 runner 均改用它；`proc.fix_loky_executable()` 在 `ModelHost.load` / `ForwardHost.load` 建模型前防御性调用。修复后 worker 为 `runtime\python.exe -m app.workers.model_worker`，真实 predict `ok=true`（top-1 98.0% 阿司匹林，`call_ms` 18.5s）。
- **回归**：真实 CDP 全流程 predict（首次同步加载 1 分 49 秒，总耗时 12.7s）/ forward（命中期望产物 34.8%）/ feasibility（885ms）/ search fast（3 条路线，路线 1 一步 94.6%）通过；1440/1000/760/520 无横向溢出、`Runtime.exceptionThrown = 0`、无地址泄漏。详见 `model-backend/docs/installer-fixes-2026-12-27.md` §33。

- **稳定性补记（2026-12-31）**：`TerminatedWorkerError` 另有一类根因是网关以 `pythonw.exe` 常驻时 loky 规范化子进程被系统终止，修复为 worker 一律以同目录 `python.exe` 启动（`proc.child_python`）并在 worker 内 `fix_loky_executable()` 兜底，详见 §15。

### 16. 本地队列全流程调试、繁忙度上报与多设备均衡派单（2026-12-31）

- **本地繁忙度快照**：`provider_agent.busy_snapshot()` 汇总队列按来源快照（`job_manager.queue_snapshot` 新增 `local_pending/community_pending/local_running/community_running/queue_by_model`）、模型加载数、并发与缓冲配置，产出 `busy/reason/accepting/community_inflight/local_pending/local_running/loading_models/capacity/util_pct/effort/queue_by_model`。
  - 判定：`idle_only && 加载中` →「模型加载中」；`idle_only && 本地在途>0` →「本地任务优先」；`社区在途 >= capacity` →「社区缓冲已满」；否则空闲。
  - 随注册 / 心跳 / claim 上报（注册与心跳增 `busy`，`load` 增 `community_inflight/local_inflight/effort/util_pct`；claim payload 增 `busy`）；本地任务入队/完成、社区领取/释放、模型加载/卸载时经 `job_manager.change_hook` → `request_publish()` 立刻补发一次（限流 1s）。
- **卸载竞态保护**：社区任务结束且共享在线时先刷新上报，再用 `threading.Timer(grace, _finish_unload_if_idle)` 延迟卸载（`RETROSIN_PROVIDER_UNLOAD_GRACE_S`，默认 20s）；到期复查无 pending / 无 inflight / 无 running 才 `unload`，期间来了新任务则取消卸载。共享未在线或 grace=0 立即卸载。
- **新配置 `provider_max_queue`**（0~8，默认 0）：社区任务排队缓冲；`capacity = max_concurrency + max_queue`，缓冲越大本机持有越多，在途压力 `effort` 一并上报云端用于均衡派单。
- **云端均衡派单**（`backend/src/app/retrosyn/services/provider.service.js`）：
  - `summarizeBusy(payload)` 归一化节点繁忙度（旧节点无 busy 返回 `null` 退化为旧行为），`nodeLoadView` 解析节点负载；
  - `loadFleet` 汇总在线可接单节点与各自在途任务，`fleetForModel` 按运行中模型（懒加载兜底）与容量筛选候选节点；
  - `claim` 按「节点 busy → NODE_BUSY；本节点在途 ≥ capacity → NODE_BUSY；公平份额 `max(1, floor((同模型在途+1)/候选节点数))`」过滤候选任务，都不闲时放行，全部被过滤返回 `NODE_BUSY`；`hasOnlineRunningModel` 仅在有 `active < capacity` 的节点时返回 true；
  - `admin-overview.service.js` 输出 `load`（modelsJson.busy）。
- **后台展示**：算力共享页（`?v=0.6.7`）顶部 5 卡（新增「繁忙度」卡：pill + 进度条 + 原因），新增「调度与负载」卡（8 项指标 + 每模型本地排队/社区排队/社区执行中表），节点配置加「社区任务排队缓冲」；`/v1/health`（鉴权后）`provider` 增 `busy/accepting_reason/effort/local_inflight/community_inflight`；`/admin/api/overview` 与 `/admin/api/debug/status` 的 `provider` 增 `busy/busy_state/accepting_reason`（overview 的 provider 不再返回 `server`）。
- **验证**：本地队列全流程 mock 端到端 26/26 通过（注册/心跳 busy、社区任务自动领取→执行→result、完成后自动卸载、执行中 busy=True/effort=1/accepting=False、本地任务抢占→release、超时 fail retriable、缺参 fail 不重试、未注册模型不领取、两节点 6 任务 3/3 均衡、并发 claim 唯一成功）；重启本地网关后 `/v1/health`、`/admin/api/provider`、`/admin/api/overview`、`/admin/api/debug/status` 新字段生效；无头 Chrome 验证算力共享页 5 卡/调度负载卡/缓冲输入/窄屏与概览、调试页 busy pill。详见 `model-backend/docs/installer-fixes-2026-12-27.md` §34。
