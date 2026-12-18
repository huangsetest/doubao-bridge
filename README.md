# 浏览器桥接生图服务 (Browser Bridge)

把「已登录网页的浏览器」包装成 OpenAI 兼容接口，
**同时提供生图、视频和聊天三种能力**，供 Toonflow 等客户端调用。

核心思路：不消耗任何 API 额度，靠驱动你已经登录的网页版 AI 来出图/出视频。
代价是首次需要手动在浏览器里登录一次（登录态会被浏览器记住）。

> 早期只接了豆包，所以旧代码里到处是 `doubao` 字样（环境变量 `DOUBAO_*`、路径 `C:\doubao-bridge`）。
> 这些**全部保持兼容未改**，避免破坏已有配置；新用户看 README 即可，无需关心内部命名。

把「已登录豆包的 Chrome（bsk 扩展实例 `e599e111`）」包装成 OpenAI 兼容接口，
**同时提供生图和聊天两种能力**，供 Toonflow 等客户端调用。
不消耗豆包 API 额度，出图约 2K（右下角带「豆包 AI 生成」水印）。

## 快速开始（下载 exe 的用户）

**下载 3 个文件，全部搞定。** 全部在
[Releases](https://github.com/huangsetest/doubao-bridge/releases/latest) 里：

| 文件 | 作用 | 大小 |
|---|---|---|
| `toonflow-2.1.0-Setup.exe` | Toonflow 本体（官方安装包镜像） | 43.7 MB |
| `BrowserBridge.exe` | 浏览器桥接生图服务（面板 + 服务） | 28.9 MB |
| `ToonflowPatcher.exe` | 一键把桥接接入 Toonflow | 10.5 MB |

1. **装 Toonflow**：双击 `toonflow-2.1.0-Setup.exe`，默认路径即可。
2. **把两个 bridge 文件放进同一个文件夹**（例如 `D:\browser-bridge\`）。
   > exe 名可以随意改，程序不依赖文件名。
3. **双击 `BrowserBridge.exe`**，面板里点「启动服务」。
   首次会自动拉起浏览器调试实例，**在浏览器里登录一次豆包/千问/元宝等**（登录态会记住）。
4. **双击 `ToonflowPatcher.exe`**，它会自动找到 Toonflow 并写入配置（原配置自动备份）。
   想先预览会改什么，命令行加 `--dry-run`。
5. **重启 Toonflow**，节点里就能选到「浏览器桥接生图服务」了。

> LLM（大模型对话）需要你自己的 API，在 Toonflow 界面里手动添加即可；
> 本服务只管生图/出视频，不需要任何 API key。

> Toonflow 安装包是 [HBAI-Ltd/Toonflow-app](https://github.com/HBAI-Ltd/Toonflow-app) v2.1.0
> 官方发布版的原样镜像（MIT 协议）。sha256 `d5967e4e...c1e9f1`，与官方 `digest` 一致。
> 需要 ARM64 / macOS / Linux / Android 版本请去[官方 Releases](https://github.com/HBAI-Ltd/Toonflow-app/releases/latest)。

---

## 八个生图引擎（前六条自动降级，后三条需显式指定）

| 顺序 | 引擎 | 通道 | 说明 |
|---|---|---|---|
| 1 | 豆包 `doubao-image` | bsk 扩展（`DOUBAO_BSK_INSTANCE`，默认 `e599e111`） | 2K，右下角有「豆包 AI 生成」水印 |
| 2 | 千问 `qianwen-image` | bsk 扩展 + 上传参考图（或 CDP） | 支持参考图，最能保一致性 |
| 3 | 通义万相 `wan-image` | **夸克 CDP** 驱动 `create.wan.video` | Wan2.7 Pro，2K 无水印（9:16=1530×2720）；2 积分出 4 张 |
| — | RunningHub `runow-image` | **夸克 CDP** 驱动 `runninghub.cn/runow` | 全能图片2.0-低价版，2K JPG 1536×2752（左上角淡「AI生成」）；新额度内免费，之后 1K/2K **19 积分/张**、4K 30，**不进自动链路** |
| 5 | 混元 `hunyuan-image` | **夸克 CDP（9336 等）** 驱动元宝网页版 | Hy Image3.5，1792×1344 / 1152×2048 PNG，无水印 |
| 6 | 即梦 `jimeng-image` | 夸克 CDP 驱动 `jimeng.jianying.com` | Seedream 2K 原图，无水印；2K≈8 分/张 |
| 7 | 百度文心 `baidu-image` | 夸克 CDP 驱动 `wenxin.baidu.com` | 864px，右下角「百度AI」水印 |
| — | wan27ai `wan27-image` | 夸克 CDP 驱动 `wan27ai.org` | **第三方付费站**，唯一支持 9 张参考图；免费额度 10 < 最低消耗 20，**不进自动链路** |
| — | RunningHub国际站 `rhai-image` | **夸克 CDP** 驱动 `runninghub.ai/runow` | 默认 `Nano Banana2-Low-Cost`（2026-12-03 全量扫描的**免费档**），2K 9:16 出 1536×2752 JPG；次便宜 `Nano Banana2-Lite-Low-Cost` 6.8 积分，最贵 Kling 4.0 Long Image 522.92；**不进自动链路** |

`model` 传 `auto-image`/`auto` 时按 豆包 → 千问 → 万相 → 混元 → 即梦 → 百度 依次尝试
（两个 RunningHub 和 wan27ai 都不在里面，避免自动扣费）；
命中 `额度/积分/次数/上限…` 或 `风控/违规/不合规…` 时，**先把提示词合规化重试一次**，
仍失败才换下一个引擎。想看当前引擎可用性：

```bash
curl http://127.0.0.1:8095/v1/engines
# {"order":["doubao","qianwen","wan","hunyuan","jimeng","baidu"],
#  "runow":{"cdp":true,"tab":true,"logged_in":true,"model":"全能图片2.0-低价版","cost":["19积分"]}}
```

### RunningHub Runow 通道要点

1. 夸克里登录 `runninghub.cn`，停在 `/runow/home?mode=image`（或任意 `/runow/<projectId>?view=chat`）；
2. 模型选 **`全能图片2.0-低价版`**（这是最便宜的一档；「官方版」要 49 分起）；
3. **计费**：新额度没用完时是 `免费`（实测前 3~4 张 `free:true`），用完后
   1K/2K **19 积分/张**、4K 30 积分，从账户余额扣 —— 驱动会把当前单价打到日志里；
4. 单张 35~40 秒，一次提交出 **1 张**，桥接按 `n` 循环提交；
5. ⚠️ **标签页必须保持前台**：页面后台会被 Chrome 节流，进度计时卡死，
   驱动每次都会 `Page.bringToFront` + `FocusEmulation` 自愈。

### 万相通道要点

1. 夸克里登录 `create.wan.video`，页面停在 `/generate/image/generate?model=wan2.7-pro`；
2. 积分靠右上角「Check in」每日领 **6 分**（1 天有效），**积分为 0 时提交按钮被禁用**，
   桥接会在提交前自动试着签到一次；
3. 一次提交固定出 **4 张**、扣 **2 积分**，桥接按 `n` 截取；
4. 结果图 `cdn.wanxai.com/...?x-oss-process=...` **去掉 query 才是原图**（带 query 是 500px 缩略）；
5. 输入框是 Slate，且**初始未挂载**：必须对占位区派发真实鼠标事件（`Input.dispatchMouseEvent`），
   JS `.click()` 无效。

### wan27ai.org（第三方，需充值，不进自动链路）

`model` 传 `wan27-image` 才会走它；`auto` 链路永远不碰，避免白等。

- 站点不需要登录，但**按 IP 给额度**：匿名每天 10 credits，而 1K 一张就要 **20**
  → 免费额度连一张都出不了，实测点生成弹 `Insufficient credits. Please top up to keep creating.`
- 计费：1K=20 / 2K=30 / 4K=40 credits，充值约 $1/100 credits（≈¥1.4/张 1K）。
- 唯一好处：**参考图最多 9 张**（`mode: multiReference`），其它通道最多 3 张或完全不支持。
- 驱动提交前会比对 `Remaining / Cost`，不够直接报错（~2 秒），不会卡到超时。

### 混元通道为什么走 CDP 而不是扩展

夸克里的 bsk 扩展会被回收/协议版本 mismatch，而夸克支持 `--remote-debugging-port`。
所以混元通道用 `quark_cdp.py`（裸 WebSocket 说 CDP 协议）直连夸克：

1. 先双击 **`启动夸克-调试模式.cmd`**（内部 `--remote-debugging-port=9336`）；
2. 夸克里登录 `yuanbao.tencent.com`；
3. 桥接会自己找 9336/9335/9334/9333 中可用的端口，复用已登录的元宝标签页。

⚠️ 夸克**必须用双击 .cmd / 快捷方式**启动。如果在自动化会话里 `Start-Process` 派生，
进程会随宿主 Job Object 一起被回收 —— 表现就是"夸克开 30 秒自己没了"。

## 组件

| 文件 | 作用 |
|---|---|
| `bridge.py` | 桥接服务主体（Python 标准库，无第三方依赖） |
| `wan_driver.py` | 通义万相（create.wan.video）生图驱动，CDP 直连 |
| `runow_driver.py` | RunningHub Runow（免费全能图片）生图驱动，CDP 直连 |
| `rhai_driver.py` | RunningHub 国际站 Runow（runninghub.ai，Nano Banana2 免费档）生图驱动，CDP 直连 |
| `wan27_driver.py` | wan27ai.org 第三方 Wan 2.7 驱动（付费，支持 9 张参考图） |
| `hunyuan_driver.py` | 元宝（混元）生图驱动，CDP 直连 |
| `jimeng_driver.py` | 即梦生图驱动，CDP 直连 |
| `baidu_driver.py` | 百度文心生图驱动，CDP 直连 |
| `vidu_driver.py` | Vidu 文生图 / 图生视频驱动，CDP 直连 |
| `libtv_driver.py` | LibTV 对话创作生图 / 生视频驱动，CDP 直连 |
| `elevenlabs_driver.py` | ElevenLabs 语音合成驱动（网页登录态取 token + 官方 REST 出 mp3） |
| `qianwen_driver.py` | 千问 AI Studio（create.qianwen.com）图生视频驱动，免费模型 HappyHorse 1.1 |
| `storyboard.py` | 文案 → 分镜视频全流程脚本（health/character/scene/split/video/all） |
| `mcp_server.py` | **MCP server**：把上面能力暴露成 8 个工具，供任意 MCP 客户端跨会话调用 |
| `mcp_smoke.py` / `mcp_test_video.py` / `test_fallback.py` | MCP 与回退链路的自测脚本 |
| `quark_cdp.py` | 极简 CDP 客户端 + 端口自动发现 |
| `_make_providers.py` | 生成 Toonflow 的 `data/providers/*.ts` 适配器（万相/RunningHub/即梦/百度/元宝/wan27） |
| `启动夸克-调试模式.cmd` | 带 9336 调试端口启动夸克 |
| `start-bridge.cmd` | 手动启动桥接（已复制一份到「启动」文件夹，开机自启） |
| `images/` | 生成的 PNG 落盘目录，通过 `http://127.0.0.1:8095/files/<name>.png` 对外提供 |
| `hy_test.py` | 单独跑一次混元生图，联调用 |
| `bridge.log` | 运行日志 |


## 依赖

1. **bsk CLI**：`C:\Users\Administrator\.local\bin\bsk.exe`
2. **Chrome + browser-skill 扩展**，且该实例已登录 `doubao.com`
   - 实例 ID 写在环境变量 `DOUBAO_BSK_INSTANCE`，默认 `e599e111`
   - 看当前实例：`bsk browsers`
3. Toonflow 里已装好供应商文件 `data\providers\doubao.ts`

## 接口

```bash
# 生图
curl -X POST http://127.0.0.1:8095/v1/images/generations \
  -H "Content-Type: application/json" \
  -d '{"model":"doubao-image","prompt":"一只戴墨镜的橘猫","n":1}'
# -> {"created":...,"data":[{"url":"http://127.0.0.1:8095/files/xxx.png"}]}

# 聊天（OpenAI 兼容，支持 stream:true 的 SSE）
curl -N -X POST http://127.0.0.1:8095/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{"model":"doubao-web","messages":[{"role":"user","content":"你好"}],"stream":true}'

# 语音合成（ElevenLabs）
curl -X POST http://127.0.0.1:8095/v1/audio/speech \
  -H "Content-Type: application/json" \
  -d '{"model":"elevenlabs-tts","input":"要读的文字","voice":"George"}'
# -> 200 audio/mpeg（原始 mp3 字节）

# 可用音色
curl http://127.0.0.1:8095/v1/audio/voices
# -> {"count":21,"data":[{"voice_id":"...","short_name":"Roger",...}]}

curl http://127.0.0.1:8095/health
curl http://127.0.0.1:8095/v1/models
```

生图单张约 20~60 秒；`n` 最多 4，串行生成。聊天单轮约 15~25 秒。
生图与聊天共用一把锁，**同一时刻只跑一个浏览器任务**。

### 聊天的两点限制（设计如此）

1. **无上下文延续**：每次请求都会新开一个豆包对话，历史由调用方在 `messages` 里自己带。
2. **提示词会被压缩**：`system` 超过 `DOUBAO_SYSTEM_BUDGET`（默认 2200 字）时只保留头 68% + 尾，
   总提示超过 `DOUBAO_MAX_CHAT_CHARS`（默认 5000 字）时保留头尾。
   原因：Toonflow 的 system 里大量是工具/节点说明，豆包网页版塞进去会直接卡住不回复（实测 1.6 万字 → 180 秒零输出；压到 2200 字 → 19 秒正常）。

## 启动 / 停止

**推荐：直接双击 `BrowserBridge.exe`**（图形面板，一键启动/停止/看日志）。

```powershell
# 命令行方式
start-bridge.cmd                 # 或双击
python bridge.py                 # 前台运行，看实时日志

# 停止：结束占用 8095 的进程
netstat -ano | findstr :8095
taskkill /PID <pid> /F
```

## 踩过的坑

- **`press Enter` 提交不了**：豆包输入框是 ProseMirror，必须点「发送」按钮。
- **坐标点击会被「Agent 正在控制」浮层挡住**：`bridge.py` 改为用 JS 派发
  `pointerdown/mousedown/pointerup/mouseup/click` 到 `button[aria-label="发送"]`。
- **页面里 320×320 的 `image-qvalue.png` 是加载占位图**，不是成品；
  真正的图是 `naturalWidth > 1000` 且 URL 含 `rc_gen_image`。
- **bsk 会在 stderr 打升级提示**，解析 evaluate 输出时必须剥掉，否则状态判断会错。
- **豆包登录态与实例绑定**：换浏览器/profile 就失效，`bsk browsers` 里显示"登录"按钮即未登录。
- **聊天回复的 DOM 位置**：`[data-testid="message_text_content"]`，数组最后一条就是 AI 回复；
  `document.body.innerText` 拿不到（主区域被 CSS 隐藏/虚拟滚动），必须按 testid 取。
  生成结束的判断是"最后一条文本连续 2 次轮询无变化"，不能依赖停止按钮（豆包没给它 aria-label）。
- **超长提示词会让豆包静默卡死**：不报错、不回复，只能等超时。务必靠压缩限制长度。

### 混元（元宝）专有坑

- **输入框是 Quill 富文本** `.ql-editor`：必须用 CDP `Input.insertText` 真实输入；
  改 innerHTML / execCommand 都不会触发 Quill 状态，发送键一直灰着。
- **「AI 生图」点一下就消失**：`button[aria-label="AI 生图"]` 开启后会从工具栏消失，
  换成芯片条（`Hy Image3.5 preview` / `比例`）。所以"按钮消失"才是开启成功的标志。
- **结果可能折叠成过程列表**：`.hyc-card-box-process-list__content__header-wrapper`
  的 `data-status="false"` 表示折叠，**必须先 click 展开**，否则等多久都是 0 张图。
- **原图在 `data-origin-url`**：`img.src` 是 533×400 缩略 webp，`data-download-url` 也是缩略图；
  只有 `[data-origin-url]` 是原图（PNG，1~4 MB）。扣掉 `imageMogr2` 也没用，路径本身就是缩略图。
- **一次出 4 张**，`n` 取前 n 张；要更多就多发几轮。
- **偶发「网络异常，请稍后重试」**：元宝自己会重试一次，轮询要耐心；4 张卡片全是骨架才算真失败。

## 2026-12-07 新增：视频引擎 + Toonflow provider

已在桥接里注册下列视频模型，`POST /v1/videos/generations` 用 `model` 指定即可：

| model | 站点 | 说明 |
|---|---|---|
| `doubao-video` | 豆包 | 支持参考图，技能面板里走视频生成 |
| `qianwen-video` | 千问 | 图生视频，自动挑便宜模型（HappyHorse 1.1 / Wan 3.0），先查余额 |
| `jimeng-video` | 即梦 | 图生视频 |
| `hunyuan-video` / `yuanbao-video` | 元宝 | **必须给 1 张首帧图**，AI 创作 → 视频生成 |
| `runow-video` | runninghub.cn | Minimax H3-RH 增强版，免费，支持参考图，单次约 4~10 分钟 |
| `rhai-video` | runninghub.ai | 国际站 Minimax H3-RH Enhanced，生成前检查每日积分 |
| `vidu-video` | vidu.cn | 图生视频用 Q4 预览版；文生视频自动切便宜的 Q2；生成前检查免费积分 |
| `kling-video` | klingai.com | 可灵网页版，已注册但端到端尚未完全验证 |
| `libtv-video` | libtv.com | 走**对话创作**（`/agent`），有参考图即图生视频；不碰画布。已实测 |
| `dola-video` | dola.com | 字节海外版 Dola，Dreamina Seedance 2.0 Fast / 1.0，4~10s，6 种比例，纯文生视频（**不进 auto 链路**）|

### dola 视频（2026-12-09 接入，链路已通 · 额度受限）

驱动 `dola_video_driver.py`，走夸克**专用代理实例**（CDP `9444`，`--proxy-server=socks5://127.0.0.1:10888`
→ VPS 出口），因为 dola 对大陆 IP 一律返回 `{"code":710022003,"msg":"您所在的国家/地区不可用。"}`。

- 比例 3:4 / 4:3 / 9:16 / 16:9 / 1:1 / 21:9（参数面板里的按钮组）；时长 4~10s 每秒一档，
  滑块 `aria-valuemin=0 / aria-valuemax=6`，**6 就是 10s**（不是 bug）；
- 只支持纯文生视频，传参考图会被明确拒绝而不是静默丢弃。

**🔴 当前不可用**：账号「近 7 天的免费额度用完了」，dola 提示 **2026-12-15 01:25（GMT+08:00）** 恢复，
设置里没有会员/充值入口。额度用尽时服务端不报错——消息照发、气泡旁只留一个红色感叹号、
永远等不到回复，所以驱动用「助手气泡 0 条 + 红色感叹号」判定并抛出明确原因。

**踩过的坑（都已修进驱动）**：

1. **`document.hidden=true` 是万恶之源**：夸克里该标签页在后台时 Chrome 挂起渲染，
   dola 把输入框渲染成 `visibility:hidden` + `pointer-events:none`，于是 `querySelector('.ProseMirror')`
   只能拿到隐藏镜像、`focus()` 失败、`Input.insertText` 写不进去（n=0）。
   必须 `Emulation.setFocusEmulationEnabled(enabled=True)`。
2. **发送按钮只能真实鼠标坐标点击**（`Input.dispatchMouseEvent` 三连）；合成 `pointerdown` 不触发 React `onClick`。
3. 填词点击点用 `[data-testid=chat_input_input]` 左侧 40px，并校验 `activeElement` 是否 `ProseMirror` 再重试。
4. **媒体生成的底栏只存在于新会话**：已有会话里底栏变成「云电脑/项目/技能」+ 模型 chip，没有「视频生成」，
   所以每轮先回 `https://www.dola.com/chat/`。
5. 功能 chips 与参数条都比输入框晚 5~20s 渲染，全部要轮询，别信一次 `querySelector`。
6. 时长方向键偶发丢键（按 5 次只生效 3 次）→ 驱动按「读参数 chip 上的 `· Ns` → 补差值」闭环校准，最多 3 轮。


生图侧新增：`vidu-image`、`rhai-image`、`libtv-image` 已接入；显式指定 model 时不再静默降级到其他引擎。
`libtv-image` 已实测（对话创作 → 图片生成 → Seedream 5.5）：参考图直挂、约 6 积分、
约 80 秒出 2816×1584 PNG，水彩风格改写后人物服装/场景与参考图一致。

### 元宝视频上传参考图的坑

点「添加图片」后页面会有 **2 个 file input**：

1. 全局隐藏的 `<input type=file name=file>`（无 `accept`）—— 不是创作区上传框；
2. 创作区真正的上传框：`accept=".jpg,.png,.jpeg" multiple`。

驱动必须用第 2 个（`input[type=file][accept*=".png"]`），并在上传后等页面出现
`预览图片xxx.png` / `删除文件` 才算成功。旧版误选第 1 个，日志写「图片已挂载」
但实际视频是纯文生；现已修复并实测首帧与参考图一致。

### LibTV 生视频：走「对话创作」，顺序不能错

LibTV 的视频走 `/agent` 对话页，**完全不碰画布**（画布那套 `_open_node/_upload` 只留给生图）。

固定顺序（**三步顺序都不能错**，全部实测过）：

1. 打开 `https://www.libtv.com/agent`（默认是 Agent 模式）。
2. 点 `button[aria-label="创作模式"]` → 「视频生成」。
3. 模型 chip 选 `H3-Highspeed`（35 积分，支持文生/首尾帧/多模态参考，是最便宜且支持图生视频的）。
   模型列表里 H3-Highspeed 在视口下方，**必须先 `scrollIntoView` 再点**，否则坐标落在空白处。
4. **先清空输入框**：LibTV 会恢复上次草稿，草稿里可能还带着上一轮的图片 chip。
5. **上传图**：给 `input[type=file]`（`multiple` 且 `accept` 含 `video`）打 id，
   直接 `DOM.setFileInputFiles`；不点任何按钮，也不弹系统面板。chip 会插进编辑器里。
6. **追加写提示词**：把光标 `collapse(false)` 到末尾再 `Input.insertText`。
7. **最后切模式**：点模式 chip →「图生视频」（写文字会把模式重置成文生视频，所以必须最后切）。
8. 发送前断言 chip 还在；点 `button[data-pc-send="true"]`。
9. 结果：`outerHTML` 里正则抓 `.mp4`，去掉 query 就是可下载文件（实测 200 `video/mp4`）。

三个必须记住的坑：

- **`Ctrl+A` 会连图片 chip 一起删掉**。chip 是编辑器内部的 `node-chatInlineTag`，
  全选覆盖 = 图没了，于是「图生视频」退化成文生视频且毫无报错。提示词只能追加。
- **写文字会把模式重置回「文生视频」**（`focus` / `Ctrl+A` 不会）。所以模式必须最后切。
- **草稿会恢复**。不清空就直接传图，会出现「只传 1 张却显示 2 张」的假象。

各模型单价（文生视频，实测读数）：`H3-Highspeed 35` < `2.0 Mini 40` < `MAGI-2 60`
< `Wan 3.0 Prime 90` < `SD2.5(样片) 100` < `2.5 Flash 140`。
H3-Highspeed 改时长（2~30s）价格不变，仍是 35。余额不足时 LibTV 会盖一层会员/购买浮层
（URL 不变，只能靠「积分有效期规则」「如何获取更多积分」这类特征词识别）。

### LibTV 生图：也走「对话创作」，画布已经弃用

画布那条路实测已经坏了（上传态没挂上、提示词只填了 1 个字、0 积分提交，之后还报
「画布里没有图片节点」），所以生图也整体改到对话创作。

- `创作模式` → 「图片生成」；默认模型 `Seedream 5.5`，`16:9 · 2K · 1张`，约 5~6 积分/张。
- **图片生成模式没有子模式 chip**（没有文生图 / 图生图可选），**附图即图生图**，不附图就是文生图。
- 顺序：`清草稿 → 传图 → 追加写词 → 发送`（图片模式不用切模式）。
- 结果：新出现的 `img[src*="/sd-gen-save-img/"]`，去掉 query 即原图
  （实测 200 `image/png`，2816×1584，约 7 MB）。
- 实测：角色设定图 + 「改成水彩插画风格，站在古着店门口」→ 79 秒；人物棕皮衣 / 绿围裙 /
  古着店全部保留，风格变水彩。

### 对话页通用坑（生图生视频都踩）

- **菜单有动画**：点完「创作模式」/模式 chip 要轮询等 `[role=menuitem]` 出现再点，
  固定 `sleep` 会时灵时不灵（曾报「创作模式里没有图片生成」）。
- **空段落里是零宽字符 `\u200b`**：判断输入框是否清空必须 `replace('\u200b','').strip()`，
  否则永远判成「没清干净」。
- **写完提示词发送按钮会短暂 disabled**：必须轮询 `!b.disabled` 再点，否则报「发送按钮不可用」。

### LibTV 画布上传参考图（旧路径，仅 LIBTV_IMAGE_PATH=canvas 时走）

`libtv_driver.py` 里两条硬规则（踩过坑）：

1. 上传前**临时**把 `HTMLInputElement.prototype.click` 对 file input 置空，
   点「上传」→「本地上传」，等 `accept` 变成 `image/*,video/*,audio/*`（React 挂臂标志）
   后**立刻恢复 prototype**，再 `DOM.setFileInputFiles`。
   - **不要用 input 实例补丁**（`i.click=function(){}`）：React 会重建 input，
     补丁失效时就会弹「打开图片」系统面板。
   - **不要改 `EventTarget.prototype.dispatchEvent`**：会破坏 React 状态机。
2. 同时开 `Page.setInterceptFileChooserDialog(enabled=True)` 作为兜底，即使站点
   绕过补丁也不会弹 OS 文件框。
3. 节点常被右侧聊天面板挡住或滚出视口，**坐标点击会落空**；入口按钮、
   建议按钮、「上传」/「本地上传」一律用带 `userGesture` 的 JS `.click()`。

### ElevenLabs 语音合成：网页登录态取凭据，不用手填 API Key

Toonflow 的「媒体模型」里现在有 **音频** 供应商 `elevenlabs.ts`，
模型 `elevenlabs-tts`，内置 29 个官方音色，输出 mp3。

链路是：**浏览器 localStorage → 桥接 → 官方 REST → mp3**。

1. `elevenlabs_driver.py` 通过 CDP 在已登录 `elevenlabs.io` 的标签页里读
   `firebase:authUser:...` 的 `stsTokenManager.accessToken`（约 1 小时过期，
   过期后驱动会自动重读一次再重试）。
2. `GET /v1/voices` 拿到 premade 音色列表（21 个），做「名字 → voice_id」映射；
   网页上当前选中的音色/模型也从 `xi:selected-voice-id` / `xi:selected-model-id` 读。
3. `POST /v1/text-to-speech/{voice_id}?output_format=mp3_44100_128` 直接出 mp3 字节。

> 为什么不在网页上点「Generate speech」：网页打的是
> `POST /v1/text-to-dialogue/stream?`，**CDP 的 `Network.getResponseBody` 读不了流式响应**
> （body 已被消费），所以改成「取同一份凭据在 Python 侧重放同一个 POST」，实测可直出 mp3。

接口（两个都实测过）：

```bash
# OpenAI 风格：直接返回音频字节
curl -X POST http://127.0.0.1:8095/v1/audio/speech \
  -H "Content-Type: application/json" \
  -d '{"model":"elevenlabs-tts","input":"要读的文字","voice":"George","response_format":"mp3"}'
# -> 200 audio/mpeg（原始 mp3 字节）

# JSON 风格：返回可下载 URL
curl -X POST http://127.0.0.1:8095/v1/audio/generations \
  -H "Content-Type: application/json" \
  -d '{"model":"elevenlabs-tts","prompt":"要读的文字","voice":"JBFqnCBsd6RMkjVDRZzb"}'
# -> {"data":[{"url":"http://127.0.0.1:8095/files/elevenlabs_20261207_143012_ab12cd.mp3"}]}
```

实测（2026-12-07）：

| 项 | 结果 |
|---|---|
| `/v1/audio/speech` | HTTP 200，audio/mpeg，84 470 字节，14.4 s |
| `/v1/audio/generations` | HTTP 200，返回 URL，下载 47 272 字节 |
| ffprobe 校验 | mp3 / 44 100 Hz / 单声道 / 5.2 s / 129 953 bps |
| Toonflow `api/providers/debug/run` | 走完整供应商链路，assets 返回 `mediaType:"audio"` |
| 音色 | `GET /v1/voices` 返回 21 个 premade；另有 8 个标准音色（Rachel / Domi / Josh / Arnold / Sam / Elli / Charlotte / Clyde）不在列表里但 id 可用，共 29 个 |

**已知边界**：ElevenLabs 经典 TTS **没有语速 / 音量 / 音调参数**。
桥接和 provider 都会显式拒绝非默认值（`speed≠1` / `volume≠0` / `pitch≠0` → 400 / 抛错），
不静默丢弃。单次文本上限 4500 字，超了截断。

### 本机 skill：`libtv-gen`

`skills/libtv-gen/` 是给 WorkBuddy 用的技能包（本机同时装在
`C:\Users\Administrator\.workbuddy-ai\skills\libtv-gen\`）。它把「怎么用桥接出图出视频」
和「改驱动前必须知道的坑」固化下来，下次不用重新试错。

```bash
python skills/libtv-gen/scripts/libtv.py health          # 桥接 + libtv 登录态
python skills/libtv-gen/scripts/libtv.py image  --prompt "水彩插画，古着店门口" --ref 角色.png --out ./out
python skills/libtv-gen/scripts/libtv.py video  --prompt "参考图中角色，缓缓转身" --ref 角色.png --out ./out
```

细节（选择器、顺序、三条硬约束、各模型价格）在 `skills/libtv-gen/references/chat-sop.md`。

### 本机 skill：`elevenlabs-tts`

`skills/elevenlabs-tts/` 是语音合成技能包（本机同时装在
`C:\Users\Administrator\.workbuddy-ai\skills\elevenlabs-tts\`）。

```bash
python skills/elevenlabs-tts/scripts/elevenlabs.py health          # 桥接 + ElevenLabs 登录态
python skills/elevenlabs-tts/scripts/elevenlabs.py voices          # 21 个 premade 音色
python skills/elevenlabs-tts/scripts/elevenlabs.py speak --text "小布，开始播报。" --voice George --out ./out
```

细节（凭据位置、端点、七个坑、Toonflow 音频供应商硬约束、音色表）在
`skills/elevenlabs-tts/references/sop.md`。

### 以后新增模型的标准流程（每次都照做）

1. 用 CDP 探测站点：登录态、创作入口、节点/建议按钮、真实 file input、结果 URL。
2. 写独立 `xxx_driver.py`，只做「进创作入口（画布或对话页）→ 挂参考图 → 填提示词 → 提交 → 取结果」。
3. 在 `bridge.py` 注册：import、`VIDEO_LABEL/VIDEO_ORDER/VIDEO_FUNCS` 或
   `ENGINES/ENGINE_LABEL/REF_CAPABLE/ENGINE_LABEL/路由分支`、`/v1/models`、`/v1/engines`。
   语音类再加 `AUDIO_FORMATS` + `/v1/audio/speech`（OpenAI 风格直接回字节）
   和 `/v1/audio/generations`（回 JSON + 文件 URL），静态目录的 content-type 别忘了加 `.mp3`。
4. 写 Toonflow provider：文件名和 `id` 必须 camelCase（如 `libtvVideo.ts`），
   同时复制到本机 `data/providers/` 和仓库 `providers/`。
   - 音频模型写 `type: "audio"`，音色用 `voices: [{title, voice}]`，
     **必须直接写成 JSON 字面量**——宿主的 AST 校验只认字面量，
     写成 `voices: VOICES`（顶层 const）会被拒：
     「供应商元数据和 models 必须直接使用字面量」。
5. **端到端实测**：经 HTTP `/v1/images/generations` 或 `/v1/videos/generations`
   跑一次，拿到真实文件 URL；不成功要在 README 注明「未验证」。
6. 更新 exe（PyInstaller 重打包 `bridge_panel.py`），重启桥使新模块生效。
7. `git add/commit/push`，再建 GitHub Release 上传新 exe。
8. 回头更新 README 的模型表和本流程文档。

### Toonflow provider 安装

仓库 `providers/` 目录里放了对应的 Toonflow 供应商文件。把它们复制到：

```
%LOCALAPPDATA%\local.toonflow.desktop\stable\data\providers\
```

重启 Toonflow 后，在图片/视频节点的模型下拉里即可看到新模型。

当前 `providers/` 共 **21 个 `.ts`**（含 `libtv.ts` / `libtvVideo.ts`），与本机
`%LOCALAPPDATA%\local.toonflow.desktop\stable\data\providers\` 一一对应。
其中 `qianwen.ts` / `reelbox.ts` 是后来补进去的，v1.1.0 Release 的
Source code 压缩包里没有这两个；`main` 分支已包含。

### 老画布看不到新模型：节点 bundle 缓存补丁（未进仓库）

Toonflow 打包后的节点脚本会永久缓存 `/api/ai/media/models` 的 Promise，
导致已经打开的画布看不到新模型。本机已给下面 16 个文件打了 5 秒 TTL 补丁：

```
%LOCALAPPDATA%\local.toonflow.desktop\stable\data\nodes\*.umd.js
%LOCALAPPDATA%\local.toonflow.desktop\stable\app\Resources\app\nodes\*.umd.js
```

补丁点在 `zl()` 里的模型列表缓存处，逻辑是：

```js
let n=Rl.get(e);
if(n&&Date.now()-n.__tfT>5e3)Rl.delete(e),n=void 0;
if(!n){
  let t=fetch(e,{cache:`no-store`}).then(Fl).catch(...);
  n=t,t.__tfT=Date.now(),Rl.set(e,t)
}
```

这些是 Toonflow 自身的应用文件，**不属于本仓库**，所以没提交；
升级 Toonflow 后需要重新打补丁。


---

## 2026-12-19 新增：文案 → 分镜视频 全链路 + storyboard MCP server

把一段文案变成「角色四视图 + 场景图 + N 段分镜视频」的完整链路，**跨会话 / 跨 agent 可调用**。

### 用 MCP 而不是 skill

skill 只在「装了它 + 当前会话加载了」的 agent 里生效；MCP 是进程级协议，
任何 MCP 客户端（另一个 WorkBuddy 会话、Claude Desktop、Cursor、自写脚本）加一行配置就能调。

`~/.workbuddy/mcp.json`：

```json
"storyboard": {
  "command": "C:/Users/Administrator/AppData/Local/Programs/Python/Python312/python.exe",
  "args": ["C:/doubao-bridge/mcp_server.py"],
  "env": { "CDP_PORT": "9333", "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1" },
  "disabled": false
}
```

### 8 个工具

| 工具 | 说明 |
|---|---|
| `storyboard_health` | 探活豆包生图 / 豆包生视频 / 千问三通道 |
| `gen_character` | 角色四视图拼版图（异步，返回 `job_id`） |
| `gen_scene` | 场景概念图（异步） |
| `gen_video` | 单段图生视频，`engine=auto` 时**豆包优先 → 千问兜底** |
| `gen_storyboard` | 一键跑全链路（异步） |
| `job_status` / `job_list` / `list_outputs` | 轮询与产物查询 |

**全部异步**：单段视频 2–3 分钟，同步调用会被客户端超时掐断，所以一律先拿 `job_id` 再轮询。

### 引擎回退

`engine=auto`（默认）：先试豆包，抛错命中 `额度` / `次数已用完` / `已用完` / `会员专享` /
`订阅会员` / `不足` → 标记豆包「不可用」10 分钟并自动切千问；两家都挂则两边错误一并返回。
可强制单引擎：`engine="doubao"` / `engine="qianwen"`。

### 千问要留意的两件事

1. **参考图有硬规格限制**：豆包原图 2730×1536 / 2.8MB 会被判「选择的素材均不满足上传要求，已自动丢弃」。
   `_prep_refs()` 会自动压到长边 ≤1280、转 JPEG、体积 ≤4MB（实测 2.8MB → 0.1MB）。
2. **免费模型也扣积分**：`HappyHorse 1.1` 是 7 个视频模型里唯一非 VIP 的，但仍消耗积分；
   积分不足时会弹「当前积分不足，获得更多积分继续创作」，这是余额问题不是权限问题。

### 实测记录

- MCP `gen_video` 全链路 173s 产出 720×1280 / 5.056s / 1.22MB MP4（engine=doubao）
- 回退链路四断言全绿：额度错误触发切换 ✅ / 豆包被标记死亡 ✅ / 千问被真正调用 ✅ / 失败两家原因都带回 ✅

### MCP 相关踩坑

- `mcp` 2.1.1 **没有 `FastMCP`** → 用 `from mcp.server.mcpserver import MCPServer` + `.add_tool()`
- job 状态只有 **`running` / `done` / `failed`**（不是 `error`），轮询写成 `error` 会永远卡住
- 客户端字段是 snake_case：`init.server_info`、`res.is_error`
- 工具函数里**不能 `print()`**：stdio 传输下 stdout 就是协议通道，日志走 `_job_log()` 存内存
- `_JOBS` 只在单进程内可见，跨会话查同一个 job 需落盘（未实现）
