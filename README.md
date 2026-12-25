# BiliFeed · 本地 B 站高效浏览与硬核探索工具

> 一个基于 Flask 的个人本地 B 站浏览工作台：去广告、后台双缓冲秒切、键盘流操控、AI / 逆向 / 计算机「破茧」专题探索、B 站官方 AI 视频摘要速览、封面雪碧图预览、扫码登录与 Cookie 自动续期、跨浏览器本地持久化，以及局域网免坐标手机遥控器。

---

## 1. 目录结构与模块分工

| 文件 / 目录 | 职责说明 |
| :--- | :--- |
| [blibili_by_ai_newer.py](blibili_by_ai_newer.py) | Flask 主入口与 REST / SSE 路由层；启用 `TEMPLATES_AUTO_RELOAD` 与 `?v=` 防缓存；启动时自动迁移旧版个人数据至 `private/`，并拉起首屏预加载与 12 小时 Cookie 自动续期守护线程。 |
| [app_paths.py](app_paths.py) | 个人隐私数据路径集中管理模块：默认将敏感文件统一放在 `private/`（可通过环境变量 `BILIFEED_DATA_DIR` 自定义目录），并在启动时安全迁移根目录的旧版个人文件。 |
| [bili_client.py](bili_client.py) | B 站 Web API 客户端：`requests.Session` 连接池、现代 Chrome 请求头、`/spi` 自动补齐 `buvid3`/`buvid4`、WBI 签名与 2 小时密钥缓存、动态递增 `fresh_idx`/`brush`、广告过滤、扫码登录、官方 4 步 RSA-OAEP Cookie 自动续期，以及关注动态 / 热门 / 官方稍后再看 / WBI 搜索 / AI 摘要 / 雪碧图（含 LRU 缓存）。 |
| [feed_manager.py](feed_manager.py) | 线程安全（`threading.Condition`）的首页推荐批次管理器：启动极速预热 + 后台安全速率备货、0ms 切换下一批、最多保留 12 批历史栈、600 条跨批 `bvid` 去重池、`wait=1` 首屏短长轮询与 `on_initial_ready` 就绪回调。 |
| [discovery.py](discovery.py) | 「破茧·硬核」探索引擎（`DiscoveryEngine`）：覆盖 **AI/大模型**、**逆向/安全**、**计算机/系统** 3 大领域共 30 个细分专题词库，过滤营销/卖课垃圾词与过短视频，基于贝叶斯平滑收藏率 + 深度时长 + 信号词 + 新鲜度综合打分，每 UP 单批最多 2 条并按专题交错排布，维护 800 条去重池。 |
| [user_store.py](user_store.py) | 线程安全的本地 JSON 持久化（`private/user_data.json`）：跨浏览器及局域网设备共享已看记录（上限 2000）、本地稍后再看（上限 300）、屏蔽关键词、屏蔽 UP 主、最小时长豁免标签，以及界面偏好（主题 / 密度 / 点击模式 / 雪碧图 / 最小时长开关与阈值）。 |
| [remote_hub.py](remote_hub.py) | 基于 SSE（Server-Sent Events）的局域网免坐标手机遥控中心：向桌面端推送遥控指令与 `feed_ready` 首屏就绪事件，向手机端实时镜像桌面端当前选中卡片与连接状态。 |
| [qr_svg.py](qr_svg.py) | 零第三方依赖的纯 Python ISO/IEC 18004 QR Code（纠错等级 M）SVG 生成器，同时服务于 B 站扫码登录与手机遥控器扫码。 |
| [Templates/index.html](Templates/index.html)<br>[static/css/app.css](static/css/app.css)<br>[static/js/app.js](static/js/app.js) | 桌面端单页交互前端：多频道切换、实时筛选与排序、自定义最小时长与豁免标签、骨架屏与 120ms 入场动效、键盘网格导航、站内弹窗播放器、AI 摘要弹窗、账号管理与本地稍后再看抽屉。 |
| [Templates/remote.html](Templates/remote.html) | 手机端免坐标遥控页面（移动端深色触控 UI、防误缩放、振动反馈、实时展示电脑当前聚焦视频）。 |
| [start_bilifeed.bat](start_bilifeed.bat) | Windows 一键启动批处理（纯 ASCII + CRLF 编码、防重复启动、约 1.8 秒后自动打开默认浏览器）。 |
| [private/](private/README.md) | **专门存放个人隐私与运行时数据的目录**（已通过 `.gitignore` 忽略，仅保留说明文件）：包含 `cookie.txt`、`auth_state.json`、`user_data.json`。 |

