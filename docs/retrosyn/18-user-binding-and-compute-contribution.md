# 18 · 用户绑定、算力贡献记账与公网安全（2026-12-25 落地）

> ✅ 已落地。对应代码：`model-backend/app/*`、`backend/src/app/retrosyn/services/provider.service.js`、
> `backend/src/app/retrosyn/services/entitlement.service.js`、`backend/src/api/retrosyn/v1/{contribution,provider,jobs}.js`。

## 1. 设计原则

1. **模型服务只提供算力**：不积累用户文件、不保存路线/参数/图片；结果直接返回前端，或经用户显式确认后才由主后端保存。
2. **身份由主后端唯一权威**：模型侧 `users.external_uid` 与主后端 `user_user.uid` 一一对应；节点归属由 `retrosyn_provider.owner_user_id` 决定，绝不采信节点自报身份。
3. **两种部署形态并存**：
   - 内网代理为主（推荐）：公网只见主后端 `:3000`，模型侧 `:8001` 只监听 `127.0.0.1`，主后端用服务令牌代调并携带 `X-External-Uid`；
   - 合作方直连为辅：管理员签发绑定特定用户的模型侧 Key，配合 TLS 反代、IP 白名单与按 Key 限频/并发。
4. **贡献可计量、可追溯**：`retrosyn_compute_ledger` 记录「谁的节点 → 为谁 → 跑了什么 → 耗时 → 贡献分」，失败/释放不计分。

## 2. 主后端 ↔ 模型侧鉴权与用户归属

| 场景 | 凭证 | 归属方式 |
| --- | --- | --- |
| 主后端代调（默认） | `Authorization: Bearer $RETROSIN_INFER_TOKEN` + `X-External-Uid: <user.uid>` | 模型侧 `deps.resolve_user()` 识别服务令牌后按 `external_uid` 自动创建/复用用户，用量与配额记到该用户 |
| 用户直连（合作方） | `Authorization: Bearer sk-rs-...`（模型侧专属 Key） | Key 由模型侧 `users` 表绑定 `external_uid`；普通 Key 携带伪造 `X-External-Uid` 会被忽略 |
| 主后端签发用户 Key | `X-Admin-Token: $RETROSIN_ADMIN_API_TOKEN` → `POST /admin/api/users/by-external` | 传 `external_uid`、`name`、`rotate`；重复调用默认复用，返回 `reused=true, key=null` |

`/v1/me` 返回 `external_uid`，主后端可据此核对 Key 归属。管理凭据仅允许 Header，**禁止 `?token=`**。

## 3. 主后端新增接口（`/api/retrosyn/v1`）

### 3.1 用户侧（需登录）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/contribution` | 贡献总览：`credits`、`doneJobs`、`durationMs`、`providers`、`onlineProviders`、`sharedModels`、`recent`、`gate_enabled`、`gated_features`、`min_credits` |
| `POST` | `/provider-nodes` | 签发算力节点令牌 `nsk_...`（明文仅返回一次，库中只存 SHA-256）；归属 `owner_user_id = 当前用户` |
| `PATCH` | `/provider-nodes/:id` | 修改节点名称、`sharedEnabled`、`idleOnly`、`maxConcurrency` |
| `POST` | `/provider-nodes/:id/rotate` | 轮换节点令牌（旧令牌立即失效） |
| `DELETE` | `/provider-nodes/:id` | 删除自己的节点 |
| `POST` | `/model-access/key` | 用 `RETROSIN_ADMIN_API_TOKEN` 调模型侧按 `user.uid` 签发/复用个人模型 Key |
| `POST` | `/jobs/:id/save` | **显式保存**：把作业参数与结果写入主后端；未调用时结果只直返前端 |

### 3.2 算力节点协议（节点令牌鉴权，`requireLogin=false`）

与模型侧 `provider_agent.py` 出站调用一一对应：

```
POST /provider/register
POST /provider/heartbeat
POST /provider/claim
POST /provider/jobs/:id/progress
POST /provider/jobs/:id/result
POST /provider/jobs/:id/fail
POST /provider/jobs/:id/release
```

