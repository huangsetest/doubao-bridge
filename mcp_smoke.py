# -*- coding: utf-8 -*-
"""MCP stdio 冒烟测试：模拟外部 agent（Claude Desktop / 另一个 WorkBuddy 会话）真实调用。

用法:
  python mcp_smoke.py                 # 只测 initialize + tools/list + 轻量工具
  python mcp_smoke.py --call storyboard_health
  python mcp_smoke.py --call gen_video --args '{"prompt":"...","character_image":"...","scene_image":"..."}'
"""
import asyncio
import json
import os
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

PY = r"C:/Users/Administrator/AppData/Local/Programs/Python/Python312/python.exe"
SCRIPT = r"C:/doubao-bridge/mcp_server.py"

ENV = dict(os.environ)
ENV.update({"CDP_PORT": "9333", "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"})


async def main():
    params = StdioServerParameters(command=PY, args=[SCRIPT], env=ENV)
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            init = await s.initialize()
            si = getattr(init, "server_info", None) or getattr(init, "serverInfo", None)
            print("== initialize ==")
            print("  server :", getattr(si, "name", "?"), getattr(si, "version", "?"))
            print("  proto  :", getattr(init, "protocol_version", None) or getattr(init, "protocolVersion", None))
            if init.instructions:
                print("  instr  :", init.instructions.splitlines()[0][:80])

            tools = await s.list_tools()
            print("\n== tools/list (%d) ==" % len(tools.tools))
            for t in tools.tools:
                first = (t.description or "").splitlines()[0] if t.description else ""
                print("  - %-20s %s" % (t.name, first[:90]))

            argv = sys.argv[1:]
            if argv and argv[0] == "--call":
                name = argv[1]
                args = json.loads(argv[3]) if len(argv) > 3 and argv[2] == "--args" else {}
                print("\n== tools/call %s ==" % name)
                print("  args:", json.dumps(args, ensure_ascii=False)[:200])
                res = await s.call_tool(name, args)
                for c in res.content:
                    txt = getattr(c, "text", None)
                    if txt:
                        print("  ->", txt[:3000])
                if res.is_error:
                    print("  !! isError = True")
                return

            # 默认轻量探测
            for name, args in (("storyboard_health", {}), ("job_list", {})):
                print("\n== tools/call %s ==" % name)
                try:
                    res = await s.call_tool(name, args)
                    for c in res.content:
                        txt = getattr(c, "text", None)
                        if txt:
                            print("  ->", txt[:1500])
                    if res.is_error:
                        print("  !! is_error = True")
                except Exception as e:
                    print("  !! 调用异常:", type(e).__name__, str(e)[:300])


if __name__ == "__main__":
    asyncio.run(main())
