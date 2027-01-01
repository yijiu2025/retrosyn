# 模型侧 API 清单与本地使用分析

> 适用范围：`model-backend/`（Python FastAPI 模型回调网关，默认 `127.0.0.1:8001`）
> 对照：`backend/`（Node 云端/主后端）、`frontend/`（Vue 应用）
> 结论基于代码现状（2026-12-30），不依赖 `docs/` 里的历史设计稿。

本文按**请求方向**分两组：

- **A. 模型后端 → 后端服务器（出站）**：本地网关主动发往 RetroSyn 云端 `api_base` 的请求（账号同步、算力共享、诊断上报、地址发现、更新检查）。
- **B. 本地环境 / 主后端 → 模型后端（入站）**：用户、前端、主后端调用本机模型服务的接口（统一入口 `POST /`、`/v1/*` 兼容路径、`/admin/api/*` 管理接口）。

---

## 0. 通用约定（两组 API 共用）

### 0.1 网关地址与端口

| 项 | 说明 |
| --- | --- |
| 默认监听 | `0.0.0.0:8001`（局域网/本机都可访问；管理后台默认同源） |
| 本地接入地址 | `http://127.0.0.1:8001/`（前端本地模式 baseUrl 可填 `/local-infer` 由反代转发） |
| 云端地址 | 不是硬编码：从固定公开地址 `endpoint.json` 发现（`api_base`），本地手动改地址后以 `cloud:server` 为准 |
| 固定发现源 | `https://yijiu2025.github.io/retrosyn-infer/endpoint.json`（主，模型服务仓库 Pages 发布 `docs/public/endpoint.json`）、`https://raw.githubusercontent.com/yijiu2025/retrosyn-infer/main/docs/public/endpoint.json`、jsDelivr / ghproxy 兜底；旧地址 `yijiu2025/retrosyn` 仅兼容镜像 |
| 发现缓存 | 5 分钟 TTL，拉取失败回退 GitHub CDN 兜底 → 本地缓存 → 内置兜底 `http://103.236.82.211:5005` |
| 公开文档 | 默认关闭（`RETROSIN_PUBLIC_DOCS=false`）；`/docs`、`/redoc`、`/openapi.json` 关闭时返回 404 |
| 时区/版本 | 版本在 `config.VERSION`；协议 `RSIP v1` |

### 0.2 鉴权方式

| 调用方 | 凭据 | 来源 / 约束 |
| --- | --- | --- |
| 入站业务 API（`POST /`、`/v1/*`） | `Authorization: Bearer <API Key>` 或 `X-API-Key` | 管理后台「Key 管理中心」创建，`sk-rs-...`；默认 `api_key_required=true`，回环也必须有 Key；关闭后仅回环可匿名 |
| 入站业务 API（云端直连设备） | `Authorization: Bearer RSA-<publicId>.<ts>.<nonce>.<sig>` | 云端「我的模型设备 → 直接使用」签发的 5 分钟短效令牌；由节点令牌派生 HMAC，不占用本地 Key 配额 |
| 入站管理 API（`/admin/api/*`） | `X-Admin-Token: <管理会话>` 或 `Authorization: Bearer <管理会话>` | 管理密码登录后获得的会话令牌（7 天有效）；仅 `auth/status`、`auth/login`、首次 `auth/setup` 免鉴权 |
| 出站 → 云端（账号/节点管理类） | `Authorization: Bearer <access_token>` 或 Cookie `sid/sid_r`（Session 模式） | 由通用 OAuth 2.1 登录界面通过 `postMessage` 下发，仅存本机 SQLite `kv` |
| 出站 → 云端（共享算力代理） | `Authorization: Bearer <节点令牌 nsk_...>` | 登录后自动签发托管令牌，或未登录自动申请匿名算力令牌；不接受手动填写 |
| 出站 → 云端（诊断/存在上报） | 无鉴权，仅 `X-RetroSyn-Device-Code: RS-XXXXXXXX-XXXXXXXX-XXXXXXXX` | 匿名允许；永久设备码本地生成 |
| 出站 → 云端（`/api/*` 同源代理） | 透传浏览器 Cookie/头 | 仅转发到 `cloud_sync.server()`，不接受任意目标 URL |

### 0.3 通用响应信封

**业务 API 成功**：由各接口定义（统一入站推理为 `{ok, mode, model, job_id, elapsed_ms, call_ms, queue_ms, load_seconds, result}`）。

**错误（统一）**：

```json
{
  "ok": false,
  "error": "人类可读错误信息",
  "message": "同 error（兼容旧字段）",
  "detail": "对象或字符串的附加信息",
  "code": "机器可读错误码"
}
```

常见错误码：

| HTTP | code | 含义 |
| --- | --- | --- |
| 400 | `BAD_ACTION` / `BAD_MODE` / `BAD_PARAM` / `BAD_BODY` / `BAD_STEPS` / `BAD_KIND` | 参数/请求体非法 |
| 400 | `MISSING_SMILES` / `MISSING_REACTANTS` / `MISSING_STEPS` / `MISSING_JOB_ID` | 缺少必填项 |
| 400 | `MODEL_KIND_MISMATCH` | 正向/逆向模型用错 mode |
| 401 | `UNAUTHORIZED` / `ADMIN_UNAUTHORIZED` | 缺少/无效 API Key 或管理会话 |
| 403 | `MODEL_NOT_READY` / `MODEL_SWITCH_DISABLED` / `FORWARD_NOT_READY` / `KEY_DISABLED` | 模型未就绪 / 不允许切换 / Key 被停用 |
| 404 | `JOB_NOT_FOUND` / `USER_NOT_FOUND` / `NOT_FOUND` | 对象不存在 |
| 409 | `ALREADY_SETUP` / `MODEL_BUSY` | 状态冲突 |
| 422 | `VALIDATION_ERROR` | Pydantic 校验失败（附带 `detail[]`） |
| 429 | `QUOTA_EXCEEDED` / `RATE_LIMITED` / `CONCURRENCY_LIMITED` / `TOO_MANY_ATTEMPTS` | 配额/频率/并发/密码尝试超限 |
| 500 | `INTERNAL_ERROR` | 未处理异常（自动脱敏上报云端） |
| 502 | `BAD_GATEWAY`（代理） | 云端连接失败 |
| 503 | `NO_READY_MODEL` / `MODEL_LOAD_FAILED` / `JOB_FAILED` | 无可用模型 / 加载失败 / 执行失败 |
| 504 | `TIMEOUT` | 同步等待超时，作业已取消 |

**限流**：只对 `/v1/*` 中非只读接口生效（`/v1/health`、`/v1/me`、`/v1/models`、`/v1/models/available`、`/v1/hardware` 免限流）；默认每 Key **600 次/分钟**、**并发 4**（`RETROSIN_KEY_RATE_PER_MIN` / `RETROSIN_KEY_MAX_CONCURRENT`）。统一入口 `POST /` 本身**不**经过 `/v1/*` 前缀限流中间件（但内部走同一鉴权/配额/队列）。

---

# A. 模型后端 → 后端服务器（出站 API）

出站又分两类目标：
- **云端业务服务**（`api_base`，默认 `http://103.236.82.211:5005`）：账号、OAuth、节点、设备、任务协议、上报。
- **固定公开地址/更新源**：`endpoint.json`（GitHub Pages/raw/jsDelivr）、模型权重下载源、自更新压缩包。

## A1. OAuth 2.1 登录与会话

| # | 方法 路径 | 请求参数 | 返回（云端） | 功能 | 调用点 |
| --- | --- | --- | --- | --- | --- |
| A1.1 | `POST /api/oauth2.1/token` | `{grant_type:"refresh_token", client_id:"retrosyn", refresh_token}` | `{access_token, refresh_token?, expires_in?}` 或错误 `{error, error_description}` | JWT 模式刷新 access_token | `cloud_sync._refresh_if_needed()` |
| A1.2 | `POST /api/oauth2.1/revoke` | `{token: refresh||access, client_id:"retrosyn"}` | 任意（只判状态码） | 登出时撤销 OAuth 令牌 | `cloud_sync.logout(revoke=True)` |
| A1.3 | `POST /api/auth/v1/bind-session` | 头 `Origin/Referer=云端`，可带 `x-device-id`、`User-Agent`、`X-RetroSyn-Device-Code`、`X-RetroSyn-Client: model-service`；体 `{session_token}`。云端据此在登录日志 `details.client` 记为 `model-service`，**模型服务后台登录链路（0.3.16+）改发 `X-RetroSyn-Client: model-admin` 记为 `model-admin`**（缺省/网页端为 `web`），并把 `X-RetroSyn-Device-Code`（合法 RS-xxxx）写入 `details.deviceCode`；响应 `Set-Cookie` | 200 + `Set-Cookie: sid/sid_r/device_id`；信封 `{code:200,data}` | 生产 Session 模式：用登录页下发的临时 session_token 换正式 Cookie | `cloud_sync._bind_session()` |
| A1.4 | `POST /api/auth/v1/logout` | `{app:"retrosyn"}`；Cookie + `x-device-id` + `User-Agent` | 任意 | Session 模式登出注销会话 | `cloud_sync.logout()` |

