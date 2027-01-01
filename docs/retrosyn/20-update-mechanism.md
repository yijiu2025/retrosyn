# 20 · 版本更新机制（管理后台 / 未来 App 共用）

> ✅ 已落地：后端检查接口 + 管理后台提示 + App WebView 更新事件；一键自动更新与回滚已实现（v0.3.6）；
> 国内加速（多源镜像）与后台定时检查已实现。App 原生安装器待打包阶段接入。

## 设计原则

1. **地址与版本共用同一个不变入口**：固定公开 `https://yijiu2025.github.io/retrosyn-infer/endpoint.json`（模型服务仓库 `docs/public/endpoint.json` 随 GitHub Pages 文档站发布；带 raw / jsDelivr / ghproxy 回退）。换服务器或发新版都不改客户端域名。旧地址 `https://yijiu2025.github.io/retrosyn/endpoint.json` 仅作兼容镜像同步。
2. **只放公开元数据**：版本号、发布时间、更新说明、安装包地址；不含任何密钥。
3. **客户端只检查、不自动执行**：检测新版 → 提示用户 → 用户确认后下载/安装；强制更新由 `force` / `min_version` 控制。
4. **无授权换签、无自动授权**：更新流程与 OAuth 登录完全解耦。

## `endpoint.json` 的 release 段

```json
{
  "version": 1,
  "updated_at": "2026-12-27T00:52:00+08:00",
  "api_base": "http://103.236.82.211:5005",
  "oauth_base": "http://103.236.82.211:5005/api/oauth2.1",
  "admin_base": "http://103.236.82.211:5007",
  "notice": "",
  "release": {
    "version": "0.3.1",
    "min_version": "0.3.0",
    "published_at": "2026-12-27T00:52:00+08:00",
    "notes": "修复共享算力关闭、布局留白与登录同源代理",
    "download_url": "https://example.com/retrosyn-app-0.3.1.apk",
    "sha256": "",
    "size": "13.6 MB",
    "force": false,
    "channel": "stable"
  }
}
```

> `size` 为可选字段（`--release-size` 写入），用于管理后台更新页的「包大小」元信息；缺失时不显示，其余不受影响。也兼容字节数（如 `14562304`）。

发布命令（不覆盖已有 `release`；传 `--release-version` 才更新）：

```bash
python scripts/update-endpoint.py http://103.236.82.211:5005 \
  --release-version 0.3.1 --release-notes "更新说明" --release-url "https://.../app.apk" \
  --release-sha256 <sha256> --release-size 13.6MB
```

## 检查接口

`GET /admin/api/update/check?force=1`（`force=1` 跳过 5 分钟缓存）：

```json
{
  "ok": true,
  "current": "0.3.1",
  "latest": "0.3.2",
  "update_available": true,
  "force": false,
  "published_at": "...",
  "notes": "...",
  "download_url": "https://...",
  "sha256": "...",
  "size": "13.6 MB",
  "mirrors": ["https://github.com/...", "https://ghproxy.net/https://github.com/..."],
  "channel": "stable",
  "source": "https://yijiu2025.github.io/retrosyn-infer/endpoint.json",
  "offline": false
}
```

版本比较采用 `major.minor.patch` 数值元组；`force=true` 或 `current < min_version` 时 `force=true`，前端不提供「忽略此版本」。

## 管理后台表现（v0.6.4 起：醒目更新提示；v0.6.5 起：独立更新页）

发现新版本时给出 **4 处提示 + 1 次独立更新页**，任一处都可点击进入更新页：

1. **顶栏下方更新横幅**（`#updateNotice`，紧贴 `.topbar` 下方、与未登录提醒同在 `.top-sticky` 吸顶容器内，主区 < 880px 自动切单列）：蓝色渐变底 + 图标方块 + 「发现新版本 v0.3.11 / 当前 v0.3.10 / 发布时间 / 更新说明摘要」，右侧按钮 **立即更新**（打开更新页并立刻 `POST /admin/api/update/apply` 开始下载）、**查看详情**（打开更新页）、**忽略此版本**；强制更新时带红色「强制更新」标签、无关闭/忽略。摘要由 `notesSummary()` 生成：结构化更新说明（JSON）显示「新功能 7 项 · 修复 2 项 …」，避免把 JSON 原始串直接塞进横幅。
2. **顶栏高亮按钮** `#btnUpdate`：未忽略时显示红底白字「⬇ 新版 0.3.11」，点击 → `checkUpdate(true)` → 有新版打开更新页，已是最新则 toast 提示。
3. **侧栏版本角标**：`模型服务 v0.3.10 有新版本`（版本号变橙 + 红底「有新版本」胶囊，点击可打开更新页）。
4. **首次进页面自动弹出独立更新页**（同一会话一次，忽略后不再弹）。

### 独立更新页（`#updatePage` 全屏覆盖层，`core/update.js` + `admin.css`）

