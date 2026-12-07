# ElevenLabs 语音合成 SOP（本机桥接）

## 一、链路

```
Toonflow 媒体模型（type=audio / elevenlabs-tts）
    │ HTTP  127.0.0.1:8095
    │ POST /v1/audio/speech   {model, input, voice}
    ▼
bridge.py
    │ 调 elevenlabs_driver.generate_speech()
    ▼
elevenlabs_driver.py
    │ ① CDP 读 localStorage → firebase idToken
    │ ② GET /v1/voices → 名字映射成 voice_id
    │ ③ POST api.us.elevenlabs.io/v1/text-to-speech/{voice_id}
    ▼
mp3 字节 → 落盘 images/elevenlabs_*.mp3 → /files/<name>.mp3
```

## 二、凭据（不用 API Key）

浏览器 localStorage：

| key | 用途 |
|---|---|
| `firebase:authUser:AIzaSy...:[DEFAULT]` → `stsTokenManager.accessToken` | Bearer token，约 1 h 过期 |
| `xi:selected-voice-id` | 网页当前音色 |
| `xi:selected-model-id` | 网页当前模型（`eleven_v4`） |
| `xi:speech-synthesis-model-settings` | `{"stability":0.5,"similarity":0.75,"text_focus":false}` |

**为什么不在网页上点「Generate speech」**：网页打的是
`POST /v1/text-to-dialogue/stream?`，而 **CDP 的 `Network.getResponseBody` 读不了流式响应**
（body 已被消费）。所以改成「取同一份凭据在 Python 侧重放同一个 POST」，实测可直出 mp3。

## 三、端点

| 端点 | 说明 |
|---|---|
| `POST /v1/audio/speech` | OpenAI 风格，直接返回 mp3 字节（`audio/mpeg`） |
| `POST /v1/audio/generations` | 返回 `{"data":[{"url":"http://127.0.0.1:8095/files/xxx.mp3"}]}` |
| `GET /v1/audio/voices` | 音色列表（`voice_id` / `name` / `short_name` / 语言 / 性别） |
| `GET /v1/models` | 登记 `elevenlabs-tts` |
| `GET /v1/engines` | `elevenlabs: {"cdp":true,"token":1276,"voices":21}` |

请求字段：`input`（或 `text` / `prompt`）、`voice`、`response_format`。
`response_format` 接受 OpenAI 名字（`mp3` / `pcm` / `ulaw` / **`wav`**）或 ElevenLabs 原生名
（`mp3_44100_128` / `mp3_44100_192` / `mp3_22050_32` / `pcm_44100` / `ulaw_8000`）。

**wav（Toonflow 节点默认）**：ElevenLabs 原生不产 wav，且 `pcm_44100` 需要 Pro 订阅
（免费档返回 403 `subscription_required`）。桥接层的做法＝取 `mp3_44100_128` →
本机 ffmpeg（`C:\Users\Administrator\Downloads\ffmpeg\bin\ffmpeg.exe`）解码成
`pcm_s16le` → 返回标准 WAV。`wav`=44.1 kHz，`wav_8000`=8 kHz（Toonflow 节点「8k」档）。
ffmpeg 路径可用环境变量 `DOUBAO_FFMPEG` 覆盖。

## 四、坑（都会静默出错或白跑）

1. **voice_id 长度不固定**：20 位（`21m00Tcm4TlvDq8ikWAM`）和 22 位
   （`JBFqnCBsd6RMkjVDRZzb`）都见过。别用固定长度判断「是不是 id」，
   要按「16~32 位字母数字混排且含数字」判断。
2. **音色 `name` 带描述**：API 返回 `"Roger - Laid-Back, Casual, Resonant"`，
   短名是 `" - "` 之前那段。匹配时短名/全名都要试。
3. **登录态在夸克（CDP 9333），不在 Chrome 9222**。`quark_cdp.py` 默认端口顺序
   9336→9335→9334→9333，正好命中；GitHub 网页操作才走 Chrome 9222。
4. **token 会过期**（~1 h）。驱动在 401/403 时会重读一次 localStorage 再重试；
   仍失败就刷新网页让 firebase SDK 续期。
5. **经典 TTS 没有语速 / 音量 / 音调**。`speed`/`volume`/`pitch` 非默认值必须
   **显式拒绝**（桥接回 400、provider 抛中文错误），不要静默丢弃。
6. **文本上限 4500 字**，超了截断。空文本直接 400。
7. **桥接要用 `Python312\python.exe`**：`websocket` 模块只装在 Python 3.12 和
   sd-webui 那两套里，WorkBuddy 自带的 3.13.12 **没有**。
8. **`pcm_44100` 需 Pro 订阅**：免费档 ElevenLabs 返回 403
   `Output format 'pcm_44100' is only available on the Pro tier`。所以 wav 必须走
   「mp3 → ffmpeg 解码」这条路，不要试图用 pcm 直转。驱动里对裸 PCM/ulaw 跳过
   魔数校验（它们没有 ID3/RIFF 头），别再拿 mp3 头去验裸流。
9. **改桥接代码后必须重启 bridge.py**：桌面 exe 只拉起磁盘上的脚本，不热重载。
   找 8095 的持有进程 `netstat -ano | grep :8095` → `taskkill /PID <pid> /F` →
   `cd C:\doubao-bridge && Python312\python.exe bridge.py`（后台）。

## 五、Toonflow 音频供应商的三条硬约束