说明：登录表单本身不在网关实现，由本地集成的 `admin_ui/auth`（oauth21 生产产物）在 iframe 中完成，成功后 `postMessage` 给 `/admin/api/cloud/adopt-token`。

## A2. 云端业务接口（需登录凭据；经 `cloud_sync._api()` 自动带 Bearer 或 Cookie + 设备码）

| # | 方法 路径 | 请求参数 | 返回（`data` 解包后） | 功能 | 调用点 |
| --- | --- | --- | --- | --- | --- |
| A2.1 | `GET /api/retrosyn/v1/me` | 无 | `{user:{...}}` | 校验凭据 + 拉取用户资料 | `sync_now`、`adopt_tokens` |
| A2.2 | `GET /api/retrosyn/v1/credits` | 无 | `{...}`（前端 `CreditSummary`：`balance/earnBalance/purchasedBalance/recent` 等） | 拉取积分账户快照 | `sync_now` |
| A2.3 | `GET /api/retrosyn/v1/contribution` | 无 | `{credits, doneJobs, suspiciousJobs, durationMs, onlineProviders, sharedModels[], providers[{publicId,name,status,sharedEnabled,lastHeartbeatAt,dailyUsed,dailyJobLimit}], recent[]}` | 拉取算力贡献快照 | `sync_now` |
| A2.4 | `GET /api/retrosyn/v1/my-devices` | 无 | `{items:[{publicId,name,deviceCode,online,sharedEnabled,directEnabled,baseUrl,models,sharedModels,hardware,...}]}` | 拉取「我的模型设备」并识别本机归属 | `sync_now`、`refresh_my_devices` |
| A2.5 | `POST /api/retrosyn/v1/my-devices/register` | `{device_code, name}` | `{device:{publicId,name,directEnabled,baseUrl,...}, nodeToken}` | 登录后把本机设备自动登记到当前账号，签发设备/节点令牌 | `register_local_device` |
| A2.6 | `POST /api/retrosyn/v1/provider-nodes` | `{name}` | `{publicId, nodeToken}` | 登录且开启共享时签发账号托管节点令牌 | `ensure_node_token` |
| A2.7 | `PATCH /api/retrosyn/v1/provider-nodes/{publicId}` | 开启：`{sharedEnabled:true, idleOnly:bool}`；关闭：`{sharedEnabled:false}` | 任意（200/204） | 同步云端节点共享开关 | `ensure_node_token`、`disable_node_sharing` |
| A2.8 | （云端管理页由前端直调，非网关出站）`POST /api/retrosyn/v1/provider-nodes` / `PATCH` / `POST .../rotate` / `DELETE` | 名称、限额、轮换等 | 同前端 `ProviderNode` | 云端管理节点（算力共享页） | `frontend/src/api/retrosyn.ts` |
| A2.9 | （云端管理页由前端直调）`POST /api/retrosyn/v1/my-devices/{id}/run` | `{kind, params, timeoutMs}` | `{ok, device, result}`（`runDirect` 代理调用设备本地 `/`） | 云端直接使用指定设备推理 | `device.service.js#runDirect` |

## A3. 匿名节点 / 设备侧（未登录或登录均可用）

| # | 方法 路径 | 请求参数 | 返回 | 功能 | 调用点 |
| --- | --- | --- | --- | --- | --- |
| A3.1 | `POST /api/retrosyn/v1/node/anonymous-token` | `{device_code, node_id, node_name}`；头 `X-RetroSyn-Device-Code` | `{nodeToken, public_id}` | 未登录时申请匿名算力令牌（不归属、不计积分） | `ensure_anonymous_node_token` |
| A3.2 | `POST /api/retrosyn/v1/node/presence` | `{device_code, node_id, version, platform:{os,python,cpu_count}, provider_enabled}` | 任意（成功返回 HTTP 2xx） | 匿名存在心跳（只报设备存在与是否提供算力） | `diagnostics.report_presence()` |
| A3.3 | `POST /api/retrosyn/v1/node/report` | `{device_code, node_id, version, kind, message, stack, diagnostics:{version,platform,recent_errors}, extras, ts}` ≤16KB | 任意 | 异常/Bug/用户反馈脱敏明细上报 | `diagnostics.report()/_send()/_post_to()` |

说明：A3.3 在本地失败时会入队到 `data_dir/reports/*.json`（最多 20 条、7 天过期），由 `flush_pending()` 重试；`kind` 由调用场景取 `error/crash/feedback/...`。

## A4. 云端直连设备协议（云端 `device.service.js` → 本地模型服务，属于「云端 → 本机」入站）

这里列出来是为了和 A2/A3 对照：云端「我的模型设备 → 直接使用」并不是模型后端主动出站，而是云端后端**反向调用**本机网关：

| # | 云端行为 | 本地接收接口 | 请求 | 返回 | 说明 |
| --- | --- | --- | --- | --- | --- |
| A4.1 | `POST /api/retrosyn/v1/my-devices/{id}/run` | `POST /`（`action:"infer"`, `mode` 由 `kind` 给出） | 头 `Authorization: Bearer RSA-<publicId>.<ts>.<nonce>.<sig>`；体 `{action:"infer", mode:kind, ...params}` | 统一推理信封 `{ok, mode, model, job_id, elapsed_ms, call_ms, queue_ms, load_seconds, result}` | 超时 `max(5000, min(600000, timeoutMs||120000))`；仅允许该用户名下、已开启 `direct_enabled` 且登记了 `baseUrl` 的设备 |

## A5. 共享算力节点代理（`provider_agent` → 云端 `/api/retrosyn/v1`，节点令牌 Bearer）

公共请求头：`Authorization: Bearer <nsk_...>`、`Accept: application/json`、`X-RetroSyn-Device-Code`。

| # | 方法 路径 | 请求参数 | 返回（云端） | 功能 | 调用点 / 频率 |
| --- | --- | --- | --- | --- | --- |
| A5.1 | `POST /api/retrosyn/v1/provider/register` | 见下「注册体」 | `{ok, ...}`；失败 404 → `unsupported`、401/403 → `unauthorized` | 节点注册（携带模型与硬件能力） | `_heartbeat_loop`，注册成功前重试 |
| A5.2 | `POST /api/retrosyn/v1/provider/heartbeat` | 注册体 + `{accepting_jobs, idle_only, load:{running,queued}, current_job, stats}` | `{ok, status, accepting}` | 周期心跳，刷新在线/接单状态 | 注册后每隔 `_HEARTBEAT_INTERVAL_S` |
| A5.3 | `POST /api/retrosyn/v1/provider/claim` | `{models:[已注册模型], max_wait_s}` | `{job:{job_id, kind, model, params, lease_id, task_fingerprint, max_attempts, attempt}}` 或空单 `{retry_after_s, code?}` | 长轮询领社区任务 | `_claim_loop`，在线且可接单时持续 |
| A5.4 | `POST /api/retrosyn/v1/provider/jobs/{job_id}/progress` | `{lease_id, progress:{phase,percent,elapsed_s}, task_fingerprint}` | `{ok}` | 上报进度 | `_report_one`，运行中每 ≥3s |
| A5.5 | `POST /api/retrosyn/v1/provider/jobs/{job_id}/result` | `{lease_id, result: <脱敏后的作业结果>, task_fingerprint}` | `{ok, credited, earned_credits?, anonymous?, reason?}`；409/410=租约失效 | 上报最终结果并结算贡献 | 作业 `done` 时 |
| A5.6 | `POST /api/retrosyn/v1/provider/jobs/{job_id}/fail` | `{lease_id, error, error_code, retriable, task_fingerprint}` | `{ok, requeued, attempts, error_code?}` | 上报失败（可重试则回队） | 作业 `failed` 时；入队异常时也直接发 |
| A5.7 | `POST /api/retrosyn/v1/provider/jobs/{job_id}/release` | `{lease_id, reason, retriable:true, task_fingerprint}` | `{ok, requeued, attempts}` | 释放社区任务回队（本地抢占/关闭共享/取消） | `_report_one(cancelled)`、`release_active()` |
| A5.8 | （云端反查 / 节点列表）`GET /api/retrosyn/v1/contribution` 等由前端直调 | — | — | 贡献面板 | 前端不经过模型网关 |

**A5.1/A5.2 注册体（`registration_payload()`）**：