- 身份：`Authorization: Bearer nsk_...` → SHA-256 匹配 `retrosyn_provider.token_hash`。
- 未授权节点自注册一律 403；节点必须先在用户侧创建并绑定 `owner_user_id`。
- `claim` 只派发 `provider='community' AND status='queued'` 且租约过期的作业，且只匹配节点 `shared_models` 覆盖的模型；心跳超过 90 秒视为 `NODE_STALE`，`accepting_jobs=false` 时返回 `NODE_NOT_ACCEPTING`。
- **降服务器压力**：保持 Provider Pull（节点主动出站，适配 NAT，服务端零主动连接），空返回时带 `retry_after_s`（3~7 秒）+ 节点随机抖动退避；`claim` 使用 `(provider, status, lease_expires_at)` 复合索引一次查 30 条；租约超时由 `claim` 懒回收，无高频后台定时任务。
- **节点级治理**：`max_concurrency` 生效（按 `dispatching/running` 作业数限流），`daily_job_limit`（默认 200/日）与 `daily_used/daily_date` 防单节点独占与刷分；超出分别返回 `NODE_BUSY` / `NODE_DAILY_LIMIT`；连续失败/超时触发 60 秒 `cooldown_until`，成功上报后清除。
- **失败/超时重派**：`attempts` 记录派发次数，上限 `RETROSIN_PROVIDER_MAX_ATTEMPTS`（默认 3）。`fail` 在次数未耗尽时写 `failed` 账本（0 分）并把作业置回 `queued` 供其他节点接走；超过上限或租约超时回收后置 `failed` 终态。
- **防刷分抽验**：`claim` 下发 HMAC-SHA256 `task_fingerprint`（绑定节点令牌哈希 + 作业 + 租约 + 参数），`result` 必须回传匹配指纹；结果结构按 `kind` 校验（predict 需 `results`，search 需 `routes`）；耗时低于下限（predict 300ms / search 1000ms）记为 `status='suspicious'`、`credits=0` 并冷却节点；令牌超过 90 天在节点列表提示轮换。
- `progress/result/fail/release` 校验 `provider_id` 与 `lease_id`，不匹配返回 403。
- `result` 写 `retrosyn_compute_ledger(status='done', credits>0)`；`fail` 写 `status='failed', credits=0`；`release` 释放回队且不计分。

## 4. 贡献门禁

`entitlement.service.js` 默认关闭（`RETROSIN_CONTRIBUTION_GATE=false`）；公网开启后，受限功能需要用户有足够贡献分或在线共享目标模型，管理员放行。

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `RETROSIN_CONTRIBUTION_GATE` | `false` | 是否开启贡献门禁 |
| `RETROSIN_CONTRIBUTION_MIN_CREDITS` | `10` | 免模型直连所需最低贡献分 |
| `RETROSIN_PROVIDER_MAX_ATTEMPTS` | `3` | 社区任务最大派发次数（含失败/超时重派） |
| `RETROSIN_ADMIN_API_TOKEN` | 空 | 主后端服务端调用模型侧管理 API 的令牌 |
| `RETROSIN_INFER_TOKEN` | 空 | 主后端代调模型侧的服务令牌 |
| `RETROSIN_INFER_URL` | `http://127.0.0.1:8001` | 模型侧地址，仅允许 http/https |

受限功能：`forward`、`use_forward_filter`、`search_backend_cli`、`long_time_limit`、`community_dispatch`。

贡献分计算：`round((seconds / 10) * weight * 100) / 100`，`search` 权重 2，其余 1；成功才计分，失败/释放为 0。

## 5. 模型侧公网安全硬化（`:8001`，全部 Web 设置）

