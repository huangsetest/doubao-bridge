# -*- coding: utf-8 -*-
"""LibTV 生图 / 生视频命令行封装（走本机 doubao-bridge，127.0.0.1:8095）。

用法：
  python libtv.py health
  python libtv.py models
  python libtv.py image  --prompt "..." [--ref a.png]... [--n 1] [--out DIR]
  python libtv.py video  --prompt "..." [--ref a.png]... [--duration 5] [--ratio 16:9] [--out DIR]

说明：
  - 有 --ref 就是图生图 / 图生视频；没有就是文生图 / 文生视频。
  - 桥接必须已经起来，且 Chrome 里 libtv.com 保持登录。
  - 产物默认落到 ./libtv_out/，同时打印本地路径。
"""
import argparse
import base64
import json
import mimetypes
import os
import sys
import time
import urllib.error
import urllib.request

BASE = os.environ.get("BRIDGE_BASE", "http://127.0.0.1:8095")

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def _get(path, timeout=10):
    with urllib.request.urlopen(BASE + path, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _post(path, payload, timeout):
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        try:
            msg = json.loads(body).get("error", {}).get("message") or body
        except Exception:  # noqa: BLE001
            msg = body
        raise SystemExit("HTTP %s: %s" % (e.code, msg))


def _data_url(path):
    mime = mimetypes.guess_type(path)[0] or "image/png"
    with open(path, "rb") as f:
        return "data:%s;base64,%s" % (mime, base64.b64encode(f.read()).decode())


def _download(url, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    name = url.rsplit("/", 1)[-1] or ("libtv_%d.bin" % int(time.time()))
    dst = os.path.join(out_dir, name)
    with urllib.request.urlopen(url, timeout=300) as r, open(dst, "wb") as f:
        f.write(r.read())
    return dst


def cmd_health(_args):
    try:
        h = _get("/health")
    except Exception as e:  # noqa: BLE001
        print("桥接未运行：%s" % e)
        print("启动方式：双击「BrowserBridge.exe」面板，或运行 C:\\doubao-bridge\\start-bridge.cmd")
        return 1
    print("bridge:", json.dumps(h, ensure_ascii=False))
    try:
        # /v1/engines 会把每个引擎都探一遍，比较慢，给足时间
        eng = _get("/v1/engines", timeout=150).get("libtv")
        print("libtv :", json.dumps(eng, ensure_ascii=False))
        if not eng or not eng.get("logged_in"):
            print("⚠ libtv.com 未登录或标签页不在，先在 Chrome 里打开 https://www.libtv.com/ 登录")
    except Exception as e:  # noqa: BLE001
        print("libtv 状态读取失败：%s" % e)
    return 0


def cmd_models(_args):
    ids = [m["id"] for m in _get("/v1/models").get("data", []) if "libtv" in m["id"]]
    print("\n".join(ids) or "（没有 libtv 模型，桥接版本太旧）")
    return 0


def _run(kind, args):
    payload = {"model": "libtv-%s" % kind, "prompt": args.prompt}
    if args.ref:
        payload["images"] = [_data_url(p) for p in args.ref]
    if kind == "image":
        payload["n"] = args.n
        path = "/v1/images/generations"
        timeout = args.timeout or 900
    else:
        payload.update(duration=args.duration, ratio=args.ratio,
                       resolution=args.resolution)
        path = "/v1/videos/generations"
        timeout = args.timeout or 1800

    print("→ %s | 参考图 %d 张 | %s" % (
        payload["model"], len(args.ref or []), args.prompt[:60]), flush=True)
    t0 = time.time()
    res = _post(path, payload, timeout)
    urls = [d["url"] for d in res.get("data", []) if d.get("url")]
    if not urls:
        raise SystemExit("桥接没返回产物：%s" % json.dumps(res, ensure_ascii=False)[:400])
    print("✓ %.0fs，%d 个产物" % (time.time() - t0, len(urls)), flush=True)
    for u in urls:
        print("  " + _download(u, args.out))
    return 0


def main():
    ap = argparse.ArgumentParser(description="LibTV 生图/生视频（走本机桥接）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("health", help="检查桥接与 libtv 登录态")
    sub.add_parser("models", help="列出 libtv 模型")

    for kind in ("image", "video"):
        p = sub.add_parser(kind, help="生%s" % ("图" if kind == "image" else "视频"))
        p.add_argument("--prompt", required=True)
        p.add_argument("--ref", action="append", default=[], help="参考图，可多次")
        p.add_argument("--out", default="libtv_out")
        p.add_argument("--timeout", type=int, default=0)
        if kind == "image":
            p.add_argument("--n", type=int, default=1)
        else:
            p.add_argument("--duration", type=int, default=5)
            p.add_argument("--ratio", default="16:9")
            p.add_argument("--resolution", default="720P")

    args = ap.parse_args()
    if args.cmd == "health":
        return cmd_health(args)
    if args.cmd == "models":
        return cmd_models(args)
    return _run(args.cmd, args)


if __name__ == "__main__":
    sys.exit(main())