```json
{
  "node_name": "主机名或节点名称",
  "device_code": "RS-XXXXXXXX-XXXXXXXX-XXXXXXXX",
  "protocol_version": 1,
  "models": [
    {"key":"uspto50k","label":"...","state":"ready|unloaded","default":true,"running":true,
     "lazy_load":false,"tier":"reverse","est_ram_gb":0,"est_vram_gb":0,"est_load_s":0,
     "capability":0,"recommended":true}
  ],
  "registered_models": ["uspto50k"],
  "running_models": ["uspto50k"],
  "lazy_load_models": [],
  "lazy_load_enabled": false,
  "shared_models": ["uspto50k"],
  "hardware": {
    "cpu_cores": 16, "cpu_model": "AMD ...", "ram_total_gb": 64, "ram_available_gb": 40,
    "gpu": "NVIDIA ...", "vram_total_gb": 24, "vram_free_gb": 20
  },
  "recommended_models": ["uspto_full","uspto50k","pistachio"],
  "version": "0.3.x"
}
```

`accepting_jobs` 由 `_cfg["enabled"] && status=="online" && active < max_concurrency && !(idle_only && local_busy())` 决定。

**节点注册/心跳失败退避**：指数退避（`_BACKOFF_STEPS`），连续 `_MAX_FAILS` 次离线后把 `last_error` 中的主机名 / 地址做 `scrub_hosts()` 清洗；404 视为 `unsupported`（云端暂未开放节点接口），401/403 视为 `unauthorized`（需重新登录/重开共享重签令牌）。

## A6. 同源 `/api/*` 透传代理（本地登录页 → 云端）

| # | 本地路径 | 目标 | 请求 | 返回 | 功能 |
| --- | --- | --- | --- | --- | --- |
| A6.1 | 任意 `GET/POST/PUT/PATCH/DELETE/OPTIONS /api/{rest:path}` | `cloud_sync.server() + /api/{rest:path}`（含 query） | 原样转发除 `host/content-length/accept-encoding/connection` 外的头；重写 `Host`、`Origin=base`、`Referer=base+"/auth/"` | 原状态码/头/体，`Set-Cookie` 去掉 `Domain=`；浏览器端可接收；超时 25s，不跟随重定向 | 让本地集成的 oauth21 登录页与云端同源；`/api/v1/client-error` 直接 204 |

## A7. 地址发现与自更新（固定公开源）

| # | 目标 | 请求 | 返回 | 功能 | 触发 |
| --- | --- | --- | --- | --- | --- |
| A7.1 | `GET <endpoint.json 三个源依次尝试>`（GitHub Pages / raw + `?t=分钟` 去 CDN 缓存；jsDelivr 不带） | 无鉴权，`Accept: application/json`，`Cache-Control: no-cache` | `{api_base, oauth_base, admin_base, notice, updated_at, version, release:{version, min_version, published_at, notes, download_url/url, sha256, force, channel}}` | 发现云端地址与更新信息；每源 3.5s 超时 | 启动时强制、后台每 300s 一次、管理后台刷新 |
| A7.2 | `GET <release.download_url>`（仅 https 或本机回环） | 流式下载 zip，校验 `sha256` | zip 文件 | 自更新下载（管理后台「检查更新 → 立即更新」） | `self_update.begin_update()`；失败 `diagnostics.report("error")`，成功 `report("feedback", "节点自动更新成功")` |
| A7.3 | 模型权重下载（figshare 官方源 / `RETROSIN_MODEL_MIRROR` 镜像） | 分片下载（支持续传），MD5 校验 → 解压 → 权重校验 | 权重文件 | 管理后台「在线下载模型」 | `admin_api/models/download` → `model_download.start()`，状态经 `/admin/api/models/download/status` 轮询 |

说明：A7.3 不在 `cloud_sync` / `provider_agent` 里，是本地管理后续任务（属于「模型后端 → 外网」，列此备查）。

## A8. 出站调用汇总与频率

| 出站模块 | 目标 | 频率/触发 | 失败影响 |
| --- | --- | --- | --- |
| `cloud_sync` 账号同步 | 云端 `/api/retrosyn/v1/me|credits|contribution|my-devices` | 启动一次 + 每 60s（已登录且 `auto_sync`） | 只记录 `last_error`，不阻断本地推理 |
| `cloud_sync` 地址发现 | `endpoint.json` | 启动 + 每 300s | 回退缓存/内置 |
| `provider_agent` | 云端 `/api/retrosyn/v1/provider/*` | 注册/心跳/领单/上报常驻线程（可被 `idle_only` 暂停领单） | 退避重试；本地推理不受影响 |
| `diagnostics` | 云端 `node/presence`、`node/report` | 启动时 postPresence；错误/崩溃发生时；手动反馈 | 入队重试，最多 20 条 |
| `self_update` | endpoint.json release + 下载 zip | 手动检查/更新 | 本地状态记录，可回滚 |
| `/api/*` 代理 | 云端 `api_base` | 仅在本地登录页/管理页需要时 | 直接 502 |

**重要边界**：以上所有出站都**不经过**入站 API Key；本地未登录云端账号时，除 A3（匿名存在/反馈/匿名算力）与 A7（地址发现）外，云端相关功能（账号同步、托管节点、设备归属）全部跳过，**本地推理照常使用**。

---

# B. 本地环境 / 主后端 → 模型后端（入站 API）

入站是本地/局域网对模型服务的调用。分四层：

1. **唯一对外入口 `POST /`**（统一入口，按 `action` 分发）——管理后台「接入指南/接口文档」推荐的方式。
2. **`/v1/*` 兼容路径**（`include_in_schema=False`，与 `POST /` 共用鉴权/校验/队列/信封）——主后端 `inference-client.js` 与旧客户端使用。
3. **`/admin/api/*` 管理接口**（需管理会话，供 `admin_ui` 使用）。
4. **其他**：根信息 `GET /`、`/health`（及 `/v1/health`）、管理页静态资源、`/auth` 登录界面、`/api/*` 透传代理。

## B1. 统一入口 `POST /`

请求体：`{"action": "...", ...}`；`action` 可省略或为 `infer`，此时按参数自动判定 mode。`action` 也可直接用推理 mode 名（`predict`/`search`/`feasibility`/`forward`），等价于 `infer + mode`。

### B1.1 action 一览

| action | 需要请求体 | 鉴权 | 请求参数（除 action） | 返回 | 功能 |
| --- | --- | --- | --- | --- | --- |
| `infer`（或省略） | 是 | API Key / 设备令牌 | `{mode?, model?, client_request_id?, ...mode 专属参数}` | 统一推理信封（见 B1.2） | 同步推理（等结果） |
| `predict` | 是 | 同上 | 同 `mode=predict` | 统一信封 | 同步单步预测 |
| `search` | 是 | 同上 | 同 `mode=search` | 统一信封 | 同步多步路线搜索 |
| `feasibility` | 是 | 同上 | 同 `mode=feasibility` | 统一信封 | 逆向路线可行性评分 |
| `forward` | 是 | 同上 | 同 `mode=forward` | 统一信封 | 独立正向预测 |
| `jobs` | 是 | 同上 | `{kind:"predict"|"search"|"feasibility"|"forward", params:{...}, model?, client_request_id?}` | `{ok, job_id, status, model, kind}` | **提交异步作业**，立即返回 job_id |
| `job` | 是 | 同上 | `{job_id}` | 作业快照（见 B3.3） | 查询作业状态/进度/结果 |
| `job/cancel` | 是 | 同上 | `{job_id}` | `{ok, job_id, status}` | 取消作业（排队中直接取消；执行中置 cancel_requested） |
| `job/events` | 是 | 同上 | `{job_id}` | SSE 流（`snapshot`/`progress`/`log`/`done`/`failed`/`cancelled`） | 推送作业进度，支持 `Last-Event-ID` 续传 |
| `models` | 否 | API Key | 无 | 模型目录（同 `GET /v1/models`） | 模型列表 + 运行状态 |
| `models/available` | 否 | API Key | 无 | 可用模型（见 B2.2） | 「我能用什么模型」 |
| `hardware` | 否 | API Key | 无 | 硬件画像与推荐（见 B2.3） | 设备评估/选模型 |
| `health` | 否 | 公开（详情需鉴权/本机） | 无 | 见 B2.1 | 存活探测 |
| `me` | 否 | API Key | 无 | 当前 Key 归属/配额/用量 | 查配额 |
| `chem/parse` | 是 | API Key | `{text, format?}` | `{ok, kind, smiles, canonical_smiles, formula, molecular_weight, n_atoms}` | 解析 SMILES/MOL/SDF/CDXML |
| `chem/depict` | 是 | API Key | `{smiles, format?}`（`svg`/`molfile`） | `{ok, format, data}` | 结构 2D 图 |
| `chem/descriptors` | 是 | API Key | `{smiles:[...]}` | `{ok, results:[{smiles, canonical_smiles, formula, molecular_weight, exact_mass, logp, tpsa, hbd, hba, rotatable_bonds, aromatic_rings} | {smiles, error}]}` | RDKit 确定性描述符 |
| 其他 | — | — | — | 400 `BAD_ACTION` | 不支持的 action |

### B1.2 推理参数表（`app/schemas/infer.py::MODE_SCHEMAS` 单一事实源）

