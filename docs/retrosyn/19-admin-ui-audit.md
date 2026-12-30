# 本地模型服务管理后台 · 全页面与按钮审计报告

> 审计对象：`E:/retrosyn/model-backend/app/admin_ui/`（v0.2.5）+ `app/api/routes/admin.py`、`app/services/provider_agent.py`、`app/services/cloud_sync.py`、`app/services/runtime_config.py`
> 审计依据：`C:\Users\22701\Desktop\nodeServers\.claude\skills\fullstack-rules`（v2.14.0，代码审查模式：调用链追踪 ≥2 层 + 企业级审查清单 + `frontend/design.md` D1–D7 + `anti-patterns.md`）
> 审计方式：静态全量阅读 + 运行时接口探测 + 样式/代码量化统计；未修改业务代码。

---

## 一、结论摘要

| 级别 | 数量 | 定义 |
| --- | --- | --- |
| P0 功能缺陷 | 8 | 功能关不掉 / 按钮无效 / 数据口径错误 / 状态不同步 |
| P1 体验与规范 | 14 | 重复入口、语义冲突、交互不便、违反开发规范 |
| P2 清理优化 | 9 | 死代码、硬编码、文案、可维护性 |

**最严重的问题（用户反馈的「共享算力关不掉」）不是单一前端开关失效，而是三层不对称**：

1. 云端绑定时向服务器 PATCH `sharedEnabled: true`，本地关闭共享或退出登录时**从不** PATCH `sharedEnabled: false`（`cloud_sync.py:333-340` vs `cloud_sync.py:440-456`、`admin.py:391-414`）。
2. 本地关闭后 `provider_agent.reload()` 只递增 `_generation` 停线程，不清 `active` 已接社区任务、不发 `/release`、不重置 `paused`、不撤销托管节点令牌（`provider_agent.py:134-167`）。
3. 「启用共享算力」与「暂停接单」两个开关并存且语义重叠，后者只改内存 `self.paused`，重启即失效；保存按钮在关闭时仍叫「保存并重连」、提示「正在重连后台…」。

---

## 二、P0 缺陷清单（按调用链定位）

### P0-1 共享算力关不掉（服务端共享开关与本地开关不对称）

**调用链**：
- 开启：`admin.js:1621-1653` `#pvSave` → `PUT /admin/api/settings` → `admin.py:391-414` `put_settings` → 后台线程 `cloud_sync.ensure_node_token()` → `cloud_sync.py:336-340` `PATCH /api/retrosyn/v1/provider-nodes/{id} {"sharedEnabled": true}`。
- 关闭：`admin.js:1625` 发送 `provider_enabled: false` → `put_settings` → `provider_agent.agent.reconnect()` → `reload()` 仅 `self.status='disabled'`。**全程无 `sharedEnabled: false`、无节点令牌清理、无 `/release`**。
- 退出登录：`cloud_sync.py:448-454` 清空 `provider_token` 并设 `provider_enabled=False`，同样**没有**关闭服务端 `sharedEnabled`。

**后果**：服务端节点仍标记为共享中，在线/派单状态与本地不一致；用户从云端后台看「共享没关掉」。

**修复要点**：在 `put_settings` 检测到 `provider_enabled: True→False`、以及 `cloud_sync.logout()` 时，统一调用 `cloud_sync.disable_node_sharing()`：对托管节点 PATCH `sharedEnabled: false`，清空托管 `node_token`/`node_id`，并对 `provider_agent.active` 中的任务发 `/release` 后清空。

### P0-2 已登录账号页无法修改云端服务器地址

`paintAccount` 已登录分支（`admin.js:1010-1059`）只渲染 `#acRefreshEp`（检查最新地址），**没有** `#acServer`、`#acSaveServer`、`#acAutoEp`；这三个按钮的绑定只存在于未登录分支（`admin.js:1062-1075`）。登录后想切换服务器必须先退出登录，而退出登录会撤销云端节点绑定并清令牌。

### P0-3 「还原为当前配置」按钮无效

`admin.js:1450-1454` `#mdReloadSettings` 只设置 `cfg.dataset.sig = ''` 后调 `loadPage(false)`；但 `loadModels` → `renderIfChanged('models', data)`（`admin.js:391-394`）在 `state.sig.models === sigOf(data)` 时直接 `return`，**根本不会调用 `paintData`/`renderModelsConfig`**。用户改了表单但未保存时点「还原」无任何反应。

### P0-4 共享页「注册上报的模型」显示的是运行时已就绪模型，不是配置项

`provider_agent.snapshot()` 的 `models` 字段来自 `self.share_models()` → `registered_models()`（`provider_agent.py:275-297`），只含 `state == 'ready'` 的模型；而 `paintProvider`（`admin.js:1556-1559`）用 `data.models` 渲染 `provider_models` 勾选框。结果：未启动的模型永远显示为未勾选，用户无法预选；已勾选但未就绪的模型也会显示为未勾选，保存后反而把配置覆盖掉。

### P0-5 共享页「今日统计」实际是进程启动累计

