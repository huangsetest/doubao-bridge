---
name: elevenlabs-tts
description: Generate speech and text-to-speech audio with ElevenLabs (elevenlabs.io) through the local doubao-bridge at 127.0.0.1:8095, listing available voices, checking login/credit readiness, and troubleshooting failed TTS. Use when the user mentions ElevenLabs, elevenlabs-tts, 语音合成, TTS, 配音, text-to-speech, 桥接出音频, or asks why speech synthesis failed.
agent_created: true
---

# ElevenLabs 语音合成（本机桥接）

ElevenLabs 的 TTS 走本机桥接 **`http://127.0.0.1:8095`**，
桥接从**已登录的 elevenlabs.io 浏览器标签页**里取凭据，再调官方 REST 出 mp3。
**不用申请 API Key、不用手填 token**。

Toonflow 里已装好音频供应商 `elevenlabs.ts`（模型 `elevenlabs-tts`，
29 个内置音色），在「设置 → 媒体模型」里可以直接选音色生成。

## 开工前：先确认桥接活着 + 页面还登录着

```bash
python scripts/elevenlabs.py health
```

1. 桥接活着（返回 `{"ok": true, ...}`）。没活就双击「BrowserBridge.exe」面板，
   或跑 `C:\doubao-bridge\start-bridge.cmd`，再查一次。
2. `elevenlabs` 那项 `cdp` 为 `true`。为 `false` 说明取不到凭据——
   **去夸克（CDP 9333）打开 `https://elevenlabs.io/app/speech-synthesis/text-to-speech`
   登录**，再重试。ElevenLabs 的登录态**不在 Chrome 9222**，别在那儿白找。

## 出语音

```bash
# 用音色名（自动查 /v1/voices 做名字→voice_id 映射）
python scripts/elevenlabs.py speak --text "小布，开始播报。" --voice George --out ./out

# 直接给 voice_id 也行
python scripts/elevenlabs.py speak --text "..." --voice JBFqnCBsd6RMkjVDRZzb --out ./out

# 不给 --voice 就用网页上当前选中的音色
python scripts/elevenlabs.py speak --text "..." --out ./out
```

产物是 mp3（44.1 kHz / 128 kbps），默认落到 `./elevenlabs_out/`。

## 查音色

```bash
python scripts/elevenlabs.py voices
```

输出 21 个 premade 音色（Roger / Sarah / Laura / Charlie / George / Callum / River /
Harry / Liam / Alice / Matilda / Will / Jessica / Eric / Bella / Chris / Brian /
Daniel / Lily / Adam / Bill）。另有 8 个标准音色不在 premade 列表里、但 id 可用：
Rachel / Domi / Josh / Arnold / Sam / Elli / Charlotte / Clyde。共 29 个。

## 直接打 HTTP（给别的程序用）

```bash
# OpenAI 风格：直接返回 mp3 字节
curl -X POST http://127.0.0.1:8095/v1/audio/speech \
  -H "Content-Type: application/json" \
  -d '{"model":"elevenlabs-tts","input":"要读的文字","voice":"George"}' \
  -o out.mp3

# JSON 风格：返回可下载 URL
curl -X POST http://127.0.0.1:8095/v1/audio/generations \
  -H "Content-Type: application/json" \
  -d '{"model":"elevenlabs-tts","prompt":"要读的文字","voice":"George"}'
```

## 出不来时怎么查

| 现象 | 原因 |
|---|---|
| `ElevenLabs 未登录` | 浏览器标签页没有 firebase token，去 elevenlabs.io 登录 |
| `找不到音色「X」` | 名字拼错，错误信息里会列出全部可用音色 |
| `ElevenLabs 暂不支持 speed=1.5` | 经典 TTS **没有语速/音量/音调**，只能 speed=1 / volume=0 / pitch=0 |
| `ElevenLabs 合成失败 HTTP 401` | token 过期（~1 h），驱动会自动重取一次；仍失败就刷新网页 |
| `ElevenLabs 不支持输出格式 wav` | 桥接旧代码，需重启 bridge.py（见下）；新版已支持 wav |
| `Output format 'pcm_44100' ... Pro tier` | 免费档没有 pcm；wav 走 mp3→ffmpeg 转码，别用 pcm |
| 音频只有几百字节 | 文本为空或过短 |

**改了 `bridge.py` / 驱动后必须重启**：`netstat -ano | grep :8095` 找 PID →
`taskkill /PID <pid> /F` → `cd C:\doubao-bridge && Python312\python.exe bridge.py`（后台）。

格式：`response_format` 支持 `mp3`（默认）/`wav`（44.1 kHz）/`wav_8000`（8 kHz，
对应 Toonflow 节点「8k」档）。wav 由本机 ffmpeg 从 mp3 解码而来，不消耗 Pro 订阅。

细节（凭据位置、端点、坑、Toonflow 供应商硬约束）在 `references/sop.md`。