**公共信封字段**（不进入 mode 参数）：`model`、`client_request_id`（幂等去重键）；`mode` 由 action/字段推断；未知字段静默忽略；`targetSmiles` 兼容为 `smiles`。

#### mode=predict

| 参数 | 类型 | 必填 | 默认 | 边界 | 说明 |
| --- | --- | --- | --- | --- | --- |
| `smiles` | str | 是 | — | — | 目标分子 SMILES（`targetSmiles` 兼容） |
| `num_results` | int | 否 | 5 | 1–20 | 返回候选数 |

返回 `result`：`{model, target, reactions:[{reaction:"A.B>>C", reactants:["A","B"], product:"C", probability}], results:同 reactions}`。

#### mode=search

| 参数 | 类型 | 默认 | 边界/枚举 | 说明 |
| --- | --- | --- | --- | --- |
| `smiles` | str | —（必填） | — | 目标分子 |
| `max_routes` | int | 5 | 1–20 | 最多提取路线数 |
| `max_calls` | int | 60 | 5–400 | 模型调用次数预算 |
| `time_limit` | float | 120.0 | 10–600 | 搜索墙钟上限（秒） |
| `max_depth` | int | 3 | 1–8 | 最大逆推深度 |
| `max_heavy_atoms` | int | 10 | 1–40 | 分子最大重原子数 |
| `preset` | str | `"fast"` | `fast/balanced/broad/verified/mcts/pdvn` | 一键档位；显式参数优先级更高 |
| `value_fn` | str | `"constant"` | `constant/complexity` | 节点代价函数 |
| `purchasable` | str[] | `[]` | — | 可采购原料（点号分隔或数组） |
| `required_materials` | str[] | `[]` | — | 必需原料过滤（路线须包含） |
| `algorithm` | str | `"retro_star"` | `retro_star/bfs/mcts/pdvn` | 搜索算法 |
| `use_forward_filter` | bool | false | — | 启用正向模型过滤 |
| `forward_top_k` | int | 5 | 1–50 | 正向过滤 top_k |
| `limit_iterations` | int | 1,000,000 | 1–10,000,000 | 迭代上限 |
| `limit_graph_nodes` | int | 100,000,000 | 1–1,000,000,000 | 图节点上限 |
| `stop_on_first_solution` | bool | false | — | 找到首条即停 |
| `expand_purchasable_target` | bool | false | — | 展开可采购目标 |
| `prevent_repeat_mol_in_trees` | bool | false | — | 树内禁止重复分子 |
| `canonicalize_inventory` | bool | false | — | 库存规范 SMILES |
| `remove_stereo_from_targets` | bool | false | — | 去除目标立体信息 |
| `and_node_cost_fn_class` | str | `ReactionModelLogProbCost` | `ReactionModelLogProbCost/ConstantNodeEvaluator` | AND 节点代价 |
| `mcts_bound_constant` | float | 1.0 | 0.01–100 | MCTS 探索常数 |
| `mcts_bound_function` | str | `pucb_bound` | `pucb_bound/uct_bound` | MCTS 上界函数 |
| `mcts_min_num_visit_to_expand` | int | 1 | 1–100 | MCTS 最少访问扩展 |
| `mcts_reward_function_class` | str | `HasSolutionValueFunction` | `HasSolutionValueFunction/ConstantNodeEvaluator` | MCTS 奖励 |
| `mcts_policy_class` | str | `ReactionModelProbPolicy` | 固定 | MCTS 策略 |
| `mcts_value_constant` | float | 0.5 | -100–100 | MCTS 价值常数 |
| `pdvn_c_dead` | float | 5.0 | 0–100 | PDVN 死胡同惩罚 |
| `pdvn_bound_constant` | float | 100.0 | 0.01–1000 | PDVN 上界常数 |
| `pdvn_bound_function` | str | `pucb_bound` | `pucb_bound/uct_bound` | PDVN 上界函数 |
| `pdvn_value_syn_constant` | float | 0.5 | -100–100 | PDVN 合成价值常数 |
| `pdvn_value_cost_constant` | float | 0.0 | -100–100 | PDVN 成本价值常数 |
| `pdvn_and_cost_constant` | float | 0.1 | -100–100 | PDVN AND 代价常数 |
| `search_backend` | str | `""` | `""/resident/cli` | 兼容旧别名：`cli→fast`，`resident→balanced` |

返回 `result`：`{model, target, original_target, preset, value_fn, algorithm, graph_type, and_node_cost_fn_class, search_backend?, routes:[{steps:[{product, reactants, reactants_joined, probability}], num_steps, total_probability, material_count}], starting_materials[], stats, search_seconds, filtered_out?, cli_results_dir?}`。

#### mode=feasibility

| 参数 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `steps` | array | `[]` | `[{step_index, product, reactants:[...], conditions?}]`；可传单条对象 |
| `smiles` + `reactants` | str + str[] | — | 单步快捷写法（与 steps 二选一或并用） |
| `top_k` | int | 5（1–50） | 每步正向候选数 |

返回 `result`：`{forward_model, overall_score, step_count, passed_steps, steps:[{step_index, product?, reactants?, status, score, matched_product, forward_top_k?, details:{top_products:[{smiles,probability}]}}], issues[], top_k}`。只支持独立正向模型 `forward_pistachio`；非社区任务会自动使用该模型。

#### mode=forward

| 参数 | 类型 | 必填/默认 | 说明 |
| --- | --- | --- | --- |
| `reactants` | str 或 str[] | 必填 | 反应物，字符串按 `.` 拆分 |
| `product` | str | `""` | 期望产物（命中校验） |
| `top_k` | int | 5（1–50） | 候选数 |

返回 `result`：`{forward_model, reactants[], products:[{smiles,probability}], top_products, product, matched, score, status:"ok"|"not_reproduced", issues[]}`。

### B1.3 统一推理信封（同步 `infer`/`predict`/`search`/`feasibility`/`forward`）

```json
{
  "ok": true,
  "mode": "search",
  "model": "uspto50k",
  "job_id": "3f2c...",
  "elapsed_ms": 2100.0,
  "call_ms": 2100.0,
  "queue_ms": 0.0,
  "load_seconds": 0.0,
  "result": { "...": "按 mode 上面列出" }
}
```

- `queue_ms = (started_at - created_at)*1000`（排队耗时）；`elapsed_ms/call_ms` 为提交到完成的总墙钟。
- 同步等待上限：`search` = `min(time_limit,600)+420s`；其他 = `420s`。超时返回 504 `TIMEOUT` 并取消作业（`detail.job_id`）。
- 失败：`ok:false` 按统一错误信封；`detail` 附加 `{job_id, status, available_models, lazy_models}`。

## B2. `/v1/*` 兼容路径与元数据接口

| # | 方法与路径 | 鉴权 | 请求 | 返回 | 功能 |
| --- | --- | --- | --- | --- | --- |
| B2.1 | `GET /v1/health` | 公开；详情需「鉴权/本机/`RETROSIN_PUBLIC_HEALTH_DETAIL`」 | 无 | 基础：`{status:"ok", ok, service:"retrosyn-infer", version, protocol_version, auth_required}`；详情追加 `{uptime_s, default_model, models:{loaded,...}, queue:{queued,running,pending_by_model,running_by_model}, provider:{enabled,status,online,accepting}}` | 存活探测 |
| B2.2a | `GET /v1/models` | API Key | 无 | `{object:"list", data:[{id, object:"model", created, owned_by:"retrosyn", label, state, default, installed}], models:[...status_list...], forward:{...}, default_model, protocol_version, runtime, settings:{lazy_load, preload_models, max_resident}, available_models[], lazy_models[], assigned_model, allow_model_switch}` | 模型目录 + 运行状态（OpenAI 风格 data[]） |
| B2.2b | `GET /v1/models/available` | API Key | 无 | 见下「可用模型返回体」 | 「我能用什么模型」 |
| B2.3 | `GET /v1/hardware` | API Key | 无 | `{ok, device:{cpu,memory,gpu,disk...}, models:[{key,label,tier,installed,state,can_run_now,can_run_idle,recommended,reason,est_ram_gb,est_vram_gb,est_load_s,capability,compute}], recommended_models[], recommended_primary, runnable_models[], forward_runnable, margins:{ram_gb,vram_gb}}` | 硬件画像与模型推荐 |
| B2.4 | `GET /v1/me` | API Key | 无 | `{ok, user:{id,name,role,key_prefix,key_hint,disabled,created_at,last_used_at}（匿名时字段少）, quota:{daily,today,unlimited}, usage:{today_count,today_done,total_count,total_done}}` | 当前 Key 归属/配额/用量 |
| B2.5 | `POST /v1/infer` | API Key | 同 B1 推理参数（`mode` 必须/自动判定） | 统一推理信封 | 同 `action=infer` |
| B2.6 | `POST /v1/predict` | API Key | `{model?, smiles, num_results?}` | `{ok, model, reactions[], job_id, elapsed_ms}` | 兼容旧形状（无 `mode`/`result` 信封） |
| B2.7 | `POST /v1/search` | API Key | 同 `mode=search` | `{ok, job_id, elapsed_ms, ...search结果平铺, model}` | 兼容旧形状（结果平铺顶层） |
| B2.8 | `POST /v1/forward` | API Key | 同 `mode=forward` | 统一推理信封（`mode:"forward"`） | 独立正向预测 |
| B2.9 | `POST /v1/jobs` | API Key | `{kind, params:{...}, model?, client_request_id?}` | `{ok, job_id, status, model, kind}` | 异步作业提交（主后端 `job.service.js` 用它提交官方作业） |
| B2.10 | `GET /v1/jobs/{job_id}` | API Key | 无 | 作业快照（B3.3） | 查询 |
| B2.11 | `POST /v1/jobs/{job_id}/cancel` | API Key | 无 | `{ok, job_id, status}` | 取消 |
| B2.12 | `GET /v1/jobs/{job_id}/events` | API Key | 头 `Last-Event-ID` 或 `?last_event_id=` | SSE 流 | 进度推送 |
| B2.13 | `POST /v1/models/load` | API Key | `{model, forward?}` | **始终 403 `MODEL_SWITCH_DISABLED`**（`assert_model_operation_allowed()` 无条件拒绝） | 调用方切换模型（禁用） |
| B2.14 | `POST /v1/models/unload` | API Key | `{model}` | 同上 403 | 调用方卸载模型（禁用） |
| B2.15 | `POST /v1/chem/parse` / `depict` / `descriptors` | API Key | 同 B1.1 chem 三项 | 同 B1.1 | 化学工具 |
| B2.16 | `GET /`（根） | 公开 | 无 | `{ok:true, service:"retrosyn-infer", version, protocol:"RSIP v1"}`；`public_docs` 开时追加 `admin:"/admin", docs:"/docs"` | 服务信息 |
| B2.17 | `GET /docs`、`/redoc`、`/openapi.json` | 公开（仅当 `RETROSIN_PUBLIC_DOCS=true`） | — | OpenAPI UI / 文档 | 默认 404 |