1. `ProviderModel.type` 枚举含 `"audio"`；音色字段是
   `voices?: { title: string; voice: string }[]`，宿主 `listMediaModels` 会原样透出，
   前端自动渲染成音色下拉（`providerDebugDialog` 里可见）。
2. **`models` 里只能写 JSON 字面量**。宿主 AST 校验器只认
   String / Numeric / Boolean / Null / 无插值 Template / Array / Object，
   写 `voices: VOICES`（顶层 const）会直接被拒：
   「供应商元数据和 models 必须直接使用字面量」。
   `rules` 和 `version` 是例外（允许引用顶层 const）。
3. `generateAudio(request)` 收到
   `{model, text, images, audios, voice, speed, volume, pitch, language, format, sampleRate}`，
   `text` 与 `prompt` 至少给一个；返回
   `{mediaType:"audio", type:"binary", data:Uint8Array, mimeType}`。

## 六、音色表（29 个）

`GET /v1/voices` 只返回 21 个 premade。下面标 ★ 的 8 个是 ElevenLabs 标准音色，
**不在本账号的 premade 列表里**，但 id 照样能合成——驱动里用 `VOICE_ALIASES` 单独兜住，
按名字传也能解析（不传 id 时会被误判成「找不到音色」）。

| 音色 | voice_id | |
|---|---|---|
| George（温暖叙事） | `JBFqnCBsd6RMkjVDRZzb` | |
| Rachel（亲和客服） | `21m00Tcm4TlvDq8ikWAM` | ★ |
| Roger（随性放松） | `CwhRBWXzGAHq8TQ4Fs17` | |
| Sarah（成熟稳重） | `EXAVITQu4vr4xnSDxMaL` | |
| Laura（活泼搞怪） | `FGY2WhTYpPnrIDTdsKH5` | |
| Charlie（自信有力） | `IKne3meq5aSn9XLyUdCD` | |
| Callum（低沉年轻） | `N2lVS1w4EtoT3dr4eOWO` | |
| River（平稳中性） | `SAz9YHcvj6GT2YYXdXww` | |
| Harry（热血战士） | `SOYHLrjzK2X1ezoPC6cr` | |
| Liam（社媒达人） | `TX3LPaxmHKxFdv7VOQHJ` | |
| Alice（清晰教师） | `Xb7hH8MSUJpSbSDYk0k2` | |
| Matilda（专业知性） | `XrExE9yKIg1WjnnlVkGX` | |
| Will（阳光乐观） | `bIHbv24MWmeRgasZH58o` | |
| Jessica（俏皮温暖） | `cgSgspJ2msm6clMCkdW9` | |
| Eric（沉稳可信） | `cjVigY5qzO86Huf0OWal` | |
| Bella（专业明亮） | `hpp4J3VqNfWAUOO0d1Us` | |
| Chris（亲和接地气） | `iP95p4xoKVk53GoZ742B` | |
| Brian（低沉共鸣） | `nPczCjzI2devNBz1zQrb` | |
| Daniel（稳播音） | `onwK4e9ZLuTAKqWW03F9` | |
| Lily（丝绒女声） | `pFZP5JQG7iQjIQuC4Bku` | |
| Adam（浑厚有力） | `pNInz6obpgDQGcFmaJgB` | |
| Bill（睿智成熟） | `pqHfZKP75CvOlQylNhV4` | |
| Domi（沉稳播报） | `AZnzlk1XvdvUeBnXmlld` | ★ |
| Josh（年轻活力） | `TxGEqnHWrfWFTfGW9XjX` | ★ |
| Arnold（浑厚权威） | `VR6AewLTigWG4xSOukaG` | ★ |
| Sam（温和叙事） | `yoZ06aMxZJJ28mfd3POQ` | ★ |
| Elli（灵动女声） | `MF3mGyEYCl7XYWbV9V6O` | ★ |
| Charlotte（优雅女声） | `XB0fDUnXU5powFXDhCwa` | ★ |
| Clyde（低沉磁性） | `2EiwWnXFnvU5JabPnv8n` | ★ |

（`Peter` 这个标准音色 id 已被 ElevenLabs 下线，实测 404，别用。）

## 七、实测记录（2026-12-07）

| 项 | 结果 |
|---|---|
| `/v1/audio/speech` | HTTP 200，`audio/mpeg`，84 470 字节，14.4 s |
| `/v1/audio/generations` | HTTP 200，下载 47 272 字节 |
| ffprobe | mp3 / 44 100 Hz / 单声道 / 5.2 s / 129 953 bps |
| Toonflow `api/providers/debug/run` | 走完整供应商链路，`mediaType:"audio"` |
| 错误路径 | 空 input→400；`speed=1.5`→400；未知音色→502（列出全部音色） |
| Release | GitHub `v1.2.1`（commit `2ce64ea`），带 `BridgePanel.exe` |

### 16:2x 补：wav 格式支持（Toonflow 节点默认选了 wav）

| 项 | 结果 |
|---|---|
| `POST /v1/audio/speech` `response_format:"wav"` | HTTP 200，`audio/wav`，444 844 B，11.3 s |
| ffprobe（wav） | wav / pcm_s16le / 44 100 Hz / 单声道 / 5.04 s |
| `response_format:"wav_8000"`（Toonflow「8k」档） | HTTP 200，27 264 B，8 000 Hz |
| Toonflow 供应商链路（format=wav） | assets 返回 `mediaType:"audio"` / `mimeType:"audio/wav"`，base64 头 `RIFF` |
| 桥接落盘 | `images/elevenlabs_*.wav`，ffprobe 44.1 kHz / mono / 4.02 s |