`admin.js:1594` 标注「今日统计」并渲染 `stats`（`provider_agent.py:76` 的 `self.stats`，进程启动至今累计）；真正的今日统计在 `data.community_today`（`admin.js:1572` 已展示一次）。同一页出现两套今日/累计口径混用，违反 D6「数字必须来自真实且口径正确的字段」。

### P0-6 共享页模型列表硬编码 3 个，与模型管理不一致

`admin.js:1535` `settingsModels = ['uspto50k','pistachio','uspto_full']`，而模型管理使用后端 `data.model_keys`（含 forward 模型）。新增模型在共享页无法配置注册。

### P0-7 保存共享配置后自动绑定可能失效（服务器地址双源冲突）

`cloud_sync.ensure_node_token()`（`cloud_sync.py:307-308`）在 `provider_server != cloud server()` 时直接返回 `server_mismatch`；但 `paintProvider` 允许手填 `provider_server` 且无任何「跟随云端地址」提示或恢复按钮。一旦手改过，云端地址自动更新后节点绑定永久失效。

### P0-8 管理令牌存 localStorage、请求无超时、异常静默吞掉

- `admin.js:7/239/253/1896` 将 `rs_admin_token` 存 `localStorage`，可被 XSS 读取（企业级清单「敏感信息」）。
- `api()`（`admin.js:166-192`）的 `fetch` 无 `AbortController` 超时；`boot()`、`refreshCloudStatus()`、`silentRefresh()`、`fallbackCopy()` 存在空 `catch`；`cloud_sync.py:487-488` 后台同步线程异常 `pass`，违反「不吞噬异常 / 超时保护 / 静默失败」清单。

---

## 三、逐菜单页与逐按钮审计

### 1. 概览 `overview`

| 按钮 / 入口 | 行为 | 问题 | 级别 |
| --- | --- | --- | --- |
| 顶栏 `#btnRefresh` | `loadPage(true)` | 与实时页 5s 自动刷新、各页「立即同步/检查最新地址」重叠 | P2 |
| 顶栏 `#topCloud` | `navigate('account')` | 文案含 `☁` emoji，违反 D3 | P1 |
| 云端横幅 `账号与同步` / `立即同步` / `登录云端账号` / `查看详情` | 跳账号页 / 同步 / 登录弹窗 | 与账号页、算力共享页同类横幅重复 3 处；`查看详情` 实为跳账号页，命名模糊 | P1 |
| 模型池行操作 `加载/取消/卸载/设为默认/重置` | 调 `/admin/api/models/{key}/*` | 与「模型管理」卡片操作完全重复，但两套代码：`bindOverviewActions` 没有 `ACT_BUSY_LABEL` 进度文案与 `renderModelsCards` 的 busy 保护，行为不一致（DRY） | P1 |
| `模型管理 →` / `用量管理 →` | 跳页 | 正常 | — |
| 统计卡 / 硬件面板 / 今日模型分布 | 只读 | 与用量统计页、模型管理页的硬件面板重复；`todayStr`（`admin.js:1111`）为死变量 | P2 |

### 2. 用量统计 `usage`

| 按钮 / 入口 | 行为 | 问题 | 级别 |
| --- | --- | --- | --- |
| 周期切换（近 1 小时 / 今日 / 7 天 / 30 天） | `loadUsage` 带 `period` | 空态文案写死「今日暂无数据」（`admin.js:1239`），选其他周期时错误 | P1 |
| `Key 管理中心 →` | 跳 `users` | 正常 | — |
| 按模型分布 / 模型明细 / 24 小时分布 / Key 使用次数 / 按调用方分布 / 按类型 / 按来源 | 只读图表 | 「Key 使用次数」「按调用方分布」「按模型分布」三处口径重叠；24h 分布在 7 天/30 天周期下的聚合口径未说明 | P1 |

### 3. 模型管理 `models`

| 按钮 / 入口 | 行为 | 问题 | 级别 |
| --- | --- | --- | --- |
| 模型卡 `加载/重试加载/取消加载/卸载/重置状态/设为默认` | `bindModelsEvents` | 与概览模型池重复；`data-act` 事件委托与概览 `data-ov-act` 两套实现 | P1 |
| 预加载 pills（全部已安装 / 不预加载 / 具体模型） | 勾选后保存 | `all`/`none` 与具体模型可同时选中，保存仅按优先级取一个（`admin.js:1460-1461`），静默忽略其它选择 | P1 |
| 默认模型下拉 / 懒加载 / 最大常驻 / 空闲卸载 / 严格内存守卫 | 保存生效 | 文案过多（D1）；`max_resident` 上限 5 但逆合成模型仅 3 个 + 独立正向进程，取值无意义 | P2 |
| 本机可调用模型白名单 / 允许调用方切换 | 保存生效 | 两个设置概念交叉，关闭切换时白名单仍显示且说明「不可切换模型时以此为准」，使用不便 | P1 |
| `保存配置` | `PUT /admin/api/settings` | 保存后 `renderModelsConfig(data, false)` 若焦点仍在配置区会跳过重绘，且 `cfg.dataset.sig` 未更新，界面可能保留旧值 | P1 |
| `还原为当前配置` | 期望重置表单 | **无效**（见 P0-3） | P0 |