**B2.2b `GET /v1/models/available` 返回体**：

```json
{
  "ok": true,
  "default_model": "uspto50k",
  "assigned_model": "uspto50k",
  "allow_model_switch": true,
  "lazy_load": false,
  "idle_unload_s": 0,
  "max_resident": 3,
  "models": ["uspto50k"],
  "lazy_models": [],
  "callable_models": ["uspto50k"],
  "details": [{
    "key":"uspto50k","label":"USPTO-50K","tier":"reverse","state":"ready","installed":true,
    "available":true,"lazy_loadable":false,"recommended":true,"reason":"...",
    "est_ram_gb":0,"est_vram_gb":0,"load_seconds":0.0,"last_call_ms":0.0,"last_called_at":0.0
  }],
  "recommended_models": ["..."],
  "recommended_primary": "uspto_full",
  "device": {"cpu":{},"memory":{},"gpu":{}},
  "hint": "使用 POST /v1/infer ..."
}
```

## B3. 模型访问策略与作业队列（影响本地调用的关键规则）

### B3.1 模型访问策略（`app/services/access.py`）

| 规则 | 行为 |
| --- | --- |
| `local_models()` | 当前**已启动**（`state=="ready"`、有 pid 且 worker 健康）∩ 已安装 ∩ `local_models` 白名单（空=全部 4 个模型） |
| `lazy_models()` | `lazy_load=True` 时，已安装∩硬件可运行∩当前未启动∩未被同模型队列占用的模型（可入队后自动加载） |
| `assigned_model()` | `default_model` 可用则用它，否则取 `local_models()[0]`，再否则 `lazy_models()[0]`，再否则默认值 |
| `resolve_model(requested, kind)` | 无可用模型（且懒加载关闭/无懒加载模型）→ 503 `NO_READY_MODEL`；不传 `model` → 用 `assigned_model`；传了 `model` 但 `allow_model_switch=false` 且≠assigned → 403 `MODEL_SWITCH_DISABLED`；传了但不在可用集 → 403 `MODEL_NOT_READY`；`forward_pistachio` 用于 predict/search → 400 `MODEL_KIND_MISMATCH`；逆向模型用于 forward/feasibility → 400 `MODEL_KIND_MISMATCH` |
| `allow_model_switch` | 默认 `True`（`runtime_config.SCHEMA`）；仅控制「请求里的 `model` 参数能否选非默认模型」，**不**控制 `POST /v1/models/load|unload`（后者永远 403） |
| `lazy_load` | 默认 `False`；`idle_unload_s>0` 会强制开启 `lazy_load`，`lazy_load=False` 会强制 `idle_unload_s=0` |
| `api_key_required` | 默认 `True`；只有显式关闭且来源为本机回环时才允许匿名 |

### B3.2 队列与调度（`app/services/job_manager.py`）

- **每模型一条 FIFO 队列 + 单消费者线程**：队列名 `jobq-<model>`；同一模型内串行执行（单 GPU 串行）。
- 队列分 `_high`/`_low`：`kind=="predict"` 进高优，其他（search/feasibility/forward）进低优。
- **本地优先**：`source != "community"` 的作业优先于 `source=="community"`（本地作业排队时让路；执行中的社区任务会被抢占并释放回队）。
- 优先级顺序：`本地 predict` > `本地 search/feasibility/forward` > `社区 predict` > `社区 search/...`。
- 幂等：`client_request_id` 相同直接返回已有作业。
- 作业 TTL：完成的本地/API 作业默认 3600s 后清理（社区任务不按此清理）。
- 进度：worker 上报 `{phase, percent, elapsed_s}`；`logs` 保留最近 30 条（内部保留 60 条）。
- `source`：`sync`（同步推理）、`api`（`/v1/jobs` 或 `action=jobs`）、`community`（云端派单）。

### B3.3 作业快照结构（`action=job`、`GET /v1/jobs/{id}`、SSE 事件）

```json
{
  "job_id": "...", "kind": "search", "status": "queued|running|done|failed|cancelled",
  "model": "uspto50k", "source": "sync|api|community",
  "progress": {"phase": "推理中", "percent": 10, "elapsed_s": 3.2},
  "logs": [{"ts": 0, "level": "info", "message": "..."}],
  "result": { "...": "完成后为模式结果" },
  "error": null, "error_code": null,
  "client_request_id": "...", "created_at": 0, "started_at": 0, "finished_at": 0,
  "duration_ms": 0.0, "load_seconds": 0.0, "user": "local"
}
```

### B3.4 SSE 事件

`GET /v1/jobs/{id}/events` 或 `action=job/events`：

- 首帧 `snapshot`（完整快照）；之后状态变化时 `progress`（`{status, progress, logs?}`）；终态发 `done`/`failed`/`cancelled` 后关闭。
- 轮询间隔 0.4s，单连接最长 900s；`Last-Event-ID`（或 `?last_event_id=`）可断点续传。

## B4. 管理后台 API（`/admin/api/*`，需管理会话）

> 前缀 `/admin/api`；除 `auth/status`、`auth/login`、首次 `auth/setup` 外，全部需 `X-Admin-Token` 或 Bearer 会话。

### B4.1 认证与会话

| 方法 路径 | 请求 | 返回 | 功能 |
| --- | --- | --- | --- |
| `GET /admin/api/auth/status` | 无 | `{ok, setup_required, password_configured, api_key_required, keys_count?}` | 是否已设管理密码 |
| `POST /admin/api/auth/setup` | `{password}`（≥6 位） | `{ok, token, default_key, status}` | 首次设置管理密码；同时创建默认 API Key「本地前端接入」 |
| `POST /admin/api/auth/login` | `{password}` | `{ok, token}` | 密码登录（连续失败节流 8 次/分钟） |
| `POST /admin/api/auth/password` | `{old_password, new_password}` | `{ok, token}` | 修改密码（旧会话全部失效） |
| `GET /admin/api/whoami` | 无 | `{ok, token_required, setup_required, api_key_required, loopback, version}` | 当前会话信息 |

### B4.2 概览、用量、硬件

| 方法 路径 | 请求 | 返回 | 功能 |
| --- | --- | --- | --- |
| `GET /admin/api/overview` | 无 | `{ok, service:{name,version,protocol_version,host,port,base_url,started_at,auth_required,admin_token_required,models_dir,data_dir}, models:[...], forward:{...}, model_counts, default_model, usage_today, usage_week_daily, usage_week_totals, by_model_today, provider:{status,message,online,accepting,enabled,server,node_name}, queue, access, system:{memory,gpu,cpu_count}, hardware, recommendations, recommended_models, recommended_primary, runnable_models, available_models, assigned_model, allow_model_switch, settings}` | 首页总览 |
| `GET /admin/api/usage?period=today|hour|7d|30d` | query `period` | `{ok, ...usage_summary, by_key[], users[]}` | 用量统计 |
| `GET /admin/api/hardware` | 无 | `{ok, device, models, recommended_models, recommended_primary, runnable_models, forward_runnable, margins}` | 硬件画像 |