- 默认监听 `127.0.0.1`（Web「设置 · 监听地址 / 服务端口」），公网需置于 TLS 反代后并限来源 IP。
- `/docs`、`/openapi.json` 默认关闭（Web「设置 · 公开 OpenAPI 文档」，可动态开启，无需重启）。
- `/v1/health` 匿名仅返回 `{status, ok, service, version, protocol_version, auth_required}`；带有效 Key/管理凭据或 Web「设置 · 公开详细健康信息」开启后才显示详情。
- **不注册 CORS 中间件**：本地管理页与登录页同源（`/admin`、`/auth`、`/api` 代理），无需跨域白名单。
- 非回环永不匿名放行；`/admin/api/auth/status` 匿名不泄露 `keys_count`。
- 按 Key 限频「单 Key 每分钟上限」（默认 600/分）、并发「单 Key 并发上限」（默认 4）；SSE `/events` 不占 GPU 槽。
- OCR 由前端浏览器本地完成，模型服务不接收图片上传（multipart 直接拒绝 `BAD_CONTENT_TYPE`）。
- **匿名上报与设备码**：`POST /api/retrosyn/v1/node/presence` 允许未登录调用，只记录设备码、脱敏节点哈希、版本、平台摘要与是否提供算力，用于统计「有多少人搭建了后端在用」；`POST /api/retrosyn/v1/node/report`（异常明细与反馈）同样允许匿名上报，所有请求均携带 `X-RetroSyn-Device-Code` 与 `device_code`。设备码是每台设备首次启动生成的永久标识 `RS-XXXXXXXX-XXXXXXXX-XXXXXXXX`，Web「设置 · 问题反馈与上报」可查看/复制，开发者凭设备码检索该设备报错日志。服务端以 `(device_code + error_fingerprint)` 唯一约束保证同一设备同一错误只记录一次，并由 `retrosyn-node-report-cleanup` 每日物理清理过期上报（同时释放去重键），防止一直报错打满服务器。上述上报均不产生用户归属或积分；匿名提供算力亦不写贡献账本、不计积分。

## 6. 模型侧零用户文件积累

- `search_backend="cli"` 为常驻 worker 同进程 CLI 等价模式（`retro_star + constant`），默认不落盘，统计随 `result.stats` 返回；只有管理员在 Web「设置」开启「保留 CLI 图文件」才写 `data/cli_search/<job_id>`。
- `usage_events` 按 Web「设置 · 用量明细保留天数」（默认 30）与「用量明细最大行数」（默认 100000）滚动清理；`retention.py` 按「临时结果保留秒数」（默认 86400）清理过期 `cli_search/`。
- `retention.py` 启动即清理并每小时巡检：删除过期/超量 `cli_search/` 目录、截断 `worker-*.log` 与 `gateway.log`；`rule_cache/` 与 `state/` 属算力基础设施，与用户数据隔离。
- 主后端 `job.service.js` 默认不保存 `paramsJson` / `resultJson`，仅用于调度与直返前端；用户显式调用 `POST /jobs/:id/save` 后才落库。

## 7. 搜索预设与细粒度参数（2026-12-26）

`search_backend` 降级为兼容别名（`cli → preset=fast`，`resident → preset=balanced`），所有档位共用同一 `/v1/infer`、常驻 worker 与已加载模型：

| `preset` | 配置 |
| --- | --- |
| `fast`（默认） | `retro_star + constant + prevent_repeat_mol_in_trees=true`，等价上游 CLI |
| `balanced` | `retro_star + complexity` |
| `broad` | `bfs` |
| `verified` | `fast` + `use_forward_filter=true`（需独立正向模型） |
| `mcts`（2026-12-26） | 上游 `MolSetMCTS + MolSetGraph`：`ReactionModelProbPolicy` 复用逆向模型、`HasSolutionValueFunction` 奖励、`pucb_bound`、`bound_constant=1.0`、`ConstantNodeEvaluator(0.5)` |
| `pdvn`（2026-12-26） | 上游 `PDVN_MCTS + AndOrGraph`：可合成性/成本双价值、`c_dead=5.0`、`bound_constant=100.0`、`pucb_bound`、`ReactionModelProbPolicy` |