### 4. 任务中心 `jobs`

| 按钮 / 入口 | 行为 | 问题 | 级别 |
| --- | --- | --- | --- |
| 状态/类型/来源下拉 + `筛选` | 更新 `state.jobsFilter` 后 `loadJobs` | `#jbApply` 无条件把 `state._jobsFiltersKey = null`，即使条件未变也整页重建筛选栏；筛选变更时 `state.sig.jobs` 未清，结果签名恰好相同则下拉选中态不刷新 | P1 |
| `取消` | `POST /jobs/{id}/cancel` | 对 `queued/running` 无二次确认 | P2 |
| `详情` | `GET /jobs/{id}` 后 `<pre>JSON.stringify(...)</pre>` | 原始 JSON 可读性差，未按字段排版 | P2 |

### 5. 账号与同步 `account`

| 按钮 / 入口 | 行为 | 问题 | 级别 |
| --- | --- | --- | --- |
| 未登录：`打开统一登录界面` | 同源 iframe `/auth/mini-login` | 正常，符合「复用通用 oauth21」要求 | — |
| 未登录：`↻ 立即检查最新地址` / `恢复自动获取` / `手动指定` | 云端地址发现 | 正常 | — |
| 已登录：`↻ 立即同步` / `开启·关闭自动同步` / `退出登录` | 云端同步 | 正常 | — |
| 已登录：`自动绑定 / 修复节点令牌` / `↻ 检查最新地址` / `前往算力共享 →` | 节点绑定 | 登录后无法手动指定或恢复自动云端地址（见 P0-2）；「自动绑定」与算力共享页 `pvSave` 功能重叠 | P0 |
| `setTimeout` 绑定事件（`admin.js:1051-1075`） | 先绑定后 `innerHTML` | 依赖 `setTimeout(0)` 的脆弱时序；若页面已切换仍会向旧节点绑事件 | P1 |

### 6. 算力共享 `provider`（用户重点反馈）

| 按钮 / 入口 | 行为 | 问题 | 级别 |
| --- | --- | --- | --- |
| `启用共享算力` 开关 | `provider_enabled` 持久化 | **关不掉**（P0-1）；关闭后服务端 `sharedEnabled` 未关、托管令牌未清、已接任务未释放 | P0 |
| `保存并重连` | `PUT /admin/api/settings` | 关闭开关时按钮名和提示「已保存，正在重连后台…」语义错误；应改为「保存配置」/ 关闭时提示「已关闭共享算力」 | P1 |
| `立即重连` | `POST /provider/reconnect` | 与「保存并重连」在保存后 1.2s 自动重连重叠，可随时手动触发，易导致重复注册 | P1 |
| `暂停接单 / 恢复接单` | `POST /provider/pause` | 只改内存 `self.paused`，重启丢失；与 `启用共享算力` 功能高度重叠，用户不知该关哪个；心跳仍上报 `paused: true`，节点仍显示在线 | P0 |
| `后台服务器地址` 输入 | `provider_server` | 与云端自动发现地址双源冲突（P0-7）；占位符 `http://1.2.3.4:3000` 是假示例地址 | P0 |
| `Provider Token` 输入 | `provider_token` | 无法区分托管 token 与手动 token，无「解绑托管令牌」按钮 | P1 |
| `注册上报的模型` pills | `provider_models` | 显示 `data.models`（已就绪模型）而非配置项，勾选语义错误（P0-4）；模型列表硬编码 3 个（P0-6） | P0 |
| `仅空闲时接单` / `社区任务并发上限` / `节点名称` | 保存生效 | 正常，但所有字段必须点「保存并重连」才生效，没有即时保存或变更提示 | P2 |
| 云端登录横幅 / 状态横幅 | 登录或跳账号页 | 与概览、账号页重复 3 处；`unsupported` 文案「后台暂未开放…404」已与生产现状不符 | P1 |
| 执行中的社区任务 / 共享连接记录 | 只读 | 正常，但关闭共享后 `active` 不清空，界面仍显示「执行中」 | P0 |
| 协议行 / 今日统计行 | 只读 | 技术协议细节直接暴露；「今日统计」口径错误（P0-5） | P0 |
| 代码层面 | `paintProvider` | `var active` 在函数内重复声明（`admin.js:1534` 数组、`1601` DOM 元素），后者覆盖前者；编辑中跳过重绘时 `root.dataset.sig` 不更新，导致重复计算与状态滞后 | P1 |

### 7. 接入指南 `access`

| 按钮 / 入口 | 行为 | 问题 | 级别 |
| --- | --- | --- | --- |
| 三步接入：`复制 Base URL` / `Key 管理 →` / `模型管理 →` | 复制或跳页 | 正常，符合「三步接入」设计 | — |
| `完整接口文档 →` / 折叠「接口速查（7 个常用端点）」 / `curl 快速示例` / 6 个 snippet 卡片 | 跳页 / 折叠 / 复制 | **与「接口文档」页大面积重复**：7 个端点 ↔ 端点总览、6 个 snippet ↔ 代码示例；`curlPredict`/`curlSearch`（`admin.js:733-740`）本地手写，与后端 `a.snippets` 的 `curl_predict`/`curl_search` 双源可能不一致；`titles` 映射在两页重复定义 | P1 |
| 折叠面板 | `<details>` | 每次 `paintZone` 数据变化重绘后折叠状态丢失 | P2 |

