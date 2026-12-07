# -*- coding: utf-8 -*-
"""ElevenLabs（elevenlabs.io）语音合成驱动，走 Chrome CDP 取凭据 + 官方 REST 出 mp3。

网页 https://elevenlabs.io/app/speech-synthesis/text-to-speech 已登录时，
点「Generate speech」实际打的是：

    POST https://api.us.elevenlabs.io/v1/text-to-dialogue/stream?
    Authorization: Bearer <firebase idToken>

CDP 的 Network.getResponseBody 读不了这种流式响应（body 已被消费），
所以这里改成「取同一份凭据，在 Python 侧重放同一个 POST」——实测可直出 mp3。

【凭据来源】浏览器 localStorage（无需用户手贴密钥）：
    firebase:authUser:AIzaSy...:[DEFAULT] -> stsTokenManager.accessToken  （约 1 小时过期）
    xi:selected-voice-id                 -> 当前音色 id（默认 JBFqnCBsd6RMkjVDRZzb = George）
    xi:selected-model-id                 -> 当前模型（默认 eleven_v4）
    xi:speech-synthesis-model-settings   -> {"stability":0.5,"similarity":0.75,"text_focus":false}

【音色】GET https://api.us.elevenlabs.io/v1/voices 返回 premade 列表（21 个），
        每项含 voice_id / name / category，可做「名字 → voice_id」映射。

【已知边界】ElevenLabs 经典 TTS 没有语速/音量/音调参数：
    speed / volume / pitch 传进来会被显式拒绝（不静默丢弃）。
"""
import json
import os
import time
import urllib.error
import urllib.request

import quark_cdp as cdp

APP_URL = "https://elevenlabs.io/app/speech-synthesis/text-to-speech"
API_HOST = os.environ.get("ELEVENLABS_API_HOST", "https://api.us.elevenlabs.io")
DEFAULT_VOICE = os.environ.get("ELEVENLABS_VOICE", "JBFqnCBsd6RMkjVDRZzb")  # George
DEFAULT_MODEL = os.environ.get("ELEVENLABS_MODEL", "eleven_v4")
DEFAULT_STABILITY = 0.5
DEFAULT_SIMILARITY = 0.75
# 经典接口单次文本上限（免费档 5000 字符，留余量）
MAX_CHARS = int(os.environ.get("ELEVENLABS_MAX_CHARS", "4500"))

# ElevenLabs 的标准音色里，有几个 **不在本账号的 /v1/voices 列表里**（premade 只给 21 个），
# 但 id 照样能合成。单独列出来，名字解析时先查这张表。
VOICE_ALIASES = {
    "Rachel": "21m00Tcm4TlvDq8ikWAM",
    "Domi": "AZnzlk1XvdvUeBnXmlld",
    "Josh": "TxGEqnHWrfWFTfGW9XjX",
    "Arnold": "VR6AewLTigWG4xSOukaG",
    "Sam": "yoZ06aMxZJJ28mfd3POQ",
    "Elli": "MF3mGyEYCl7XYWbV9V6O",
    "Charlotte": "XB0fDUnXU5powFXDhCwa",
    "Clyde": "2EiwWnXFnvU5JabPnv8n",
}

_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/144.0.0.0 Safari/537.36")

_TOKEN_JS = r"""(()=>{try{
  const k=Object.keys(localStorage).find(k=>k.startsWith('firebase:authUser:'));
  if(!k)return '';
  const u=JSON.parse(localStorage.getItem(k)||'{}');
  return (u.stsTokenManager&&u.stsTokenManager.accessToken)||'';
}catch(e){return ''}})()"""

_LS_JS = "localStorage.getItem(%s)||''"


def _log(log, msg):
    if log:
        try:
            log(msg)
        except Exception:  # noqa: BLE001
            pass


# ------------------------------------------------------------------ 浏览器

def _find_tab():
    """找一个已打开的 elevenlabs 标签页（优先当前 CDP 实例）。"""
    for x in cdp.targets():
        if x.get("type") == "page" and "elevenlabs.io" in (x.get("url") or ""):
            return cdp.Tab(x["webSocketDebuggerUrl"], timeout=60)
    return None


