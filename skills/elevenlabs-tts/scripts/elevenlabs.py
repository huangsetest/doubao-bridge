# -*- coding: utf-8 -*-
"""ElevenLabs 语音合成命令行封装（走本机 doubao-bridge，127.0.0.1:8095）。

用法：
  python elevenlabs.py health
  python elevenlabs.py voices
  python elevenlabs.py speak --text "..." [--voice George] [--out DIR]

说明：
  - 桥接必须已经起来，且浏览器里 elevenlabs.io 保持登录。
  - 产物默认落到 ./elevenlabs_out/，同时打印本地路径。
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request

BASE = os.environ.get("BRIDGE_BASE", "http://127.0.0.1:8095")

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def _get(path, timeout=150):
    with urllib.request.urlopen(BASE + path, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _post(path, payload, timeout=300):
    req = urllib.request.Request(
        BASE + path, data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read(), r.headers.get("content-type", "")
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        try:
            body = json.loads(body).get("error", {}).get("message", body)
        except Exception:  # noqa: BLE001
            pass
        raise SystemExit("桥接返回 HTTP %s：%s" % (e.code, body))


def cmd_health(_args):
    try:
        h = _get("/health", timeout=20)
    except Exception as e:  # noqa: BLE001
        raise SystemExit("桥接不通（%s）。先双击「BrowserBridge.exe」面板或跑 "
                         "C:\\doubao-bridge\\start-bridge.cmd" % e)
    print("bridge :", json.dumps(h, ensure_ascii=False))
    try:
        eng = _get("/v1/engines", timeout=180)
    except Exception as e:  # noqa: BLE001
        print("engines: 取不到（%s）" % e)
        return
    el = eng.get("elevenlabs") or {}
    print("elevenlabs:", json.dumps(el, ensure_ascii=False))
    if not el.get("cdp"):
        print("  → 取不到凭据。去夸克（CDP 9333）登录 "
              "https://elevenlabs.io/app/speech-synthesis/text-to-speech 再试")


def cmd_voices(_args):
    try:
        d = _get("/v1/audio/voices", timeout=60)
    except Exception as e:  # noqa: BLE001
        raise SystemExit("取音色列表失败：%s" % e)
    print("可用音色 %d 个：" % d.get("count", len(d.get("data") or [])))
    for v in d.get("data") or []:
        print("  %-22s %-12s %-6s %s" % (v.get("voice_id"), v.get("short_name"),
                                         v.get("language"), v.get("name")))


def cmd_speak(args):
    out_dir = args.out or os.path.join(os.getcwd(), "elevenlabs_out")
    os.makedirs(out_dir, exist_ok=True)
    payload = {"model": "elevenlabs-tts", "input": args.text}
    if args.voice:
        payload["voice"] = args.voice
    t0 = time.time()
    status, data, ctype = _post("/v1/audio/speech", payload)
    name = "tts_%s.mp3" % time.strftime("%Y%m%d_%H%M%S")
    path = os.path.join(out_dir, name)
    with open(path, "wb") as f:
        f.write(data)
    print("HTTP %s  %s  %d 字节  %.1fs" % (status, ctype, len(data), time.time() - t0))
    print("文件:", os.path.abspath(path))


def main():
    ap = argparse.ArgumentParser(description="ElevenLabs 语音合成（本机桥接）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("health", help="查桥接与 ElevenLabs 登录态")
    sub.add_parser("voices", help="列可用音色")
    sp = sub.add_parser("speak", help="合成语音")
    sp.add_argument("--text", required=True, help="要朗读的文本")
    sp.add_argument("--voice", default="", help="音色名（George/Rachel/…）或 voice_id")
    sp.add_argument("--out", default="", help="输出目录，默认 ./elevenlabs_out")
    args = ap.parse_args()
    {"health": cmd_health, "voices": cmd_voices, "speak": cmd_speak}[args.cmd](args)


if __name__ == "__main__":
    main()