### 8. Key 管理 `users`

| 按钮 / 入口 | 行为 | 问题 | 级别 |
| --- | --- | --- | --- |
| `＋ 新建 API Key` / 弹窗 `取消·创建` | 创建并显示一次密钥 | 表单内「管理员角色（仅展示标记）」是无实际权限的假字段，误导用户（D6） | P1 |
| 行操作 `轮换` / `启用·停用` / `配额` / `删除` | 调 `/admin/api/users/*` | `配额`、`轮换`、`删除`、`停用` 均用原生 `confirm`/`prompt`，风格割裂（D7）；配额输入无上限与非法值提示 | P1 |
| `临时关闭（不推荐） / 开启强制 Key` | `PUT /settings` | 与「模型管理」共享同一设置表但分散两处；关闭后本机匿名调用不计入任何 Key，未在此处说明对账影响 | P1 |
| `修改管理密码` / 弹窗 `保存并重新登录` | `POST /auth/password` | 后台鉴权功能混入 Key 管理页；成功仅换本地 token，未刷新/同步其它标签页 | P1 |
| `查看用量明细 →` | 跳 `usage` | 正常 | — |

### 9. 接口文档 `docs`

| 按钮 / 入口 | 行为 | 问题 | 级别 |
| --- | --- | --- | --- |
| 7 个文档 Tab（模型清单/请求参数/返回格式/端点总览/错误码/代码示例/CLI 引擎） | `state.docsTab` 切换 | 与「接入指南」重复（见上）；`params` 与 `response` 共用 `state.docsMode`，切换会联动但无提示 | P1 |
| `复制地址` / `复制 cURL 示例` / 各 snippet `复制` | 复制 | 正常 | — |
| `Key 管理中心` / `用量管理` / `/docs` OpenAPI 链接 | 跳页或新窗口 | 正常 | — |
| 视觉容器 `.api-hero` | 只读 | 渐变头 + 三层嵌卡（`.api-hero > .api-facts > .api-fact`），违反 D2/D5 | P1 |

### 10. 运行日志 `logs`

| 按钮 / 入口 | 行为 | 问题 | 级别 |
| --- | --- | --- | --- |
| 等级筛选（全部 / INFO / WARN / ERROR） | 重新拉取 | 正常 | — |
| `清空日志` | `DELETE /admin/api/logs` | 有二次确认，正常 | — |
| 自动刷新（8s） | `silentRefresh` | 无「暂停自动刷新」开关与关键字搜索；只拉 200 条但文案称「最多保留最近 2000 条」，200 条之前无法查看 | P1 |

### 11. 运行环境 `settings`

| 按钮 / 入口 | 行为 | 问题 | 级别 |
| --- | --- | --- | --- |
| `去修改` | 跳 `models` | 页面展示全部运行时设置（含共享算力 8 项），却只跳「模型管理」，共享配置入口缺失（应同时可跳「算力共享」） | P1 |
| 环境变量表 / 运行时设置表 | 只读 | 与 Key 管理页重复显示 `RETROSIN_INFER_TOKEN` 状态；暴露服务器 `db_path` 绝对路径 | P2 |

---

## 四、功能重复矩阵

| 功能 | 出现位置 | 建议收敛 |
| --- | --- | --- |
| 模型加载/卸载/默认/重置 | 概览模型池 + 模型管理卡片 | 概览只保留只读状态与「模型管理 →」，操作仅在模型管理页 |
| 云端登录/同步横幅 | 概览 + 账号与同步 + 算力共享 | 统一一个 `cloudBannerHtml`，算力共享页只放一行状态 + 链接 |
| 接入信息 / 示例 / 端点 | 接入指南 + 接口文档 | 接入指南只留「三步配置 + 一个最小示例」，详细参数/端点/snippet 全归接口文档，删除 `curlPredict`/`curlSearch` 手写副本 |
| Key 用量口径 | 用量统计（Key 使用次数、按调用方分布、按模型分布）+ Key 管理 | 用量统计保留按模型/按 Key，删「按调用方分布」重复条；Key 管理只保留 Key 列表 |
| 共享算力开关 | 账号页「自动绑定/修复节点令牌」 + 算力共享页「保存并重连」 + 「暂停接单」 | 合并为算力共享页唯一主控；账号页只显示绑定状态与跳转 |
| 硬件面板 | 概览 + 模型管理 | 概览保留精简摘要，详细设备与推荐只在模型管理 |
| 环境变量 `RETROSIN_INFER_TOKEN` | Key 管理 + 运行环境 | 仅运行环境展示 |
| 顶栏刷新 + 自动刷新 + 页内同步按钮 | 全局 | 自动刷新保留；手动刷新与「立即同步」明确各自范围（本地状态 vs 云端快照） |

---

## 五、fullstack-rules v2.14.0 合规对照