def open_tab():
    """返回 elevenlabs 标签页；没有就新开一个。"""
    t = _find_tab()
    if t is not None:
        return t
    tgt = cdp.new_tab(APP_URL)
    time.sleep(6)
    return cdp.Tab(tgt["webSocketDebuggerUrl"], timeout=60)


def _ls(tab, key):
    try:
        return tab.eval(_LS_JS % json.dumps(key)) or ""
    except Exception:  # noqa: BLE001
        return ""


def access_token(tab=None):
    """取 firebase idToken。传 tab 可复用连接。"""
    own = tab is None
    t = tab or open_tab()
    try:
        tok = t.eval(_TOKEN_JS) or ""
        if not tok:
            raise RuntimeError(
                "ElevenLabs 未登录：浏览器 localStorage 里没有 firebase token。"
                "请在 Chrome/夸克里登录 https://elevenlabs.io 后重试。")
        return tok
    finally:
        if own:
            t.close()


def default_settings(tab=None):
    """读网页上的当前音色 / 模型 / 参数。"""
    own = tab is None
    t = tab or open_tab()
    try:
        voice = _ls(t, "xi:selected-voice-id")
        model = _ls(t, "xi:selected-model-id")
        raw = _ls(t, "xi:speech-synthesis-model-settings")
        stab, sim = DEFAULT_STABILITY, DEFAULT_SIMILARITY
        try:
            d = json.loads(raw or "{}")
            stab = float(d.get("stability", DEFAULT_STABILITY))
            sim = float(d.get("similarity", DEFAULT_SIMILARITY))
        except Exception:  # noqa: BLE001
            pass
        return {
            "voice_id": voice or DEFAULT_VOICE,
            "model_id": model or DEFAULT_MODEL,
            "stability": stab,
            "similarity": sim,
        }
    finally:
        if own:
            t.close()


# ------------------------------------------------------------------ REST

def _headers(token, ctype="application/json"):
    return {
        "Authorization": "Bearer " + token,
        "Content-Type": ctype,
        "Accept": "audio/mpeg",
        "Origin": "https://elevenlabs.io",
        "Referer": "https://elevenlabs.io/",
        "User-Agent": _UA,
    }


