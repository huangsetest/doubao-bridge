# -*- coding: utf-8 -*-
"""通过 MCP 调用 gen_video，验证 豆包 → 千问 自动回退。"""
import asyncio
import json
import os
import sys
import time

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

PY = r"C:/Users/Administrator/AppData/Local/Programs/Python/Python312/python.exe"
SCRIPT = r"C:/doubao-bridge/mcp_server.py"
ENV = dict(os.environ)
ENV.update({"CDP_PORT": "9333", "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"})

OUT = r"C:/doubao-bridge/storyboard_out"
CHAR = OUT + "/character_20261219_022658.png"
SCENE = OUT + "/scene_20261219_024524.png"


def text_of(res):
    out = []
    for c in res.content:
        t = getattr(c, "text", None)
        if t:
            out.append(t)
    return "\n".join(out)


async def main():
    params = StdioServerParameters(command=PY, args=[SCRIPT], env=ENV)
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()

            prompt = ("镜头缓缓推近：她站在积着薄雪的站台边，围巾被风轻轻掀起，"
                      "呼出的白气在冷空气里散开，远处传来列车进站的灯光，"
                      "她抬眼望向铁轨尽头，眼神从犹豫变成笃定。电影感，冷蓝色调，浅景深。")
            print("== gen_video ==")
            res = await s.call_tool("gen_video", {
                "prompt": prompt,
                "character_image": CHAR,
                "scene_image": SCENE,
                "duration": 5,
                "ratio": "9:16",
            })
            txt = text_of(res)
            print(txt[:1200])
            if res.is_error:
                print("!! is_error")
                return
            jid = json.loads(txt).get("job_id")
            print("job_id =", jid)
            if not jid:
                return

            t0 = time.time()
            last = None
            while time.time() - t0 < 900:
                await asyncio.sleep(10)
                st = await s.call_tool("job_status", {"job_id": jid})
                d = json.loads(text_of(st))
                cur = d.get("status")
                logs = d.get("log") or []
                tail = logs[-1] if logs else ""
                if tail != last:
                    print("  [%4.0fs] %-9s %s" % (time.time() - t0, cur, tail[:150]))
                    last = tail
                if cur in ("done", "failed"):
                    print("\n== 最终结果 ==")
                    print(json.dumps(d, ensure_ascii=False, indent=2)[:3000])
                    return
            print("!! 轮询超时")


if __name__ == "__main__":
    asyncio.run(main())