| 规范条款 | 要求 | 现状 | 判定 |
| --- | --- | --- | --- |
| 文件大小 ≤1000 行，接近 400 行规划拆分 | 单文件一模块 | `admin.js` **2212 行**（单文件含 11 页渲染与全部事件） | ❌ 严重 |
| DRY / 功能就近共置 | 公共组件抽取 | 模型操作、snippet 标题、云端横幅、curl 示例多处复制 | ❌ |
| D1 布局自解释，不加辅助说明 | 无解释性小字/教程式提示 | `PAGE_TITLES` 副标题、各 field `.hint`、长段 banner 说明遍布 | ❌ |
| D2 无渐变、单主色 | `gradient(` 禁用 | `admin.css` **13 处 `linear-gradient`**；主色外另有蓝/紫/绿/橙/红多色填充 | ❌ |
| D3 线性图标库、禁 emoji | `lucide-vue-next` / 内联 SVG | 导航 `◎ ▤ ◈ ⚙ ⛁ ⇄ ✦ ⛨ ❖ ≡ ◫`、顶栏 `☁`、按钮 `＋ ↻ → ▸` 全为字符/emoji | ❌ |
| D4 ≤4 字号、8px 间距 | 全部走 CSS 变量 | **12 种硬编码字号**（10.5/11/11.5/12/12.5/13/13.5/14/15/16/17/25px）；`admin.js` **111 处内联 `style="..."`**，间距大量 6/9/10/14/18/22px | ❌ 严重 |
| D5 不卡片套卡片，阴影只给浮层 | 1px 描边分组 | `.card > .access-step/.stat/.api-fact/.model-card` 多层嵌套；非浮层 `box-shadow` 7 处 | ❌ |
| D6 无假数据、口径真实 | 数字来自真实字段 | 「今日统计」用了累计 `stats`；「管理员角色（仅展示标记）」为空字段；`http://1.2.3.4:3000` 假示例地址；回退硬编码 3 个模型 key | ❌ |
| D7 Linear 风格、字重 400/500 | 等宽数字、≤200ms | 字重 600/650/680/700；`.modal-card` 圆角 12px、`.gate-card` 14px 超 12px | ⚠️ |
| 错误处理：不吞噬异常、记录日志 | 所有错误捕获并记录 | `catch(e){}` 2 处 + 后台线程 `except Exception: pass`；所有 `fetch` 无超时 | ❌ |
| 敏感信息保护 | 令牌不落 localStorage | `rs_admin_token` 存 `localStorage` | ❌ |
| 公共 API 参数校验 | 入口防御性校验 | `put_settings` 静默忽略未知 key；`api()` 接受任意 path | ⚠️ |
| 入口文件规范 entry-conventions §1.3 | favicon/description/robots/color-scheme/theme-color/OG | `index.html` 仅 charset/viewport/title/stylesheet | ❌ |
| 提交后复盘 | 更新 skill | 本次为审查报告，不涉及代码提交 | — |

---

## 六、建议修复顺序（等待确认后执行）

**阶段 1 · 先修「关不掉」与功能失效（P0）**
1. `cloud_sync.py` 新增 `disable_node_sharing()`，在关闭 `provider_enabled` 和 `logout()` 时 PATCH `sharedEnabled: false`、清托管令牌与 node_id。
2. `provider_agent.py` 关闭时释放 `active` 社区任务、重置 `paused`；移除/持久化「暂停接单」合并进单一主控开关。
3. `paintProvider` 用配置字段 `provider_models` 渲染勾选框，模型列表改取 `data.model_keys`；修正「今日统计」取 `community_today`。
4. `paintAccount` 已登录分支补齐「手动指定 / 恢复自动获取」云端地址入口。
5. `#mdReloadSettings` 清 `state.sig.models` 后再加载。
6. 管理令牌改为会话存储（或 HttpOnly Cookie）+ `api()` 加超时 + 消除空 `catch`。

**阶段 2 · 去重与交互收敛（P1）**
7. 概览去掉模型操作、只留只读与跳转；接入指南与接口文档合并重复区块；统一云端横幅与 Key 用量口径。
8. 用 `confirm`/`prompt` 的地方换成统一 modal；增加日志暂停刷新与搜索；共享页服务器地址加「跟随云端地址」开关与一键恢复。

**阶段 3 · 按 fullstack-rules 重构 UI 外壳（D1–D7 + 文件拆分）**
9. 将 `admin.js` 按功能拆为 `core/` + `pages/*.js`（每文件 <1000 行，目标 ≤400 行）。
10. 建立 CSS 变量令牌：单主色、去 13 处渐变、≤4 档字号、8px 间距、去非浮层阴影、去卡片嵌套；统一线性 SVG 图标替换全部字符/emoji；消除内联 `style`。
11. 补齐 `index.html` 入口 meta（favicon/description/theme-color 等）。

> 本次仅交付审计报告，未修改业务代码。确认修复范围后按阶段执行，并在每个阶段完成后 curl / 浏览器全链路验证。

---

## 七、修复记录（v0.3.0 · 全部完成）

