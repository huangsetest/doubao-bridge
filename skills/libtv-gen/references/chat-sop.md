# LibTV 对话创作 SOP（CDP 自动化细节）

本文件是 `libtv_driver.py` 的实现依据。改动驱动前先读这一页，能省掉几小时的试错。

## 0. 实体与文件

| 东西 | 位置 |
|---|---|
| 驱动 | `C:\doubao-bridge\libtv_driver.py` |
| 桥接注册 | `C:\doubao-bridge\bridge.py`（`generate_libtv_images` / `generate_libtv_video`） |
| Toonflow provider | 仓库 `providers/libtv.ts`、`providers/libtvVideo.ts`；本机 `%LOCALAPPDATA%\local.toonflow.desktop\stable\data\providers\` |
| CDP 封装 | `C:\doubao-bridge\quark_cdp.py`（名字叫 quark，但走的是 Chrome 9222） |
| 日志 | `C:\doubao-bridge\bridge.log` |

浏览器：**Chrome 调试端口 9222**（不要用夸克）。`CDP_PORT=9222`。

## 1. 生视频：对话创作（不碰画布）

页面 `https://www.libtv.com/agent`。每次跑先 `Page.navigate` 到该地址拿干净会话。

顺序**不能变**：

1. `button[aria-label="创作模式"]` → 「视频生成」
2. 模型 chip = 「创作模式」按钮的**下一个** `button` → 选 `H3-Highspeed`
   - 模型列表里 H3-Highspeed 在视口下方，必须先 `scrollIntoView({block:'center'})` 再点
   - 菜单名 ≠ chip 名：`Seedance 2.5 Flash`→`2.5 Flash`、`Seedance 2.5（样片模式）`→`SD2.5(样片)`、
     `Seedance 2.0 Mini`→`2.0 Mini`
3. **清空输入框**（`Ctrl+A` + `Backspace`，判空要先剔掉 `\u200b`）
4. **传图**：`input[type=file]` 里 `multiple` 且 `accept` 含 `video` 的那个，打 id 后
   `DOM.setFileInputFiles`；不点按钮、不弹系统面板
5. **追加写提示词**：光标 `collapse(false)` 到末尾，再 `Input.insertText`
6. **最后切「图生视频」**：点模式 chip → 菜单项「图生视频」，配置会变 `自适应 · 768P · 5s`
7. 发送前断言 `chips` 数量没变少，再点 `button[data-pc-send="true"]`
8. 结果：`outerHTML` 正则 `https?:[^"'\s]+\.mp4[^"'\s]*`，取新出现的，去 query 即真文件

### 为什么顺序这么怪（三条硬约束）

| 约束 | 现象 | 原因 |
|---|---|---|
| 模式必须最后切 | 先切再写字，模式被打回「文生视频」 | 编辑器内容一变，LibTV 会按内容重算模式 |
| 提示词只能追加 | 图没了，但页面不报错 | 附件 chip 是编辑器内部的 `span.node-chatInlineTag`，`Ctrl+A` 会连它一起替换 |
| 每次先清空 | 只传 1 张却显示 2 张 | 会恢复上次草稿，草稿里带上一轮的图片 chip |

## 2. 生图：对话创作 → 图片生成（画布已弃用）

`创作模式` → 「图片生成」。composer 只有
`[添加附件, 图片生成, Seedream 5.5, 16:9 · 2K · 1张, 6]`。

- **没有子模式 chip**，附图即图生图，不附图即文生图。
- 顺序：`清草稿 → 传图 → 追加写词 → 发送`（不用切模式）。
- 取图：新增的 `img[src*="/sd-gen-save-img/"]`，去 query 即原图。
- 实测 79 秒 / 2816×1584 PNG / 约 7 MB。

画布路径（`_new_canvas` / `_open_node` / `_upload`）已坏且不再维护：
上传态挂不上（`accept=''`）、提示词只进去 1 个字、0 积分提交、报「画布里没有图片节点」。
只在 `LIBTV_IMAGE_PATH=canvas` / `LIBTV_VIDEO_PATH=canvas` 时才走。

## 3. 对话页通用坑

1. **菜单有动画**：点完「创作模式」/模式 chip 要轮询等 `[role=menuitem]` 出现再点，
   固定 `sleep` 会时灵时不灵（曾报「创作模式里没有图片生成」）。
2. **空段落是零宽字符 `\u200b`**：`'\u200b'.strip()` 在 Python 里**不是**空串，
   判空必须 `replace('\u200b','').strip()`。
3. **写完提示词发送按钮会短暂 disabled**：必须轮询 `!b.disabled` 再点，
   否则报「发送按钮不可用」；同时 `_chat_cost` 读到 `''` 就是没就绪的信号。
4. **积分不足不会报错文案**：LibTV 在 `/agent` 上盖一层会员/购买浮层，URL 不变。
   靠特征词识别：`积分有效期规则` / `如何获取更多积分` / `积分返还规则` / `会员&积分`。
5. 结果 URL 都带 `x-oss-process` query，**必须去掉 query** 才是原文件。

## 4. 模型与价格（实测读数）

| 模型 | 积分 | 支持图生视频 |
|---|---|---|
| H3-Highspeed（默认） | 35 | ✅ |
| Seedance 2.0 Mini | 40 | ✅ |
| MAGI-2 | 60 | ❌ |
| Wan 3.0 Prime | 90 | ❌ |
| Seedance 2.5（样片） | 100 | ✅ |
| Seedance 2.5 Flash | 140 | ✅ |

生图：Seedream 5.5，不附图 5 积分、附图 6 积分。
改时长（2~30s）不影响 H3-Highspeed 的价格。

## 5. 新增模型的标准流程

1. CDP 探测：登录态、创作入口、模型列表、真实 file input、结果 URL 形态
2. 写/改 `xxx_driver.py`，只做「进创作入口 → 挂参考图 → 填提示词 → 提交 → 取结果」
3. `bridge.py` 注册：`import`、`VIDEO_LABEL/VIDEO_ORDER/VIDEO_FUNCS` 或
   `ENGINES/ENGINE_LABEL/REF_CAPABLE`、`/v1/models`、`/v1/engines`、路由分支
4. provider 双写：仓库 `providers/` + 本机 `data/providers/`，文件名与 `id` 必须 camelCase
5. **端到端实测**：经 HTTP `/v1/images/generations` 或 `/v1/videos/generations` 跑通并下载校验
6. 重打包 exe（只有改了 `bridge_panel.py` 才需要；驱动改动不用）
7. `git commit` + `git push`；需要发布再走 GitHub Release
8. 更新 README 的模型表 + 本 skill 的 `references/chat-sop.md`

## 6. 余额查询

页面右上角那个纯数字按钮就是余额：`button` 文本 `/^\d+$/` 且 `y < 80`。