### B4.3 模型管理、导入、下载

| 方法 路径 | 请求 | 返回 | 功能 |
| --- | --- | --- | --- |
| `GET /admin/api/models` | 无 | `{ok, models:[status], forward, forward_spec, default_model, settings, loaded[], hardware, recommendations, recommended_models, recommended_primary, runnable_models, available_models, lazy_models, lazy_load, assigned_model, allow_model_switch, registered_models}` | 模型管理页 |
| `POST /admin/api/models/{key}/load` | `{forward?:bool}` | `{ok, started, model, state:"loading", evicted[]}` 或 `{ok, started:false, already, model}` | 后台加载（立即返回，前端轮询状态） |
| `POST /admin/api/models/{key}/unload` | 无 | `{ok, model, model_status}` | 卸载 |
| `POST /admin/api/models/{key}/default` | 无 | `{ok, default_model}` | 设为默认逆向模型 |
| `POST /admin/api/models/{key}/reset` | 无 | `{ok, model, state:"unloaded"}` | 把 failed 重置为 unloaded |
| `POST /admin/api/models/{key}/forward/load` | 无 | `{ok, model, forward, model_status}` | 加载独立正向模型 |
| `POST /admin/api/models/{key}/forward/unload` | 无 | `{ok, model, forward, model_status}` | 卸载独立正向模型 |
| `POST /admin/api/pick-file` | `{initial?, title?, filter?}`（仅本机回环） | `{ok, path?}` | 弹 Windows 文件选择器 |
| `POST /admin/api/pick-folder` | `{initial?, title?}`（仅本机回环） | `{ok, path?}` | 弹目录选择器 |
| `POST /admin/api/models/import/check` | `{path, key?:"auto", force?}` | `{ok, ok_import, source, key, label, dirname, kind, target, zip_bytes, bytes_total, files_total, installed, force, strict_md5, md5, classes, checks[], problems[], warnings[], code, status}` | 导入前预检（zip 校验/官方 MD5/磁盘/占用） |
| `POST /admin/api/models/import` | `{path, key?, force?}` | `{ok, started:true, ...status}` | 启动后台解压导入 |
| `POST /admin/api/models/import/cancel` | 无 | `{ok, ...status}` | 取消导入 |
| `GET /admin/api/models/import/status` | 无 | `{ok, ...status, models: models_meta()}` | 导入进度 |
| `POST /admin/api/models/download` | `{key:"uspto50k|pistachio|uspto_full|forward_pistachio", force?}` | `{ok, started, ...status}` | 在线下载权重（figshare/镜像） |
| `POST /admin/api/models/download/cancel` | 无 | `{ok, ...status}` | 取消下载（分片续传） |
| `GET /admin/api/models/download/status` | 无 | `{ok, ...status}` | 下载进度 |

### B4.4 设置与启动配置

| 方法 路径 | 请求 | 返回 | 功能 |
| --- | --- | --- | --- |
| `GET /admin/api/settings` | 无 | `{ok, settings:{...}, schema:{_SCHEMA_META}, model_keys[], env, platform, hostname, db_name}` | 运行时设置（17 项） |
| `PUT /admin/api/settings` | 任意可编辑键子集（见下） | `{ok, changed[], settings}` | 修改设置（含联动与共享重建） |
| `GET /admin/api/settings/boot` | 无 | `{ok, values, runtime, schema, model_keys, endpoint:{host,source,updated_at,ok}, platform, hostname, db_name, launcher_managed, version}` | 启动配置页 |
| `PUT /admin/api/settings/boot` | 启动配置键值 | `{ok, ...}` | 写 `.env`/启动配置 |
| `POST /admin/api/service/restart` | 无 | `{ok, restarting:true}` 或 400 `RESTART_MANUAL` | 重启网关（退出码 42，仅启动器托管时） |

**可编辑设置项（`_SCHEMA_META`）**：

| key | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `default_model` | str | `uspto50k` | 未传 model 时使用 |
| `preload_models` | multi | `["uspto50k"]` | 启动预加载（`all`/`none`/key 列表） |
| `lazy_load` | bool | `false` | 懒加载（入队后自动加载未启动模型） |
| `max_resident` | int(1–5) | `3` | 最大常驻逆合成模型数 |
| `idle_unload_s` | int(0–86400) | `0` | 空闲卸载（>0 自动开懒加载） |
| `memory_guard` | bool | `true` | 严格内存守卫 |
| `local_models` | multi | `[]` | 本机可调用模型（空=硬件推荐） |
| `allow_model_switch` | bool | `true` | 允许请求用 `model` 参数选模型（不影响 `models/load|unload` 的 403） |
| `api_key_required` | bool | `true` | 强制 API Key（关闭仅本机回环可匿名） |
| `node_name` | str | 主机名 | 共享算力展示名 |
| `provider_enabled` | bool | `false` | 启用共享算力 |
| `provider_server` | str | `""` | 算力后台地址（跟随云端） |
| `provider_token` | secret 内部 | — | 节点令牌（拒绝手动写入，忽略） |
| `provider_idle_only` | bool | `true` | 仅空闲时接单 |
| `provider_models` | multi | `[]` | 注册上报模型（空=硬件推荐） |
| `provider_max_concurrency` | int(1–4) | `1` | 社区任务并发上限 |

### B4.5 反馈、Provider、云端、作业、用户、日志、文档、更新、环境

| 方法 路径 | 请求 | 返回 | 功能 |
| --- | --- | --- | --- |
| `GET /admin/api/feedback` | 无 | `{ok, enabled, presence_enabled, device_code, reason, pending, node_id, version}` | 上报状态 |
| `PUT /admin/api/feedback` | `{enabled?, presence_enabled?}` | 同上 | 开关自动上报/匿名存在 |
| `POST /admin/api/feedback/report` | `{message}`（≤2000 字） | `{ok, ...report结果, flushed, ...status}` | 手动提交反馈到云端 |
| `GET /admin/api/provider` | 无 | `{ok, ...provider.snapshot(), provider_models_config, model_keys, server_follows_cloud, cloud_server, cloud_logged_in, ...}` | 共享算力状态 |
| `POST /admin/api/provider/reconnect` | 无 | `{ok, ...snapshot}` | 重连共享算力 |
| `GET /admin/api/cloud/status` | 无 | `{ok, logged_in, server, ...}`（`cloud_sync.status(sync=False)`） | 云端账号状态 |
| `POST /admin/api/cloud/server` | `{url}` | 状态 | 手动设服务器地址（http(s)://host:port） |
| `POST /admin/api/cloud/server/auto` | 无 | 状态 | 恢复自动发现 |
| `POST /admin/api/cloud/server/follow` | `{enabled}` | 状态 | 算力后台是否跟随云端 |
| `POST /admin/api/cloud/node/unbind` | 无 | 状态 | 解绑节点（关共享 + 置 provider_enabled=false） |
| `POST /admin/api/cloud/endpoint/refresh` | 无 | `{ok, endpoint, status}` | 立即刷新 endpoint.json |
| `POST /admin/api/cloud/adopt-token` | `{access_token?, refresh_token?, expires_in?, url?, session_token?, user_agent?, device_id?}` | `{ok, status:"authorized", auth_mode, ...状态, node_binding, device_registration}` | 接收 oauth21 登录页 postMessage 下发的凭据并同步 |
| `POST /admin/api/cloud/sync` | 无 | `cloud_sync.status(...)` | 立即同步账号数据 |
| `POST /admin/api/cloud/node/bind` | 无 | `{ok, ...ensure_node_token/ensure_anonymous_node_token}` | 重签/修复节点令牌 |
| `POST /admin/api/cloud/device/register` | 无 | `{ok, device, public_id}` | 登记本机设备到账号 |
| `POST /admin/api/cloud/device/my-devices` | 无 | `status` | 刷新我的设备 |
| `POST /admin/api/cloud/auto-sync` | `{enabled}` | `status` | 自动同步开关 |
| `POST /admin/api/cloud/logout` | `{revoke?:true}` | `status` | 退出云端账号 |
| `GET /admin/api/jobs?status=&kind=&source=&limit=` | query | `{ok, jobs:[...]}` | 作业列表（不返回 result/logs） |
| `GET /admin/api/jobs/{job_id}` | 无 | 作业快照 | 作业详情 |
| `POST /admin/api/jobs/{job_id}/cancel` | 无 | 状态 | 取消作业 |
| `GET /admin/api/users` | 无 | `{ok, users[], api_key_required, auth_status, stats:{total,active,disabled,today_requests,today_done,total_requests}}` | Key/账号池 |
| `POST /admin/api/users` | `{name, role?:"admin"|"user", quota_daily?}` | `{ok, user, key}` | 创建 API Key（明文仅返回一次） |
| `PATCH /admin/api/users/{user_id}` | `{name?, role?, quota_daily?, disabled?}` | `{ok, user}` | 修改 |
| `POST /admin/api/users/{user_id}/rotate` | 无 | `{ok, user, key}` | 轮换 Key（旧 Key 立即失效） |
| `DELETE /admin/api/users/{user_id}` | 无 | `{ok}` | 删除 |
| `GET /admin/api/logs?limit=&level=&q=` | query | `{ok, logs[]}` | 本地事件日志 |
| `DELETE /admin/api/logs` | 无 | `{ok}` | 清空日志 |
| `GET /admin/api/docs` | 无 | `build_docs(base_url, snippets)`（模型/模式/参数/返回/错误码/示例/CLI 说明） | 「接口文档」页数据 |
| `GET /admin/api/access` | 无 | `{ok, base_url:"{base_url}", endpoint_url, v1_url, default_model, models, assigned_model, allow_model_switch, recommended_primary, auth_required, users[], snippets{curl_infer,curl_predict,curl_search,curl_search_cli,js_fetch,python}}` | 「接入指南」页数据（占位符由前端替换为当前来源） |
| `GET /admin/api/update/status` | 无 | `{ok, ...self_update.status()}` | 更新状态 |
| `GET /admin/api/update/check?force=` | query `force` | `{ok, current, latest, update_available, force, published_at, notes, download_url, sha256, can_auto_update, channel, source, offline, has_backup, residual_files}` | 检查更新 |
| `POST /admin/api/update/apply` | `{force?}` | `{ok, ...}` | 应用更新 |
| `POST /admin/api/update/cancel` / `rollback` / `cleanup` | 无 | `{ok, ...}` | 取消/回滚/清理残留 |
| `GET /admin/api/environment` | 无 | `{ok, version, python, executable, portable_runtime, utf8_mode, launcher_managed, gpu, torch, can_install_gpu, gateway_ok, missing[], skipped_install, install_running, paths{root,root_native,root_alias,models,models_native,models_alias,data,data_native,data_alias}, install_log}` | 运行环境自检 |
| `GET /admin/api/environment/torch` | 无 | `{ok, ..._TORCH_SWITCH}` | torch 变体切换进度 |
| `GET/POST /admin/api/environment/torch/check` | GET `?variant=cpu|gpu`；POST `{variant, probe_net?}` | `{ok, ok_switch, checks[], problems[], warnings[], ...}` | 切换前检查 |
| `POST /admin/api/environment/torch` | `{variant:"gpu"|"cpu"}` | 启动切换任务 | 切换 PyTorch 变体（bootstrap） |
| `GET /admin/api/environment/install` | 无 | 补装进度 | 运行环境补装进度 |
| `POST /admin/api/environment/install` | `{target:"full"|"gateway", mode:"auto"|"gpu"|"cpu", mirror?, force?}` | 启动补装 | 一键补装/修复运行环境 |
| `GET /admin/api/environment/gpu-package` | 无 | 进度 | 离线 GPU 包进度 |
| `POST /admin/api/environment/gpu-package/check` | `{path, deep?}` | `{ok, ...checks/problems}` | 离线 GPU 包预检 |
| `POST /admin/api/environment/gpu-package` | `{path}` | 启动导入 | 离线导入 GPU 包 |
| `POST /admin/api/environment/gpu-package/cancel` | 无 | `{ok, cancelled, running}` | 取消导入 |