> 版本：`admin_ui/index.html?v=0.3.0`、`app/config.py VERSION=0.3.0`。以下 P0 / P1 / P2 已全部修复并验证。

### 阶段 1 · P0 功能缺陷（8/8）

| 编号 | 修复实现 |
| --- | --- |
| P0-1 | `cloud_sync.disable_node_sharing()`：先 `provider_agent.release_active()` 释放社区任务并发 `/release` 回队，再 PATCH `sharedEnabled: false`，最后清托管 `provider_token` / `node_token` / `node_id` 并 `reload()`；`put_settings` 检测 `provider_enabled: True→False` 与 `cloud_sync.logout()`、`discover_endpoint()`、`set_server()` 均调用该函数。 |
| P0-2 | `paintAccount` 已登录分支补齐完整云端地址编辑（立即检查 / 恢复自动 / 手动指定）；并去掉 `setTimeout(0)` 脆弱绑定，改为渲染后同步绑定。 |
| P0-3 | `#mdReloadSettings` 清 `state.sig.models` 并强制重绘配置区，还原按钮生效。 |
| P0-4 | `GET /admin/api/provider` 新增 `provider_models_config`，勾选框改取配置项而非运行时已就绪模型。 |
| P0-5 | 删除累计 `stats` 冒充的「今日统计」行，仅保留 `community_today` 口径。 |
| P0-6 | `GET /admin/api/provider` 新增 `model_keys`（含 forward 模型），共享页模型列表与模型管理一致。 |
| P0-7 | 新增 `cloud:provider_server_follow` 与 `/admin/api/cloud/server/follow`：跟随云端地址时 `provider_server` 单一来源自动同步；已登录时手填冲突地址返回 400 `SERVER_FOLLOW_CONFLICT`；`ensure_node_token` 的 mismatch 提示指向恢复跟随。 |
| P0-8 | 管理令牌改存 `sessionStorage`；`api()` 限制 `/admin/api/` 前缀并加 12s `AbortController` 超时；消除全部空 `catch` 与后台线程静默 `pass`（改为 `logging` / `console.warn`）。 |

另：移除「暂停接单」内存开关与 `/admin/api/provider/pause`，共享算力仅保留唯一主控开关，重启不再失效。

### 阶段 2 · 去重与交互收敛（P1 14/14）

- 概览模型池改为只读状态 + `模型管理 →`，模型操作只在模型管理页，`ACT_BUSY_LABEL` 与 busy 保护统一。
- `cloudLineHtml()` 统一云端状态行，概览 / 账号 / 算力共享不再重复横幅；账号页已登录分支与 hero 无重复按钮。
- 接入指南只保留三步配置 + 一个 `curl_infer` 最小示例，删除手写 curl 双源与端点速查；详细端点 / 参数 / snippet 唯一归属接口文档，`SNIPPET_TITLES` 单一映射。
- 用量统计删除「按调用方分布」重复条，空态文案随所选周期动态变化；Key 管理移除无实际权限的「管理员角色」假字段与重复接入说明，管理密码改到「运行环境」。
- 共享页按钮改为「保存配置」「刷新状态」「解绑托管令牌」，关闭提示准确；所有原生 `confirm` / `prompt` 换成统一 `confirmDialog` / `promptDialog`（配额输入带 0~1000000 校验）。
- 运行日志增加关键字搜索（后端 `list_events(q=)`）与暂停 / 继续自动刷新，修正「最多保留 2000 条 / 显示 200 条」文案。
- 预加载 pills 互斥，`allow_model_switch` 与白名单布局收敛；`put_settings` 增加未知 key、数值范围、模型 key、服务器地址入口防御性校验；`GET /admin/api/settings` 不再暴露 `db_path` 绝对路径。

### 阶段 3 · fullstack-rules 合规重构（D1–D7）

- `admin.js` 2212 行单文件删除，拆为 `core/`（api/app/state/ui/util，最大 239 行）+ `pages/`（11 个页面模块，最大 156 行），ES Module 原生加载，无构建。
- `admin.css` 令牌化：4 档字号（12/13/16/22）、字重仅 400/500、主布局 8px 间距网格、单主色、**0 处渐变**、阴影仅浮层（modal/toast/gate）、去卡片嵌套、**0 处内联 style**、**0 处内联 onclick**。
- `index.html` 补齐 favicon / description / robots / color-scheme / theme-color / OG meta；导航、顶栏与按钮全部换成内联线性 SVG 图标 sprite，无 emoji / Unicode 装饰字符。

### 验证结果

- Python 语法 + 全 16 个 ES Module 语法与导入图检查：0 错误，0 未定义调用。
- 12 个管理接口（whoami / overview / usage / models / jobs / users / access / docs / logs?q / settings / provider / cloud/status）全部 200，version=0.3.0。
- 已移除接口 `/admin/api/provider/pause`、`/admin/api/cloud/device/start` 均 404；非法配置（未知 key / 越界整数 / 非法模型 / 非 http 地址）均 400。
- 隔离数据库副本验证 `disable_node_sharing()` 与 `logout()`：均触发任务 release + PATCH `sharedEnabled: false` + 托管令牌与 node_id 清空。
- 浏览器隔离实例逐页巡检 11 个菜单页，全部正常渲染；巡检中发现并修复 `logs.js` 漏导入 `$$` 与首次无令牌时 gate 文案误报。