`showUpdatePage(info)` 渲染全屏更新页（不再使用 `openModal` 小弹窗；`showUpdateModal` 保留为别名）：

- **头部**：深色圆角 RS 图标 + 标题「RetroSyn 模型服务 vX 已就绪」（完成态「已更新」、回退态「已回退」）+ 副标题「稳定版 · yyyy-mm-dd HH:MM 发布」（无更新时「已是最新版本」）。
- **版本对比**：当前版本卡 → 箭头 → 新版本卡（`.up-ver-new` 浅蓝底蓝边高亮；强制更新转红并标「· 强制更新」）。
- **元信息行**：包大小（`size`）· 绿色「✓ 签名校验通过」（`sha256`）·「来自 GitHub / 来源域名」（`download_url`）· 离线缓存（`offline`）。
- **更新说明**（`parseNotes()` 三种解析，全部文本转义、不接受任意 HTML）：
  - JSON 结构化 `{"summary":"…","sections":[{"type":"feat|fix|perf|breaking|upgrade|compat","title":"新功能","items":[{"title":"…","text":"…"}]}]}` → 分类胶囊（带计数，点击展开并滚动到对应分节）+「展开所有/收起」+ 折叠说明卡（`vX 新版本 日期 N 项更改`；引导段落 + 分节胶囊 + 白底双列条目卡）；
  - Markdown（`##` 分节、`- /*/1.` 条目，自动按标题归类）；
  - 纯文本（现有 `notes` 形态）→ 浅灰说明卡，4 行截断 +「展开全文/收起」（未超出时按钮自动隐藏）。
- **状态区**：更新中「阶段 + 百分比 + 进度条 + 说明」；完成「已更新到 vX，重启服务后生效」；回退「已回退…」；失败/终止显示 `state.message`；强制更新与无法自动更新各有提示条。
- **固定底栏**：左「↗ 在 GitHub 上查看」（GitHub Release 地址；其他地址为「打开下载地址」）；右侧按钮随阶段切换：`立即更新`（强制时「立即更新（必须）」）/ `终止更新` + `后台进行` / `立即刷新页面` + `关闭` / `重新更新` + `回退到上一版本` + `清理残留` + `关闭`；常规态为 `立即更新` + `稍后`。
- **语义**：**「稍后」只关闭本次更新页、不写 `rs_admin_update_dismissed`**（下次进入/刷新仍会自动提示）；只有横幅的关闭/忽略才忽略该版本。「忽略此版本」写版本号后同版本不再出横幅/角标/按钮、也不自动弹更新页；**强制更新（`force=true`）无视忽略记录**，始终提示且不提供稍后/关闭（Escape 也不关）。`core/update.js` 同时向宿主发送 `APP_UPDATE_AVAILABLE` 事件（`notifyNative`）。
- **进行中同步**：进度条与阶段文案仍同时显示在横幅里（「下载更新包 · vX 22%」/「备份并替换文件 · vX 85%」），更新页关掉也不丢进度；横幅右上角 × 在更新中是「收起进度」（后台继续，顶栏按钮变蓝「正在后台更新」）。从横幅「立即更新」进入会同时打开更新页并立刻开始更新。
- 轮询：`startUpdateNotify()` 每 60s 拉 `/admin/api/update/notify`，有新版再拉 `/admin/api/update/check` → `applyInfo(info,false)` 驱动上述提示（`updating=true` 时不被轮询覆盖进度）。

## 未来 App 接入契约

App 侧两种等价方式，**推荐直接读取固定 endpoint.json**（本地网关未启动时也能检查）：

1. 启动时拉取 `endpoint.json`，用相同 `major.minor.patch` 规则比较 App 版本。
2. WebView 内嵌管理后台时，监听 `postMessage`：

```js
{ type: "APP_UPDATE_AVAILABLE", source: "retrosyn-admin", data: { current, latest, force, notes, download_url, published_at } }
```

原生层收到后：
- 弹原生升级对话框（展示 `notes`）；
- 用户确认后用 `download_url` 下载 APK/安装包，校验签名后走系统安装器（Android 需 `REQUEST_INSTALL_PACKAGES` 权限与 FileProvider）；
- `force=true` 时不允许跳过；
- 安装完成提示重启，不自动清除本地 SQLite 数据。

## 发版顺序

1. 本地模型服务 `app/config.py` `VERSION` 与 `index.html?v=` 同步递增；
2. App 版本号递增并构建安装包，上传到固定下载地址；
3. 运行 `scripts/update-endpoint.py ... --release-version ...` 发布 `release` 段：主写 `retrosyn-infer` 的 `docs/public/endpoint.json`（push main 触发 docs-pages 发布），同时同步根仓库 `endpoint.json` 兼容镜像；
4. 正式 Release 发布前与用户确认版本号（仅正式 Release 同步生产管理后台与登录前端）。

## v0.3.6 一键更新与回滚（便携节点包）