## B5. 本地/内网实际调用方（谁会调这些入站 API）

| 调用方 | 入口 | 调用的入站 API | 说明 |
| --- | --- | --- | --- |
| 前端 `local` 模式（`frontend/src/api/retrosyn.ts`） | 直连 `profile.baseUrl`（默认 `/local-infer`，可填 `http://127.0.0.1:8001`） | `POST /`：`action=jobs`（提交 predict/search）、`action=models/available`、`action=job`、`action=job/cancel`；连通性测试 `action=health` | 只走统一入口，不走 `/v1/*`；浏览器端 `AbortSignal.timeout(profile.timeoutMs || 60000)` |
| 主后端 `backend` 的 `inference-client.js` | `RETROSIN_INFER_URL`（默认 `http://127.0.0.1:8001`） | `POST /`（云端直连设备用，`action=infer` + `RSA-` 设备令牌）；`/v1/chem/parse|depict|descriptors`；`/v1/models`；`/v1/jobs`（POST）、`/v1/jobs/{id}`（GET）、`/v1/jobs/{id}/cancel` | 默认超时 30000ms（其中 `runDirect` 可到 120000ms，`job.submit` 30000ms，`chem` 15–20s） |
| 云端 `device.service.js#runDirect` | 反向调用设备 `baseUrl` | `POST /`（`action:"infer"`，`mode:kind`，`Authorization: Bearer RSA-...`） | 只对本人名下、`direct_enabled`、登记了 `baseUrl` 的设备 |
| 本地管理后台 `admin_ui` | 同源 `../admin/api/*` | 全部 B4 接口 + 静态资源 | `X-Admin-Token` 会话；管理页本身不调 `POST /` 做推理 |
| `dist/RetroSyn-Node` 便携包 | 同源 | 注意：其内置的是旧版 `admin_ui` 副本；实际服务加载 `model-backend/app/admin_ui` | 不要改 `dist` 里的副本 |

---

# C. 两个本地使用决策的分析

## C1. 本地使用要不要开启「手动切换模型」 API？

先澄清一个名称误区：代码里**没有**一个叫「手动切换模型 API」的开关能开放 `/v1/models/load`、`/v1/models/unload`。现状是：

1. `POST /v1/models/load`、`POST /v1/models/unload` **永远 403 `MODEL_SWITCH_DISABLED`**（`access.assert_model_operation_allowed()` 无条件抛错），与 `allow_model_switch` 配置无关。
2. `allow_model_switch` 只决定「推理请求里的 `model` 参数能否选**已启动/可懒加载**的模型（不能选未就绪的）」，默认 `True`。
3. 真正「加载/卸载模型」的入口只有管理后台 `/admin/api/models/{key}/load|unload`（走管理会话），以及 `lazy_load=True` 时入队后自动加载。

### 结论：本地自用建议 `allow_model_switch=true`（默认值，保持开启）；`/v1/models/load|unload` 保持关闭（现状）。

理由：

| 维度 | 开启 `allow_model_switch`（默认） | 关闭 |
| --- | --- | --- |
| 多模型本地实验（uspto50k / pistachio / uspto_full / forward_pistachio） | 前端/脚本可显式 `model` 选模型，配合懒加载可在一次会话里切换 | 只能用 `assigned_model`；前端「选择模型」下拉实际上失效 |
| 单机单用户（无多租户） | 无越权风险：`model` 仍被 `resolve_model` 收敛到「已安装∩可运行∩已启动或可懒加载」集合；`local_models` 白名单可进一步收窄 | 少一个自由度，收益很低 |
| 多用户/对外暴露（局域网共享） | 如果同时暴露给不可信调用方，建议把 `local_models` 收窄到指定模型，或用 `api_key_required` + Key 管理隔离；默认开启 + 白名单已足够 | 若想彻底锁死模型选择，可关闭；但更推荐用 `local_models` 白名单 + Key 权限，而不是关 `allow_model_switch` |
| 懒加载与内存 | 与 `allow_model_switch` 相互独立；`lazy_load=True` 时，即使关掉 switch，默认模型也能自动加载；但切到别的模型仍需要 switch | 不能按请求切到非默认模型 |
| 调用方兼容性 | 主后端 `device.service.js` 的直连把 `model` 放进 `params`；前端 `local` 模式的 `submitJob` 会带 `profile.model`；关闭后这些请求一旦 `model≠assigned` 会 403，需要调用方全部改传空/默认 | 调用方需保证不传 `model` |

补充建议（不改代码即可落地的本地配置组合）：

- 单机自用：`allow_model_switch=true`（默认）+ `lazy_load=true`（或 `idle_unload_s>0`）+ `preload_models` 设默认模型 + `max_resident` 按显存调（默认 3）。这样「请求切模型 → 自动加载 → 空闲卸载」闭环成立，同时 `POST /v1/models/load|unload` 依然关闭，避免外部脚本随意卸载正在被其他请求使用的模型。
- 局域网共享给不可信客户端：`allow_model_switch=true` + `local_models=[需要的模型]` + `api_key_required=true`；或 `allow_model_switch=false` 强制所有请求走 `default_model`，但需确保调用方不传 `model`。
- 不建议改代码放开 `/v1/models/load|unload`：它绕过管理会话和资源守卫，可能把正在被同行作业持有的模型卸载/驱逐，且与「模型状态变更仅限管理后台」的既有约定冲突（文档与错误提示都按这个写的）。

## C2. 本地使用是「上报排队列（异步 `action=jobs`）」好，还是「直接请求等结果（同步 `action=infer`/`/v1/predict` 等）」好？