### v0.3.1 用户反馈追加修复

- 宽屏右侧大块空白：移除 `.content` 的 `max-width: 1440px`，1920px 视口下内容铺满可用宽度。
- 概览顶部间隙不均：4 个统计卡改为无缝 `.stats-strip`（1px 分隔线），`#ovRoot > div + div` 统一 16px 区块间距，清除横幅/卡片叠加 margin。
- 后台服务器地址不可编辑：`#pvServer` 去掉 `readonly`，手动输入自动取消「后台地址跟随云端地址」；勾选跟随则回填云端地址。
- 同源登录 CORS：本地集成的通用 oauth21 产物中 3 处硬编码 `http://103.236.82.211:5005` 改为空串（同源相对路径），全部 `/api/*` 走本地代理；`/api/v1/client-error` 返回 204 消除无意义 404；同步脚本 `scripts/localize-auth-ui.py` 防止后续同步再引入硬编码。
- 版本更新机制：新增 `/admin/api/update/check`、顶栏更新提示与 App WebView `APP_UPDATE_AVAILABLE` 契约，详见 [20-update-mechanism.md](./20-update-mechanism.md)。

### v0.3.2 登录凭据模式修复（Session 模式）

- 现象：通用 oauth21 登录成功后报「登录响应缺少 accessToken，请重试」，本地始终未登录到云端。
- 根因：生产 `nodeServers` 默认 JWT 关闭（`authJwtEnabled()=false`），`buildTokenResponse` 只下发临时 `session_token`，不下发 `accessToken`；旧实现只认 Bearer access_token。
- 修复：`core/app.js` 接收 `sessionToken` / `session_token`；`cloud_sync.adopt_tokens()` 在 Session 模式下调用框架正规端点 `POST /api/auth/v1/bind-session` 换取 `sid/sid_r/device_id` Cookie 并保存本机 SQLite，随后以 Cookie + `x-device-id` 调用 `/api/retrosyn/v1/*`（用户资料、积分、贡献、节点令牌）；退出登录改调 `POST /api/auth/v1/logout` 销毁云端会话；JWT 模式仍走原 Bearer 路径。`status()` 新增 `auth_mode` 字段便于核对。
- 验证：`/admin/api/cloud/adopt-token` 空凭据返回 401「缺少 accessToken / session_token」，无效 `session_token` 经本地代理真实调用云端 `bind-session` 返回 401「session_token 无效或已过期」，确认链路畅通；有效登录需用户在浏览器完成一次真实账号登录。

### v0.3.3 用量统计页空白与间隙修复

- 现象：用量统计页统计卡与「每日请求趋势」之间出现明显空白带；趋势区只有 1 根孤立柱子在宽画布中央，其余大片空白。
- 根因：`usage.js` 仍用 `.grid.c4` 四个独立边框统计卡（与概览页 `.stats-strip` 不一致）；`store.usage_summary()` 在 `today/hour` 周期只返回当日 1 天 `daily` 数据，导致趋势图仅 1 根柱子。
- 修复：
  - `usage.js`、`account.js`、`provider.js`、`users.js` 的 4 卡统计统一改为无缝 `.stats-strip`，与概览口径一致；`.stats-strip` 增加 16px 区块下边距（概览 `#ovRoot` 内归零避免双间距）。
  - `store.usage_summary()` 的 `daily` 始终基于近 7 日（`30d` 为近 30 日）真实记录初始化并聚合（含 0 请求日），新增 `daily_days`；`totals` 等统计口径仍严格按所选周期。
  - 趋势标题动态显示「近 N 日请求趋势」并标注当前统计周期；`barChart` 增加 0 值基线样式、柱底基线与短周期数值标签，避免孤立细柱。
- 验证：`usage_summary('today')` 返回 7 天完整趋势（12-21~12-27，其中 12-24:39 / 12-25:46 / 12-26:40），周期总量仍为 33；改动 JS/Python 语法检查 0 错误，本地后台 v0.3.3 正常响应。

### v0.3.4 唯一对外接口收敛

- 现象：接入指南显示 `http://127.0.0.1:8001`，接口文档显示 `http://127.0.0.1:8001/v1`，同一服务出现两个对外地址；文档还列出 `/v1/infer`、`/v1/predict`、`/v1/search`、`/v1/forward`、`/v1/jobs` 等多个路径。
- 修复：
  - 新增 `app/api/routes/unified.py`：**唯一对外接口 `POST /`**，所有服务通过请求体 `action` 参数选择：`infer`（默认，含 `mode` 四种推理模式）、`predict/search/feasibility/forward`、`models/available`、`models`、`hardware`、`health`、`me`、`jobs`、`job`、`job/cancel`、`job/events`（SSE）、`chem/parse|depict|descriptors|ocr`。鉴权、参数校验、作业队列与返回信封完全复用原实现。
  - `main.py` 将 `/v1/*` 与 `/admin/api/*` 设为 `include_in_schema=False`，仅保留内部兼容，不再作为对外多接口暴露。
  - `api_docs.py` / `admin.py`：接入指南与接口文档统一返回 `endpoint_url = base_url = http://127.0.0.1:8001`，所有 cURL / JS / Python 示例均改为 `POST http://127.0.0.1:8001/` + `action`；文档「端点总览」改为「统一入口」与 15 项 `action` 参数表；移除默认关闭的 `/docs OpenAPI` 死链。
  - 前端本地模式调用（`frontend/src/api/retrosyn.ts`、`frontend/src/local/model-settings.ts`）同步切到统一入口 `POST /` + `action`，并规范化 `baseUrl` 末尾斜杠。