`release` 段新增可选字段 `sha256`（更新包 SHA-256 校验值）与 `size`（安装包大小，展示用）；`download_url` 存在时后台更新页/横幅提供「立即更新」：

1. `POST /admin/api/update/apply` 启动后台线程；`GET /admin/api/update/status` 轮询进度。
2. 只允许 `https` 或本机回环下载地址；下载上限 8GB；提供 `sha256` 时强制校验；zip 必须含 `app/main.py`，拒绝路径穿越。
3. 更新前完整备份 `app/`、`core/`、`guide/`、`scripts/`、`start.bat`、`start.sh`、`requirements.txt`、`README.md`、`README.zh-CN.md` 到 `data/updates/backup_<ts>/`；覆盖时跳过 `data/`、`models/`、`runtime/`、`.env`、`portable.json`。
4. 任一步失败自动从备份回滚，状态置 `failed` 并脱敏上报；成功时状态 `applied`，由启动器托管（退出码 42）自动重启，否则提示重新双击 `start.bat` / `start.sh`。

## 国内网络适配与定时检查（v0.3.8+）

### 多源端点发现（`endpoint_discovery.py`）

`ENDPOINT_URLS` 按「实时源优先、滞后 CDN 兜底」排序，任一源成功即用；上次成功的源会优先重试，减少串行耗时——但 **jsDelivr 系源不进「上次成功优先」提升名单**（`_is_lagging_source`），因为其对 `@main` 边缘缓存滞后，一旦被提升会长期压住实时源、让更新检查拿不到 `release` 段。实测顺序（2026-12-30 起）：

1. `yijiu2025.github.io/retrosyn-infer/endpoint.json`（主源，模型服务仓库 `docs/public/endpoint.json` 随 Pages 发布，实测最稳）
2. `raw.githubusercontent.com`（海外最快）
3. `fastly.jsdelivr.net` / `testingcf.jsdelivr.net` / `gcore.jsdelivr.net` / `cdn.jsdelivr.net`（**仅兜底**）
4. `ghproxy.net` / `gh-proxy.com`（raw 加速转发，可能被国内网络拦截，放最后）

陈旧判定：某源返回的配置**缺少 `release` 段**视为陈旧，先记为兜底继续试后面的源；找到带 `release` 的实时源立即采用；全部源都缺时才退回兜底（保证断网/离线时地址仍可用）。每个源追加分钟级 `?t=` 参数穿透 CDN 缓存。

### 更新包多源下载（`self_update.py`）

- `candidate_urls(url)`：原始 `download_url` 优先；若为 GitHub 资源（github.com / githubusercontent.com / objects.githubusercontent.com），自动追加国内加速镜像前缀（`ghproxy.net`、`gh-proxy.com`），逐个回退。
- 非 GitHub 地址（自有服务器）只走原始地址，不套镜像。
- 每个候选源独立下载到临时文件并做 SHA-256 校验；单源失败（超时/403/校验失败）自动换下一个，全部失败才报错。
- 国内镜像实测可用：`fastly/gcore/testingcf.jsdelivr.net`、`ghproxy.net`、`gh-proxy.com`；`ghfast.top` 实测不可达，已从镜像列表移除。

### 后台定时检查（只提示、不自动安装）

- 启动后由 `self_update.start_checker()` 拉起后台线程，每 6 小时检查一次（`CHECK_INTERVAL_S`）；检查结果写入 `check_state()` 并记录事件日志「发现新版本」。
- 新增接口 `GET /admin/api/update/notify`（不触发网络，返回最近一次定时检查结果）。
- 前端 `core/update.js` 的 `startUpdateNotify()` 每 60 秒轮询一次；发现新版即弹窗或点亮顶栏「新版 x.y.z」按钮，仍需用户点「立即更新」才下载安装。

### 发布打包（`build-portable.py` + `update-endpoint.py`）

- `build-portable.py --zip` 生成的 zip 以包根为 `app/main.py`（修复了此前带顶层目录导致 `_apply_zip` 校验失败的问题），并打印完整 `sha256` 与发布命令。
- 发布命令新增 `--release-sha256`、`--release-size` 与 `--release-min-version`：

```bash
python scripts/build-portable.py --out ../dist/RetroSyn-Node --zip
# 说明：update-endpoint.py 会同步更新 retrosyn-infer/docs/public/endpoint.json（主源）与根仓库 endpoint.json（兼容）
python scripts/update-endpoint.py http://103.236.82.211:5005 \
  --release-version 0.3.10 --release-notes "更新说明" \
  --release-url https://github.com/yijiu2025/retrosyn-infer/releases/download/v0.3.10/RetroSyn-Node-0.3.10.zip \
  --release-sha256 <完整sha256> --release-size <字节数或 13.6 MB>
```

> 完整发版/部署/回滚流程（含云端后端 webhook 与管理后台 scaffold 发布）见 [22-release-and-deploy.md](./22-release-and-deploy.md)。