---

## 2. 核心技术机制

1. **WBI 签名与反风控请求层**
   - 自动通过 `/x/frontend/finger/spi` 补齐 `buvid3` / `buvid4` 设备标识，配合完整 Chrome 请求头与连接池复用。
   - 按官方规则对参数排序并过滤 `!'()*`，使用 `%20` 编码空格后计算 `w_rid`；WBI 密钥内存缓存 2 小时，遇到 `-403` / `-352` 自动强制刷新并重试一次。
   - 推荐流请求每次动态递增 `fresh_idx`、`fresh_idx_1h`、`brush`、`fetch_row`，避免参数写死导致重复结果。

2. **首屏三层自动兜底 + 后台双缓冲预加载**
   - **启动极速预热 + 后台安全备货**：服务启动时立即用较短间隔抓取首屏；展示后后台自动按安全间隔预抓下一批，用户按下 `Alt + M` 可在几毫秒内完成切换。
   - **首屏自动显示三层保障**：前端首次请求 `GET /api/feed/current?wait=1`（后端通过 `Condition.wait()` 零 CPU 占用等待最多 4 秒，抓完立刻返回且日常切换不再触发） + 后端初始化完成时通过 SSE 推送 `feed_ready` + 前端连接重试与状态轮询自愈（`has_current && !state.rcmdBatch`）。

3. **扫码登录与官方 4 步 RSA-OAEP Cookie 自动续期**
   - 使用内嵌二维码扫码登录建立独立 Web 会话（不与日常浏览器相互挤掉线），并持久化保存 `refresh_token` 到 `private/auth_state.json`。
   - 启动时与每 12 小时自动调用 `/x/passport-login/web/cookie/info` 检测（12 小时内节流不重复请求）；仅当 B 站要求续期时，自动执行 `RSA-OAEP(SHA-256)` 加密生成 `correspondPath` → 获取 `refresh_csrf` → 调用 `/cookie/refresh` 换新 Cookie 与新 `refresh_token` 并原子落盘 → 调用 `/confirm/refresh` 作废旧会话。

4. **本地隐私隔离与 Git 安全**
   - 所有个人凭证与浏览偏好（`private/cookie.txt`、`private/auth_state.json`、`private/user_data.json`）均集中在 `private/` 目录下，根目录的 [.gitignore](.gitignore) 已默认忽略 `private/*`（仅保留 `private/README.md`）以及历史根目录敏感文件，防止提交到 GitHub 时泄露个人登录态。
   - 后端认证状态接口会对 `SESSDATA`、`refresh_token` 等敏感字段脱敏，绝不向前端响应体输出明文凭证。
   - 手机遥控打开电脑浏览器接口 `/api/remote/open-bili` 严格正则校验 BV 号格式（`^BV[0-9A-Za-z]{6,20}$`），只允许打开标准 B 站视频地址。

---

## 3. 后端 API 路由速览