def _get_json(url, token, timeout=30):
    req = urllib.request.Request(url, headers=_headers(token), method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        body = e.read()[:200]
        raise RuntimeError("ElevenLabs %s HTTP %s %s" % (url.rsplit("/", 1)[-1], e.code, body))
    except urllib.error.URLError as e:
        raise RuntimeError("ElevenLabs 请求失败：%s" % e.reason)


def list_voices(token=None, timeout=30):
    """返回 premade 音色列表 [{voice_id, name, category, labels}]。"""
    tok = token or access_token()
    d = _get_json(API_HOST + "/v1/voices", tok, timeout=timeout)
    out = []
    for v in (d.get("voices") or []):
        labels = v.get("labels") or {}
        out.append({
            "voice_id": v.get("voice_id") or "",
            "name": v.get("name") or "",
            "category": v.get("category") or "",
            "language": labels.get("language") or "",
            "gender": labels.get("gender") or "",
            "accent": labels.get("accent") or "",
            "age": labels.get("age") or "",
        })
    return out


def _short(name):
    """ElevenLabs 的 name 形如 "Roger - Laid-Back, Casual, Resonant"，
    短名是 " - " 之前那段。"""
    return (name or "").split(" - ", 1)[0].strip()


def _looks_like_id(s):
    """ElevenLabs voice_id 形如 JBFqnCBsd6RMkjVDRZzb（20 位左右，字母数字混排）。
    注意长度不固定（20 或 22 都见过），别用固定长度判断。"""
    return (16 <= len(s) <= 32 and s.isalnum()
            and any(c.isdigit() for c in s) and any(c.isalpha() for c in s))


def resolve_voice(voice, token=None, log=None):
    """把「音色名」或「voice_id」解析成 voice_id。

    - 传 voice_id（如 JBFqnCBsd6RMkjVDRZzb / 21m00Tcm4TlvDq8ikWAM）→ 直接用
    - 传名字（如 George / 多语种）→ 查 /v1/voices 匹配（短名或全名都行）
    - 传空 → 用网页上当前选中的音色
    """
    voice = (voice or "").strip()
    if not voice:
        return default_settings()["voice_id"]
    if _looks_like_id(voice):
        return voice
    low = voice.lower()
    for name, vid in VOICE_ALIASES.items():
        if low == name.lower():
            return vid
    voices = list_voices(token)
    for v in voices:
        if low in ((v["name"] or "").lower(), _short(v["name"]).lower()):
            return v["voice_id"]
    for v in voices:
        if low in (v["name"] or "").lower():
            return v["voice_id"]
    hit = [v for v in voices if low and low in json.dumps(v, ensure_ascii=False).lower()]
    if len(hit) == 1:
        return hit[0]["voice_id"]
    raise RuntimeError("找不到音色「%s」，可用音色：%s"
                       % (voice, "、".join(list(VOICE_ALIASES) +
                                          [_short(v["name"]) for v in voices])))


def generate_speech(text, voice=None, model=None, stability=None, similarity=None,
                    output_format="mp3_44100_128", timeout=180, log=None, token=None):
    """合成语音，返回 mp3 字节。

    output_format 用 ElevenLabs 原生命名：
        mp3_44100_128（默认）/ mp3_44100_192 / mp3_22050_32 / pcm_44100 / ulaw_8000
    """
    text = (text or "").strip()
    if not text:
        raise RuntimeError("待朗读文本为空")
    if len(text) > MAX_CHARS:
        _log(log, "文本 %d 字超过上限 %d，已截断" % (len(text), MAX_CHARS))
        text = text[:MAX_CHARS]

    own = token is None
    tok = token or access_token()
    try:
        d = default_settings()
        voice_id = resolve_voice(voice, tok, log) if voice else d["voice_id"]
        model_id = (model or "").strip() or d["model_id"]
        stab = DEFAULT_STABILITY if stability is None else float(stability)
        sim = DEFAULT_SIMILARITY if similarity is None else float(similarity)
        _log(log, "ElevenLabs 合成：音色 %s / 模型 %s / %d 字" % (voice_id, model_id, len(text)))

        url = "%s/v1/text-to-speech/%s?output_format=%s" % (API_HOST, voice_id, output_format)
        payload = {
            "text": text,
            "model_id": model_id,
            "voice_settings": {"stability": stab, "similarity_boost": sim},
        }
        req = urllib.request.Request(
            url, data=json.dumps(payload).encode("utf-8"),
            headers=_headers(tok), method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = r.read()
        except urllib.error.HTTPError as e:
            body = e.read()[:300]
            if e.code in (401, 403) and own:
                # token 过期：重新读一次 localStorage（firebase SDK 会自动续期）再试一次
                _log(log, "ElevenLabs 鉴权失败，刷新 token 重试一次")
                fresh = access_token()
                if fresh and fresh != tok:
                    return generate_speech(text, voice, model, stability, similarity,
                                           output_format, timeout, log, token=fresh)
            raise RuntimeError("ElevenLabs 合成失败 HTTP %s：%s" % (e.code, body))
        except urllib.error.URLError as e:
            raise RuntimeError("ElevenLabs 网络错误：%s" % e.reason)

        if not data or len(data) < 512:
            raise RuntimeError("ElevenLabs 返回空音频（%d 字节）" % len(data))
        # pcm_44100 / ulaw_8000 是裸流，没有 mp3/wav 文件头，不能拿魔数校验拦掉
        if output_format not in ("pcm_44100", "ulaw_8000") and not (
                data[:3] == b"ID3" or data[:2] == b"\xff\xfb" or data[:4] == b"RIFF"):
            raise RuntimeError("ElevenLabs 返回的不是音频数据：%r" % data[:16])
        _log(log, "ElevenLabs 合成完成：%d 字节" % len(data))
        return data
    finally:
        pass