**MolSetGraph 路线提取适配**：`AndOrGraph` 是 AND/OR 树，`OrNode` 表示分子、`AndNode` 表示反应且自带 `reaction` 属性，路线提取只需遍历 `AndNode`；`MolSetGraph` 的每个节点是「待分解分子集合」（`MolSetNode`），一次展开从集合中挑一个产物替换成其反应物，反应挂在**有向边** `graph.edges[parent, child]["reaction"]` 上，一条路线是从 root 到叶的线性节点链。因此在 `extract_routes` 中新增 `_molset_route_steps()`，沿边顺序还原 `steps`，与现有路线结构完全兼容；`stats` 补 `molset_nodes` 与 `graph_type`。

显式参数优先于预设，已暴露：`limit_iterations`、`limit_graph_nodes`、`stop_on_first_solution`、`expand_purchasable_target`、`prevent_repeat_mol_in_trees`、`canonicalize_inventory`（兼容开关，本服务库存比对始终 canonical）、`remove_stereo_from_targets`、`and_node_cost_fn_class`（`ReactionModelLogProbCost` / `ConstantNodeEvaluator`），以及 MCTS 的 `mcts_bound_constant`/`mcts_bound_function`/`mcts_min_num_visit_to_expand`/`mcts_reward_function_class`/`mcts_policy_class`/`mcts_value_constant`、PDVN 的 `pdvn_c_dead`/`pdvn_bound_constant`/`pdvn_bound_function`/`pdvn_value_syn_constant`/`pdvn_value_cost_constant`/`pdvn_and_cost_constant`。两者均复用逆向模型作策略，无需额外 PDVN 策略权重；MCTS/PDVN 固定关闭正向过滤与复杂度启发式。`use_gpu`、`num_top_results`、`reaction_model_use_cache` 属模型加载期固化参数，暂不逐请求暴露。前端搜索面板提供 6 个预设卡片 + 高级参数折叠区（含 MCTS/PDVN 专属超参）+ 「保存本次结果到云端」勾选框。

修复：`job_manager.submit()` 不再注入 `algorithm="retro_star"` 默认值，避免覆盖 `broad`/`mcts`/`pdvn` 预设。

## 8. 联调验收记录（2026-12-25）

- `register` / `heartbeat` / `claim` / `progress` / `result` 全链路 200；账本写入 `owner_user_id=4, consumer_user_id=5, model=pistachio, credits=0.10, status=done`；`contribution()` 返回 `credits=0.1, doneJobs=1, sharedModels=["pistachio"]`。
- 错误 `lease_id` 上报返回 403；`fail` 写入 `status=failed, credits=0.00`；`release` 把作业释放回 `queued` 且 lease 清空。
- 修复 MySQL JSON 列读出为字符串导致 `modelsJson` 被按字符索引写坏的问题（新增 `parseJson()` 兼容历史坏数据，统一 `model().update()` 写对象）。
- 联调临时数据（测试节点、社区作业、账本、模型侧 `test-uid-*` 用户）已清理。

## 9. MCTS / PDVN 验收记录（2026-12-26）

- `preset=mcts`：`graph_type=MolSetGraph`，`algorithm=mcts`，`molset_nodes=101`，成功提取 2 条路线（各 1 步，概率 0.947 / 0.008）；自定义 `mcts_bound_function=uct_bound`、`mcts_bound_constant=2.0`、`mcts_value_constant=0.25` 生效（`molset_nodes=476`，`rxn_model_calls_used=5`）。
- `preset=pdvn`：`graph_type=AndOrGraph`，`algorithm=pdvn`，`or_nodes=154 / and_nodes=100`，成功提取 2 条路线；自定义 `pdvn_c_dead=8.0`、`pdvn_bound_constant=50.0` 生效。
- 回归：`preset=broad` 正确切 `bfs`（此前被 `submit` 注入的默认 `algorithm=retro_star` 覆盖，已修复）；`preset=fast` 不变，均为 200 且零落盘。
- 前端 `vue-tsc -b && vite build` 通过；后台接口文档预设表与参数来源对照表已同步。

## 10. 设备节点身份固定与管理看板只展示在线节点（2026-12-31，v0.3.15 / CoreFlow v3.0.7）

