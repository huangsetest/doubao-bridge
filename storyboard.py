# -*- coding: utf-8 -*-
"""文案 → 分镜视频 工作流（storyboard pipeline）。

把一段文案变成「角色四视图 + 场景图 + 分镜提示词 → 豆包视频」的完整链路。
复用 doubao-bridge 里已跑通的生图驱动（doubao_cdp_driver）和豆包视频驱动
（doubao_video_driver），全部走已登录的豆包网页版，不消耗 API 额度。

流程（5 步）：
  1. 输入一段文案
  2. 根据文案生成角色四视图：一张图内含 4 个角度（半身特写 50% + 正面/侧面/背面三视图）
  3. 生成场景图
  4. 把文案拆分为 1-2 段 10s 分镜提示词（LLM 语义拆分，脚本用 --shots 接收）
  5. 把角色图 + 场景图 + 分镜提示词 交给豆包生成视频（Seedance 2.0 Mini）

⚠️ 多标签页坑（2026-12-19 实测修正）：
  豆包生图可能在多个标签页里渲染结果（场景/人物各开一个、或豆包自动新开 tab）。
  `doubao_cdp_driver._imgs` 只查**当前 tab**，会漏掉别的标签页里的成图。
  本脚本生成后**扫描所有 doubao 标签页**收集 rc_gen_image 新增图，而不是只看当前 tab。

CLI 子命令：
  health                          检查豆包生图/生视频驱动是否就绪
  character  --文案                生成角色四视图拼版图
  scene      --文案                生成场景图
  split      --文案                规则化降级拆分（真正语义拆分由 LLM 完成）
  video      --shots "…||…" --角色图 X --场景图 Y   生成豆包视频
  all        --文案 --shots "…||…"  跑完整 5 步（角色图→场景图→视频）
"""
import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import doubao_cdp_driver as IMG
import doubao_video_driver as VID
import quark_cdp as cdp

OUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "storyboard_out")
os.makedirs(OUT_DIR, exist_ok=True)

VIDEO_MODEL = os.environ.get("STORYBOARD_VIDEO_MODEL", "Seedance 2.0 Mini")
VIDEO_DURATION = int(os.environ.get("STORYBOARD_VIDEO_DURATION", "10"))
VIDEO_RATIO = os.environ.get("STORYBOARD_VIDEO_RATIO", "9:16")

CHARACTER_TEMPLATE = (
    "{desc}。角色设定四视图拼版，一张图内并排展示4个角度："
    "左一为半身特写（画面景别50%，突出面部表情与神态），"
    "左二为全身正面视图，右二为全身侧面视图，右一为全身背面视图。"
    "同一角色、同一套服装，四个角度形象完全一致，纯色背景，"
    "动漫/写实插画风格，人物全身完整，光线均匀，参考设定图。"
)

SCENE_TEMPLATE = (
    "{desc}。电影感场景概念图，广角镜头，环境氛围与时间氛围明确，"
    "构图有纵深感，适合作为视频背景，无人物，9:16 竖版构图。"
)


def _log(*a):
    print(*a, flush=True)


def _ts():
    return time.strftime("%Y%m%d_%H%M%S")