### 结论：**默认用异步 `action=jobs`（提交后轮询 `action=job` 或 SSE `action=job/events`）；短小的 predict / 化学工具 / 元数据查询用同步即可。** 不要在生产式本地链路里用「同步长等待」的方式跑 search。

依据（全部来自代码事实）：

| 事实 | 影响 |
| --- | --- |
| 同步 `infer` 内部其实也是入队（`source="sync", wait=True`）后阻塞等待；`search` 最长等 `min(time_limit,600)+420s`（可到 **1020s**），其他 `420s`，超时返回 504 并**取消作业** | 同步等待只是把「队列等待 + 推理」都压在一个 HTTP 连接上；客户端/代理/浏览器极易在 60–120s 超时（前端 local profile 默认 `timeoutMs=60000`，主后端 `inference-client` 默认 30s），一旦断开就白算 |
| 每模型单消费者队列 `jobq-<model>`、单 GPU 串行；`predict` 高优，本地优先于社区 | 同步请求在队列后面时只是「挂着一个 TCP 连接占位」，无法取消、看不到进度；异步提交后有 `job_id` 可查进度/取消，且队列优先级规则相同 |
| 异步 `action=jobs` 返回 `{job_id,status,model,kind}`；`action=job` 查快照（`progress{phase,percent,elapsed_s}`、`logs`、`result`、`error/error_code`、`duration_ms`、`load_seconds`）；`action=job/cancel` 可取消；SSE `action=job/events` 0.4s 推送、900s 截止、`Last-Event-ID` 续传 | 天然支持进度条、取消、断线重连；本地 UI（前端 local 模式）已经用 `action=jobs` + `action=job` + `action=job/cancel` 这套 |
| 同步请求超时会**取消作业**（`job_manager.jobs.cancel`），即客户端超时不仅拿不到结果，还可能把正在算的任务杀掉 | 长任务风险高：网络抖动/客户端超时会误杀作业；异步模式下客户端断开不影响作业，除非显式 cancel |
| 同步会受 Key 并发/限流中间件（仅 `/v1/*` 前缀，600/min、并发 4）约束；统一入口 `POST /` 不过该中间件，但同步长连接同样占用一个 HTTP 请求 | 批量脚本并发跑 search 时同步方式更容易触发并发上限/超时 |
| 懒加载：异步作业入队后自动加载（`lazy_load=true`），`load_seconds` 与 `progress.phase="等待加载模型 X"` 可在快照/SSE 里看到；同步则这段时间全在 HTTP 等待里，客户端不知道在加载还是卡死 | 异步体验明显更好，可显示「正在加载模型」 |
| 本地作业优先于社区任务：本地同步/异步作业 `source` 分别是 `sync`/`api`，都优先于 `community`；执行中的社区任务会被抢占释放 | 两种方式都能抢占社区任务；异步的 `api` 同样优先 |
| 短操作：`predict` 秒级、`chem/*` 毫秒级、`models/available`/`health`/`me` 只读 | 同步更简单，直接拿结果，不用多一次轮询；且 `predict` 另有高优队列 |
| 前端 `local` 模式现状：`submitJob` 已用 `action=jobs`，`getJob` 用 `action=job`，`cancelJob` 用 `action=job/cancel`；`listInferModels`/`health` 同步；`profile.timeoutMs` 默认 60s | 前端本地模式已经是异步链路，无需改；反倒是如果有人新增「同步 search」会踩 60s 超时 |
| 主后端 `job.service.js` 调本机（官方 provider）时用 `POST /v1/jobs` 异步提交 + 轮询 `GET /v1/jobs/{id}`，超时 30000ms 提交；云端直连设备 `runDirect` 用同步 `POST /`，默认 120000ms | 主后端官方链路已是异步；设备直连因云端 `runDirect` 是「一次 HTTP 返回结果」的设计用同步，受 120s 上限约束，适合 predict/短 search，不适合长 search |

### 建议的具体做法

1. **默认异步**：本地自用/脚本/前端统一走 `POST /` `action=jobs`：
   - 提交：`{"action":"jobs","kind":"search","params":{"smiles":"...","preset":"fast","time_limit":120,...},"model":"uspto50k"}`（`model` 也可省略走默认）
   - 观察：`{"action":"job","job_id":"..."}` 每 0.5–1s 轮询；或 `{"action":"job/events","job_id":"..."}` 走 SSE（0.4s 推送，支持 `Last-Event-ID`）
   - 取消：`{"action":"job/cancel","job_id":"..."}`
   - 幂等：提交时带 `client_request_id`，重复提交返回同一作业（避免重试导致重复算）
2. **短同步**：`predict`（秒级）、`chem/parse|depict|descriptors`、`models/available`、`hardware`、`health`、`me` 直接同步调用即可；`predict` 也是队列高优。
3. **不要用同步跑长 search**：如果必须同步（例如某些只支持同步 HTTP 的客户端），把 `time_limit` 压到客户端超时以内（例如 `time_limit≤30` 且客户端超时 ≥ 60s），并意识到 504 会取消作业。更好的做法是让客户端改成异步轮询。
4. **前端 local 模式**：维持现状（`action=jobs` + 轮询 `action=job`）；若后续要做长任务进度条，可把 `action=job` 轮询换成 `action=job/events` SSE。
5. **主后端 `runDirect`（云端直连设备）**：云端侧是同步调用、超时 120s，只适合 predict/短 search；长 search 建议在云端侧改为「提交 + 轮询」或走 `job.service.js` 的异步链路，而不是放大 `runDirect.timeoutMs`。
6. **同步超时语义提示**：同步 `infer` 的 504 不只是超时，还会取消作业；如果调用方需要「超时后继续算/稍后取结果」，必须用异步 `action=jobs`（作业存活时间默认 3600s，完成前可通过 `job_id` 查询）。

---

## D. 代码层面的两个观察（供后续参考，本次不改代码）

1. **`/v1/models/load|unload` 的 `allow_model_switch` 命名有歧义**：配置项叫「允许调用方按参数选择模型」，只控制 `resolve_model` 的 `model` 参数；`load|unload` 路由虽然写在 `models.py` 并引用了 `assert_model_operation_allowed()`，但该函数无条件抛 403，与 `allow_model_switch` 无关。文档/界面说明建议写成「允许推理请求用 model 参数在可用模型间选择」，避免被误解为「能开关模型」。
2. **同步 `infer` 的超时会取消作业**（`_run_sync` 里超时后 `jobs.cancel(job.job_id)`），而异步 `action=jobs` 没有这个客户端超时问题。这与「同步等结果 vs 上报队列」的取舍直接相关，已在 C2 说明。

---

## 附：文档与代码索引

| 主题 | 代码位置 |
| --- | --- |
| 统一入口 action 分发 | `model-backend/app/api/routes/unified.py` |
| 推理参数 schema | `model-backend/app/schemas/infer.py` |
| 同步推理 / `/v1/jobs` / SSE | `model-backend/app/api/routes/jobs.py` |
| 模型访问策略 (`allow_model_switch`/`lazy_load`/`resolve_model`) | `model-backend/app/services/access.py` |
| 作业队列 (每模型单消费者/优先级/幂等) | `model-backend/app/services/job_manager.py` |
| `/v1/models/*`、`/v1/hardware` | `model-backend/app/api/routes/models.py` |
| `/v1/chem/*` | `model-backend/app/api/routes/chem.py`、`app/services/chem_toolkit.py` |
| `/v1/health` | `model-backend/app/api/routes/health.py` |
| `/admin/api/*` | `model-backend/app/api/routes/admin.py` |
| 鉴权（API Key / 设备令牌 / 管理会话） | `model-backend/app/api/deps.py`、`app/services/auth.py` |
| 限流 | `model-backend/app/services/rate_limit.py`、`app/config.py` |
| 云端同步（OAuth/账号/节点/设备） | `model-backend/app/services/cloud_sync.py` |
| 共享算力节点代理 | `model-backend/app/services/provider_agent.py` |
| 诊断/匿名存在上报 | `model-backend/app/services/diagnostics.py` |
| 地址发现 | `model-backend/app/services/endpoint_discovery.py` |
| 自更新 | `model-backend/app/services/self_update.py` |
| `/api/*` 透传代理 | `model-backend/app/main.py`（`cloud_api_proxy`） |
| 前端本地模式调用 | `frontend/src/api/retrosyn.ts`、`frontend/src/local/model-settings.ts`、`frontend/src/views/settings/SettingsModelView.vue` |
| 主后端调用模型服务 | `backend/src/app/retrosyn/services/inference-client.js`、`backend/src/app/retrosyn/services/job.service.js`、`backend/src/app/retrosyn/services/device.service.js` |
| 云端节点/设备协议 | `backend/src/api/retrosyn/v1/provider.js`、`backend/src/api/retrosyn/v1/my-devices.js`、`backend/src/app/retrosyn/services/provider.service.js` |
| 管理后台页面数据 | `model-backend/app/admin_ui/pages/*.js`、`core/*.js` |