**问题**：管理后台曾出现同一台本机设备对应多个 `prv_*` 节点（如托管在线 `prv_a5795da7a4114db2` + 匿名离线 `prv_9cbe6b88fc144228`）。根因是云端 `Provider.publicId` 每次 `providerModel.create()` 随机生成，且匿名令牌、`/provider-nodes`、`provider/register` 三条路径各自新建节点行；模型服务侧 `_clear_session()` / `disable_node_sharing()` 会删除 `node_id`，`logout()` 在共享时还会换发匿名令牌（`ensure_anonymous_node_token()`），`adopt_tokens()` 的 `ensure_node_token(force=True)` 也走 `POST /provider-nodes` 新建，导致同一台设备反复产生随机 `prv_*`。

**云端后端（`5c9fbb5`）**：
- 以永久设备码 `X-RetroSyn-Device-Code`（`RS-XXXX-XXXX-XXXX` / 32 位十六进制）作为云端唯一设备身份（`retrosyn_provider.device_code`）。新增 `services/device-identity.service.js` 统一查找：同设备码优先已有托管行，其次匿名行。
- `POST /node/anonymous-token`：先按设备码查已有行（优先托管行），复用并轮换 `tokenHash`（`anonymous` 保持原值）；无行才新建匿名行，返回 `public_id`。
- `POST /provider-nodes`（登录签发节点）：先按设备码查已有行；本人托管行直接复用；其他账号返回 `forbidden`；同设备码匿名行**原地升级**为托管行（`ownerUserId=userId, anonymous=false`，**`publicId` 不变**）；并软删同设备码历史重复匿名行。
- `POST /my-devices/register`（模型服务登录时自动登记本机设备）：同上，按设备码复用/原地升级/跨账号拒绝，并清理重复匿名行。
- `provider/register` 协议：`tokenHash` 未命中时按 `payload.device_code` 查已有行复用（优先托管行），避免节点协议首次注册再建重复行。
- 管理总览 `GET /api/admin/v1/retrosyn/overview`：`providers` 只返回在线节点（`last_heartbeat_at` 90 秒窗口内），`providersTotal = providersOnline = 在线节点数`；新增 `providersOffline`（不展示的离线数）与 `providersAnonymous`（在线节点中匿名数）；`modelsReported` 仅统计在线节点；节点项补 `anonymous` / `deviceCode`。

**模型服务（v0.3.15 `68c6d3b`）**：
- `node_id` 成为永久设备身份：`_clear_session()` 与 `disable_node_sharing()` 不再删除 `node_id`（只清令牌与登录凭据）；`logout()` 不再换发匿名令牌。
- `ensure_node_token()` 优先走 `/my-devices/register`（设备登记），失败才回退 `POST /provider-nodes`（payload 带 `device_code`）。
- 匿名共享时 `ensure_anonymous_node_token()` 把服务端返回的 `public_id` 写入 `node_id`；登录登记复用同一节点时 `_enable_shared_on_server()` 重新置 `sharedEnabled=true`。
- 修复 `sync_now()` 对 `my_devices` 字段的解析与快照赋值（此前恒为空数组）。

**管理面板（CoreFlow v3.0.7 `f1fdedf2`）**：
- `Console.vue` 节点区改「在线模型服务器」：只渲染 `onlineProviders`（后端已过滤 + 前端兜底），离线设备只显示数量提示不展示；匿名在线节点带「匿名」标签；卡片「在线节点」为单值 + 离线数副标题。
- 全屏展示：`Teleport to="body" :disabled="!fullscreen"` + `.rs-console--full { position: fixed; inset: 0; z-index: 1500; overflow-y: auto }`，头部「全屏展示/退出全屏」按钮，支持 Esc 退出。

**线上清理**：已对历史重复匿名行 `id=6`（`prv_9cbe6b88fc144228`）执行软删（`deleted_at=NOW(), delete_version=id`），活跃节点仅剩托管在线行 `id=3`（`prv_a5795da7a4114db2`，`device_code=RS-26C9-1818-7F78`）。