def _dl(url_or_urls, name, tab=None):
    """下载成品图到本地。优先取大图版本（cgen_lwm3）。

    ⚠️ 2026-12-19 实测：豆包图片 CDN URL 必须带完整 query 签名
    （lk3s/x-expires/x-signature）才能下载，否则 403。
    现在 _tab_imgs 返回的就是**完整签名 URL**，裸 HTTP + 正确 referer 即可下载。
    url_or_urls 可以是单个 URL 或候选 URL 列表——逐个尝试，第一个成功即用
    （防止选到过期签名/缩略图而 403）。
    tab 参数保留备用（页面 canvas 兜底），通常用不到。
    """
    import urllib.request
    urls = [url_or_urls] if isinstance(url_or_urls, str) else list(url_or_urls)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    last_err = None
    for raw in urls:
        dl_url = raw.replace("cthumb_lwm3", "cgen_lwm3")
        ext = ".png" if ".png" in dl_url.split("?")[0] else ".jpg"
        path = os.path.join(OUT_DIR, name + ext)
        req = urllib.request.Request(dl_url, headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
            "Referer": "https://www.doubao.com/"})
        try:
            with opener.open(req, timeout=60) as r, open(path, "wb") as f:
                f.write(r.read())
            _log("  已下载 %s (%d KB)" % (os.path.basename(path), os.path.getsize(path) // 1024))
            return path
        except Exception as e:  # noqa: BLE001
            last_err = e
            _log("  候选下载失败(%s)，换下一个" % str(e)[:50])
            continue
    raise RuntimeError("所有候选图 URL 下载失败: %s" % last_err)


# ---------------------------------------------------------------- 多标签页扫描

def _doubao_tabs():
    """当前所有豆包标签页 target 列表。"""
    try:
        return [t for t in cdp.targets()
                if t.get("type") == "page" and "doubao.com/chat" in (t.get("url") or "")]
    except Exception:  # noqa: BLE001
        return []


def _tab_imgs(tab):
    """查某个 tab 里的豆包成品图（rc_gen_image），按 hash 去重，保留完整签名 URL。

    ⚠️ 豆包成品图有两种后缀：cthumb_lwm3(384px 缩略图) / cgen_lwm3(1536px 大图)，
    同一张图的 URL hash 相同。这里以 hash 为键，若同时出现两种则取 cgen 大图。
    ⚠️ 关键：必须保留**完整 URL（含 query 签名 lk3s/x-expires/x-signature）**，
    否则下载时 403。只按 hash 去重（不同 tab 同一张图 query 不同）。
    返回 {完整URL(含签名)} 的 set。
    """
    try:
        arr = json.loads(tab.eval(
            "JSON.stringify([...document.querySelectorAll('img')]"
            ".filter(x=>(x.src||'').includes('rc_gen_image'))"
            ".map(x=>({src:(x.currentSrc||x.src||''), w:x.naturalWidth||0}))"
            ".filter(x=>x.w>200))"))
    except Exception:  # noqa: BLE001
        return set()
    out = {}
    for it in arr:
        src = it["src"]
        # hash 取 rc_gen_image/ 后的文件名主体（去掉 query）
        base = src.split("?")[0]
        h = base
        for marker in ("rc_gen_image/",):
            if marker in base:
                h = base.split(marker, 1)[1]
                break
        # 优先保留 cgen_lwm3 大图（完整 URL 含签名）
        if h not in out or "cgen_lwm3" in src:
            out[h] = src
    return set(out.values())


def _scan_all_imgs():
    """扫描**所有**豆包标签页，收集全部 rc_gen_image 图 URL。

    ⚠️ 这是本脚本相对 doubao_cdp_driver 的关键增强：驱动只查当前 tab，
    豆包可能在多个标签页里渲染结果，必须全部扫一遍才不会漏。
    返回 {url: 归一化url, tab: tab对象} 的映射。
    """
    found = {}
    for t in _doubao_tabs():
        try:
            tab = cdp.Tab(t["webSocketDebuggerUrl"], timeout=10)
        except Exception:  # noqa: BLE001
            continue
        try:
            for u in _tab_imgs(tab):
                found[u] = {"url": u, "tab": tab, "target": t["id"]}
        except Exception:  # noqa: BLE001
            pass
    return found


def _gen_image_multitab(prompt, ratio=None, timeout=300, log=_log):
    """生成一张图，并**扫描所有豆包标签页**确认结果（而非只查当前 tab）。

    流程：拿/建豆包 tab → 开新对话 → 进图片模式 → 记录所有tab基线图 →
          填词提交 → 轮询扫描所有tab找新增图 → 返回 (url, tab)。
    """
    tab, tid = IMG._tab(log)
    IMG._new_chat(tab, log)
    mode = IMG._enter_image_mode(tab, log)
    log("  豆包：图片生成模式 %s" % mode)
    if ratio:
        st = IMG._set_ratio(tab, ratio, log)
        log("  豆包：比例 %s" % st)
        if str(st).startswith("NO_CTRL"):
            log("  豆包：比例靠提示词语义控制（新版 UI 无比例下拉，非故障）")

    # 基线：扫所有豆包标签页的已有图
    base = set(_scan_all_imgs().keys())
    log("  豆包：多标签页基线图 %d 张（%d 个豆包 tab）" % (len(base), len(_doubao_tabs())))

    IMG._fill_and_send(tab, prompt, log)

    t0 = time.time()
    while time.time() - t0 < timeout:
        time.sleep(3)
        # 错误检测（用当前 tab 的尾部文案）
        body = IMG._tail(tab)
        err = IMG._check_error(body) if hasattr(IMG, "_check_error") else None
        if err and time.time() - t0 > 8:
            raise RuntimeError("豆包返回错误: %s | %s" % (err, body[-120:].replace("\n", "/")))
        # 扫描所有豆包标签页找新增图
        all_now = _scan_all_imgs()
        new = set(all_now.keys()) - base
        if new:
            time.sleep(2)
            # 重新扫描一次（等大图加载稳定），并收集所有候选 cgen 大图 URL
            all_now = _scan_all_imgs()
            new = set(all_now.keys()) - base
            # 候选：优先 cgen 大图，其次全部
            cgen = [u for u in new if "cgen_lwm3" in u and "x-signature=" in u]
            cands = cgen or [u for u in new if "cgen_lwm3" in u] or list(new)
            # 当前生成 tab 里的候选排前面（最相关）
            cands.sort(key=lambda u: 0 if all_now.get(u, {}).get("target") == tid else 1)
            log("  豆包：出图 %d 张（%.0fs，多标签页扫描命中，候选 %d）"
                % (len(new), time.time() - t0, len(cands)))
            return cands, all_now[cands[0]]["tab"], list(new)
    raise RuntimeError("豆包生成超时 %ds（多标签页扫描未见新增图）" % timeout)


def _gen_image_single(prompt, ratio=None, log=_log):
    """兼容入口：直接用驱动 generate()，返回第一个 URL。"""
    urls = IMG.generate(prompt, ratio=ratio, image_mode=True, log=log)
    if not urls:
        raise RuntimeError("豆包生图未出图")
    return urls[0]


# ---------------------------------------------------------------- 子命令

def cmd_health(args):
    img = IMG.ready()
    vid = VID.ready()
    _log(json.dumps({"image": img, "video": vid}, ensure_ascii=False))
    ok = img.get("logged_in") and vid.get("logged_in")
    _log("豆包生图/生视频：%s" % ("就绪" if ok else "未就绪"))
    return 0 if ok else 1


def cmd_character(args):
    desc = args.文案 or args.prompt or ""
    if not desc:
        _log("缺少文案（--文案）")
        return 2
    prompt = CHARACTER_TEMPLATE.format(desc=desc)
    _log("角色四视图：生成中（豆包生图，多标签页扫描，约 30-120s）")
    url, tab, _all = _gen_image_multitab(prompt, ratio="9:16", log=_log)
    p = _dl(url, "character_%s" % _ts(), tab=tab)
    _log("角色四视图完成：%s" % p)
    print(json.dumps({"character": p, "urls": url}, ensure_ascii=False))
    return 0


def cmd_scene(args):
    desc = args.文案 or args.prompt or ""
    if not desc:
        _log("缺少文案（--文案）")
        return 2
    prompt = SCENE_TEMPLATE.format(desc=desc)
    _log("场景图：生成中（豆包生图，多标签页扫描，约 30-120s）")
    url, tab, _all = _gen_image_multitab(prompt, ratio="9:16", log=_log)
    p = _dl(url, "scene_%s" % _ts(), tab=tab)
    _log("场景图完成：%s" % p)
    print(json.dumps({"scene": p, "urls": url}, ensure_ascii=False))
    return 0


def cmd_split(args):
    import re
    text = args.文案 or ""
    if not text:
        _log("缺少文案（--文案）")
        return 2
    sents = [s.strip() for s in re.split(r"[。！？!?\n]+", text) if s.strip()]
    if not sents:
        sents = [text.strip()]
    n = args.n or 2
    if len(sents) <= n:
        shots = sents[:n]
    else:
        per = (len(sents) + n - 1) // n
        shots = ["，".join(sents[i:i + per]) for i in range(0, len(sents), per)][:n]
    print(json.dumps({"shots": shots}, ensure_ascii=False))
    return 0


def cmd_video(args):
    shots = args.shots or ""
    if not shots:
        _log("缺少分镜提示词（--shots，多段用 || 分隔）")
        return 2
    refs = [p for p in (args.角色图, args.场景图) if p and os.path.exists(p)]
    if not refs:
        _log("缺少参考图（--角色图 / --场景图）")
        return 2
    segs = [s.strip() for s in shots.split("||") if s.strip()]
    results = []
    for idx, seg in enumerate(segs, 1):
        _log("分镜 %d/%d：%s" % (idx, len(segs), seg))
        prompt = seg
        if "第1张图" not in prompt and "第2张图" not in prompt:
            prompt = seg + "（参考第1张图的人物与第2张图的场景）"
        outs = VID.generate_video(prompt, refs=refs, duration=VIDEO_DURATION,
                                  ratio=VIDEO_RATIO, model=VIDEO_MODEL, log=_log)
        if not outs:
            _log("分镜 %d：未产出视频" % idx)
            continue
        data, _ext = outs[0]
        path = os.path.join(OUT_DIR, "shot_%s_%d.mp4" % (_ts(), idx))
        with open(path, "wb") as f:
            f.write(data)
        _log("分镜 %d 视频：%s (%.2f MB)" % (idx, path, len(data) / 1048576.0))
        results.append(path)
    if not results:
        _log("视频生成：全部失败")
        return 1
    print(json.dumps({"videos": results}, ensure_ascii=False))
    return 0


def cmd_all(args):
    desc = args.文案 or ""
    shots = args.shots or ""
    if not desc:
        _log("缺少文案（--文案）")
        return 2
    if not shots:
        _log("缺少分镜提示词（--shots）")
        return 2

    # Step 2: 角色四视图（多标签页扫描）
    _log("== Step 2 角色四视图 ==")
    cp = CHARACTER_TEMPLATE.format(desc=desc)
    url, tab, _all = _gen_image_multitab(cp, ratio="9:16", log=_log)
    char = _dl(url, "character_%s" % _ts(), tab=tab)
    _log("角色四视图：%s" % char)

    # Step 3: 场景图（多标签页扫描）
    _log("== Step 3 场景图 ==")
    sp = SCENE_TEMPLATE.format(desc=desc)
    url2, tab2, _all2 = _gen_image_multitab(sp, ratio="9:16", log=_log)
    scene = _dl(url2, "scene_%s" % _ts(), tab=tab2)
    _log("场景图：%s" % scene)

    # Step 5: 豆包视频（步骤4 分镜提示词已由 LLM 拆好，--shots 传入）
    _log("== Step 5 豆包视频 ==")
    refs = [char, scene]
    segs = [s.strip() for s in shots.split("||") if s.strip()]
    videos = []
    for idx, seg in enumerate(segs, 1):
        prompt = seg
        if "第1张图" not in prompt and "第2张图" not in prompt:
            prompt = seg + "（参考第1张图的人物与第2张图的场景）"
        _log("分镜 %d/%d：%s" % (idx, len(segs), seg))
        outs = VID.generate_video(prompt, refs=refs, duration=VIDEO_DURATION,
                                  ratio=VIDEO_RATIO, model=VIDEO_MODEL, log=_log)
        if not outs:
            _log("分镜 %d：未产出视频" % idx)
            continue
        data, _ext = outs[0]
        path = os.path.join(OUT_DIR, "shot_%s_%d.mp4" % (_ts(), idx))
        with open(path, "wb") as f:
            f.write(data)
        _log("分镜 %d 视频：%s (%.2f MB)" % (idx, path, len(data) / 1048576.0))
        videos.append(path)
    if not videos:
        _log("视频生成失败")
        return 1
    print(json.dumps({"character": char, "scene": scene, "videos": videos},
                     ensure_ascii=False))
    return 0


def main():
    ap = argparse.ArgumentParser(description="文案→分镜视频 工作流")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("health", help="检查豆包生图/生视频驱动")
    p.set_defaults(fn=cmd_health)

    p = sub.add_parser("character", help="生成角色四视图拼版图")
    p.add_argument("--文案", default="")
    p.add_argument("--prompt", default="")
    p.set_defaults(fn=cmd_character)

    p = sub.add_parser("scene", help="生成场景图")
    p.add_argument("--文案", default="")
    p.add_argument("--prompt", default="")
    p.set_defaults(fn=cmd_scene)

    p = sub.add_parser("split", help="规则化降级拆分分镜（LLM 语义拆分由 WorkBuddy 完成）")
    p.add_argument("--文案", default="")
    p.add_argument("-n", type=int, default=2)
    p.set_defaults(fn=cmd_split)

    p = sub.add_parser("video", help="豆包视频（角色图+场景图+分镜提示词）")
    p.add_argument("--shots", default="")
    p.add_argument("--角色图", default="")
    p.add_argument("--场景图", default="")
    p.set_defaults(fn=cmd_video)

    p = sub.add_parser("all", help="跑完整 5 步")
    p.add_argument("--文案", default="")
    p.add_argument("--shots", default="")
    p.set_defaults(fn=cmd_all)

    args = ap.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
