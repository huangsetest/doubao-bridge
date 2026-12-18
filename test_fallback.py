# -*- coding: utf-8 -*-
"""验证 豆包 → 千问 自动回退链路。

判断标准（不依赖千问是否真有积分）：
  1. 豆包抛「额度用尽」→ 立即可见日志「判定额度/权限不可用 → 切千问」
  2. `_DOUBAO_DEAD` 被置位（10 分钟内不再试豆包）
  3. 千问被真正调用起来（日志里有「已连接 tab / 参考图规整 / 模型 = HappyHorse」）
  4. 千问若因积分不足失败 → 最终错误里两家原因都在，且不覆盖豆包标记

千问积分不足属于**账号余额问题**，不计入链路缺陷。
"""
import os
import sys
import time

sys.path.insert(0, r"C:/doubao-bridge")
os.environ.setdefault("CDP_PORT", "9333")

import mcp_server as S  # noqa: E402

OUT = r"C:/doubao-bridge/storyboard_out"
CHAR = OUT + "/character_20261219_022658.png"
SCENE = OUT + "/scene_20261219_024524.png"

FAKE_PROMPT = ("让参考图中的人物在参考图的场景里缓缓走近镜头，"
               "风雪飘落，围巾轻摆，眼神坚定地望向镜头。电影感，冷蓝色调。")


def fake_doubao(prompt, refs=None, duration=5, ratio="9:16", model=None, log=print, **kw):
    log("豆包：模拟调用 —— 今日视频生成免费额度已用完")
    raise RuntimeError("豆包：今日视频生成免费额度已用完，请明天再试")


def main():
    m = S._mods()
    real_dv = m["DVID"].generate_video
    m["DVID"].generate_video = fake_doubao
    print("已注入豆包假失败（额度用尽），走 auto 引擎…\n")

    jid = S._new_job("video", "回退链路验证")
    print("job_id =", jid)
    S._run_async(jid, lambda j: S._gen_video_one(
        j, FAKE_PROMPT, [CHAR, SCENE], 5, "9:16", "Seedance 2.0 Mini", "auto"))

    last_len = 0
    t0 = time.time()
    while time.time() - t0 < 900:
        time.sleep(8)
        j = S._JOBS.get(jid, {})
        logs = j.get("progress") or []
        for line in logs[last_len:]:
            print("  ", line[:170])
        last_len = len(logs)
        if j.get("status") in ("done", "failed"):
            err = j.get("error") or ""
            print("\n" + "=" * 62)
            print("状态        :", j.get("status"), "| 耗时 %.0fs" % (time.time() - t0))
            print("产物        :", (j.get("result") or {}).get("file"))
            print("-" * 62)
            ok_switch = any("切千问" in x for x in logs)
            ok_dead = S._doubao_dead()
            ok_qw = any("千问：已连接 tab" in x for x in logs)
            both = ("doubao:" in err) and ("qianwen:" in err)
            print("[1] 额度错误触发切换     :", "✅" if ok_switch else "❌")
            print("[2] 豆包被标记不可用     :", "✅" if ok_dead else "❌", "|", S._DOUBAO_DEAD["reason"][:50])
            print("[3] 千问被真正调用       :", "✅" if ok_qw else "❌")
            print("[4] 失败时两家原因都带回 :", "✅" if both or j.get("status") == "done" else "❌")
            if j.get("status") == "done":
                print("[+] 千问成功产出视频     : ✅", j["result"])
            else:
                blocked = "积分不足" in err
                print("[!] 千问失败原因         :",
                      ("积分不足（账号余额问题，非链路缺陷）" if blocked else err[:160]))
            print("=" * 62)
            break
    m["DVID"].generate_video = real_dv


if __name__ == "__main__":
    main()