| 分类 | 方法与路径 | 说明 |
| :--- | :--- | :--- |
| **页面** | `GET /` | 渲染桌面端主界面（带 `?v=` 静态资源防缓存） |
| | `GET /remote` | 渲染手机端免坐标遥控界面 |
| **推荐批次** | `GET /api/status` | 获取初始化、后台备货、历史进度及登录态摘要 |
| | `GET /api/feed/current` | 获取当前推荐批次（支持 `?wait=1` 首屏等待） |
| | `POST /api/feed/next` | 切换到下一批（预备池就绪时瞬时返回） |
| | `POST /api/feed/prev` | 返回上一批历史（最多 12 批） |
| | `POST /api/feed/preload` | 手动触发或重试首屏/后台备货 |
| | `POST /api/settings` | 调整每批抓取页数（1~6 页）或重置后端去重池 |
| **多频道与破茧** | `GET /api/channel/discovery` | 「破茧·硬核」探索（支持 `track` / `days` / `sort` / `q` / `min_duration` / `page`） |
| | `POST /api/channel/discovery/reset` | 重置破茧探索去重池 |
| | `GET /api/channel/discovery/meta` | 获取硬核领域专题元数据 |
| | `GET /api/channel/following` | 获取已关注 UP 主视频动态（支持 `offset` 翻页） |
| | `GET /api/channel/popular` | 获取综合热门视频（支持 `pn` / `ps` 分页） |
| | `GET /api/channel/toview` | 获取账号官方「稍后再看」列表 |
| **视频增强** | `GET /api/video/summary` | 获取官方 AI 视频摘要、章节要点、完整统计与简介（LRU 缓存） |
| | `GET /api/video/videoshot` | 获取封面预览雪碧图网格与时间戳索引（LRU 缓存） |
| **账号与续期** | `GET /api/auth/status` | 获取登录与自动续期状态（`?live=1` 实时向 `/nav` 校验） |
| | `POST /api/auth/cookie` | 手动保存 Cookie 字符串（可选附带 `refresh_token`） |
| | `POST /api/auth/refresh-check` | 手动检查并执行 Cookie 自动续期 |
| | `POST /api/auth/qr/generate` | 生成 B 站登录二维码（SVG）与 `qrcode_key` |
| | `GET /api/auth/qr/poll` | 轮询扫码状态并在成功后自动落盘登录凭证 |
| **稍后再看与同步** | `POST /api/watch-later/sync` | 同步视频到 B 站官方「稍后再看」 |
| | `POST /api/watch-later/remove` | 从 B 站官方「稍后再看」移除视频 |
| | `GET / POST /api/user-data` | 读取 / 保存跨浏览器本地数据（`private/user_data.json`） |
| **手机遥控** | `GET /api/remote/info` | 获取局域网 `/remote` 地址、二维码 SVG 及当前状态 |
| | `GET /api/remote/stream` | 桌面端 / 手机端 SSE 实时事件流（`?role=desktop\|remote`） |
| | `POST /api/remote/command` | 手机端发送遥控指令（白名单校验） |
| | `POST /api/remote/state` | 桌面端同步当前选中视频与弹窗状态 |
| | `POST /api/remote/open-bili` | 由服务端调起电脑默认浏览器打开指定 `bvid` 视频 |

---

## 4. 运行环境与启动方式

- **依赖环境**：Python 3.x，核心依赖 `flask`、`requests`；Cookie 自动续期依赖 `cryptography`（或 `pycryptodome`）。
- **一键启动（推荐）**：直接双击项目根目录的 [start_bilifeed.bat](start_bilifeed.bat)，会自动检测是否已运行并打开 `http://127.0.0.1:5000`。
- **命令行启动**：
  ```powershell
  python blibili_by_ai_newer.py
  ```
- **可选环境变量**：
  - `BILIFEED_DATA_DIR`：自定义个人隐私数据存放目录（默认是项目下的 `private/`）
  - `HOST`：监听地址（默认 `0.0.0.0`，支持局域网手机访问）
  - `PORT`：监听端口（默认 `5000`）
  - `FLASK_DEBUG`：设为 `1` 时开启 Flask Debug 模式（默认 `0`）