- 验证：临时 Key 端到端验证 `models/available`、`me`、`chem/parse`、`predict` 参数错误均经 `POST /` 正常返回；`health` 与 `/v1/health` 兼容路径返回一致；接入指南与接口文档 `endpoint_url` 完全一致；前端 `tsc --noEmit` 0 错误。

### v0.3.6 便携化.App 化改造

- 目标：零 `.env` 启动、所有配置 Web 化、单文件夹拷贝运行、Bug 上报与一键更新、云端地址从固定 GitHub `endpoint.json` 自动获取。
- 配置 Web 化：`config.py` 读取优先级改为 SQLite `kv(env:<NAME>)` > env/.env > 内置默认；新增 `services/boot_config.py`（22 项启动配置，分组/校验/掩码/令牌生成，重启生效标记）与 `/admin/api/settings/boot`、`/admin/api/service/restart`；「设置」页由只读环境变量表改为分组可编辑配置面板，并展示云端自动发现地址。
- 单文件夹便携：`start.bat` / `start.sh` 启动器 + `app/launcher.py`（按 Web 配置 host/port 启动，退出码 42 自动重启），`scripts/build-portable.py` 生成排除 `.env`/`data`/`models`/`.git` 的便携包，附快速开始与便携 Python 准备说明；默认监听 `127.0.0.1`、模型目录 `ROOT/models`。
- Bug 上报：`services/diagnostics.py` 脱敏采集（令牌/密码/邮箱/本机用户目录）、限流、本地待发队列与自动重试；全局异常处理器自动上报；Web「问题反馈」支持手动上报与开关；云端新增 `retrosyn_node_report` 表、迁移与 `POST /api/retrosyn/v1/node/report`（匿名限流+二次脱敏）、`GET /api/retrosyn/v1/node/reports`（管理员只读）。
- 一键更新：`services/self_update.py` 与 `/admin/api/update/apply|status`，Web 弹窗支持下载、校验、备份、覆盖、重启与失败回滚。
- 验证：22 项配置读写与持久化、脱敏与诊断快照、全部新增 GET 接口、统一入口 `POST /`、便携包生成（264 文件，0 个 .env/sqlite3 泄露）均通过。

### v0.3.7 新设备在线环境安装 + 中文路径兼容

- 目标：新设备双击 `start.bat` / `./start.sh` 自动检查并在线安装 Python/GPU 环境，显示 Web 安装进度条，装好才开放管理界面；模型权重允许放在中文路径。
- 在线安装：`scripts/bootstrap.py`（纯标准库）检测便携 Python 与 23 项依赖、识别 NVIDIA GPU/驱动 CUDA 版本；内置 Web 进度页（`/`、`/api/status`，安装期间 `/admin` 返回 503），自动下载 python-build-standalone 3.10.15（约 35MB，四平台）、解压到 `runtime/`，按 GPU/CPU 安装 PyTorch 与模型依赖；完成校验后以退出码 42 交还 `start.bat` / `start.sh` 启动管理后台并自动跳转 `/admin`。无系统 Python 时由 `scripts/bootstrap.ps1` 完成第一步下载。
- 启动器：`start.bat`、`start.sh`、`scripts/start-model.cmd|sh` 统一走在线自检与启动链路；`app/launcher.py` 首次启动自动打开管理页；打包脚本同步更新，便携包不再要求手工准备 `runtime/`。
- 中文路径：`app/services/ascii_path.py` 实现 8.3 短路径 → NTFS junction / POSIX symlink → 同卷硬链接镜像三级 ASCII 路径兼容（无需管理员权限、零权重复制），统一 `PYTHONUTF8=1` / `PYTHONIOENCODING=utf-8`；接入 `config.py`、`model_manager.py`、`cli_search.py`、`cli_search_runner.py`、`model_worker.py`、`main.py`、`launcher.py`，子进程环境变量与命令行路径均为 ASCII 安全路径。
- Web 状态：`/admin/api/environment` 与「设置 · 本机运行环境」展示 Python、GPU、UTF-8 模式、中文路径兼容策略与模型目录实际访问路径。
- 验证：GPU 检测识别 RTX 4070 12GB；依赖检测在当前 conda 环境 0 缺失；安装页 `/` 200、`/api/status` 200、`/admin` 503；中文路径同卷硬链接镜像读写互通、子进程环境 ASCII 且 UTF-8 模式开启；v0.3.7 后台与统一入口正常，便携包 269 文件 0 密钥泄露。
