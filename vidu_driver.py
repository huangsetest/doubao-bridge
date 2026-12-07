# -*- coding: utf-8 -*-
"""Vidu（vidu.cn）网页生图 / 生视频驱动 —— 裸 CDP 版。

页面：
- 图：https://www.vidu.cn/create/text2image （参考生图 / 文生图片）
- 视频：https://www.vidu.cn/create/img2video （图生视频 / 文生视频）

2026-12-07 实测：
- 顶部礼物图标打开「免费获得积分」，里面是任务积分，没有每日签到按钮；
  驱动每次生成前都会 `daily_credits.claim_vidu()` 检查明确的领取按钮。
- 提示词是 textarea；参考图 input[type=file][accept*=image/jpeg]。
- 生图比例 16:9 / 9:16 / 1:1 / 4:3 / 3:4；质量 1080p / 2K / 4K。
- 生视频质量 540p / 720p / 1080p / 2K / 4K；模型 Vidu Q4 预览版。
- 出片用「基线差集」抓新出现的 img/video，避免把历史作品当成新结果。
"""
import json
import os
import re
import time
import urllib.request

import daily_credits
import quark_cdp as cdp

HOME_IMAGE = "https://www.vidu.cn/create/text2image"
HOME_VIDEO = "https://www.vidu.cn/create/img2video"

LOAD_TIMEOUT = 90
IMAGE_TIMEOUT = 600
VIDEO_TIMEOUT = 1200

SEND_TEXT = "创作"
DEFAULT_IMAGE_MODEL = "全能 Image 2.6 Pro"
DEFAULT_VIDEO_MODEL = "Vidu Q4 预览版"
DEFAULT_TEXT_VIDEO_MODEL = "Vidu Q2"
RATIO_VALUES = ("16:9", "9:16", "1:1", "4:3", "3:4")
IMAGE_RES = ("1080p", "2K", "4K")
VIDEO_RES = ("540p", "720p", "1080p", "2K", "4K")


def _js(tab, expr):
    return tab.eval(expr)


def _bring(tab):
    try:
        tab.send("Page.bringToFront")
        tab.send("Emulation.setFocusEmulationEnabled", enabled=True)
    except Exception:  # noqa: BLE001
        pass


def _is_vidu(t):
    return t.get("type") == "page" and "vidu.cn/create" in (t.get("url") or "")


def _wait_ready(tab, timeout=LOAD_TIMEOUT):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            ok = _js(tab, "(()=>!!document.querySelector('textarea')"
                          "&&[...document.querySelectorAll('button')]"
                          ".some(b=>(b.innerText||'').trim().startsWith('创作')))()")
            if ok:
                time.sleep(1.0)
                return True
        except Exception:  # noqa: BLE001
            pass
        time.sleep(1.2)
    return False


def _tab(mode, log=print):
    want = HOME_VIDEO if mode == "video" else HOME_IMAGE
    cands = [t for t in cdp.targets() if _is_vidu(t)]
    t = cands[0] if cands else None
    if not t:
        t = cdp.new_tab(want)
    tab = cdp.Tab(t["webSocketDebuggerUrl"], timeout=40)
    _bring(tab)
    cur = str(_js(tab, "location.href") or "")
    if cur.rstrip("/") != want.rstrip("/"):
        log("  vidu：导航到 %s（原 %s）" % (mode, cur[:70]))
        tab.send("Page.navigate", url=want)
    if not _wait_ready(tab):
        raise RuntimeError("Vidu 页面未就绪（未登录或加载失败）")
    daily_credits.claim_vidu(tab, log)
    _bring(tab)
    return tab


def _click_text(tab, text, tags=("button",), exact=True):
    sel = ",".join(json.dumps(t) for t in tags)
    op = "===" if exact else ".includes"
    return _js(tab, "(()=>{const es=[...document.querySelectorAll(%s)]"
                    ".filter(e=>e.offsetParent!==null"
                    "&&!e.disabled&&(e.innerText||'').trim()%s%s);"
                    "if(!es.length)return false;es[0].click();return true})()"
               % (sel, op, json.dumps(text)))


def _set_mode(tab, name, log):
    if not name:
        return
    if _click_text(tab, name):
        log("  vidu：模式 -> %s" % name)
        time.sleep(2.0)
    else:
        log("  vidu：模式 %s 未找到（用当前模式）" % name)


def _set_model(tab, want, log):
    if not want:
        return
    r = _js(tab, "(()=>{const bs=[...document.querySelectorAll('[role=combobox]')]"
                 ".filter(e=>e.offsetParent!==null);"
                 "const b=bs.find(e=>/Vidu Q|Image|全能/.test(e.innerText||''));"
                 "if(!b)return 'NO';b.click();return 'OK'})()")
    if r != "OK":
        log("  vidu：模型组合框未找到")
        return
    time.sleep(1.2)
    ok = _js(tab, "(()=>{const opts=[...document.querySelectorAll('[role=option]')]"
                  ".filter(e=>e.offsetParent!==null);"
                  "const it=opts.find(e=>(e.innerText||'').trim().startsWith(%s));"
                  "if(!it)return false;it.click();return true})()" % json.dumps(want))
    log("  vidu：模型 %s -> %s" % (want, "OK" if ok else "当前档位无此模型"))
    _js(tab, "document.body.click()")
    time.sleep(0.6)


def _fill(tab, prompt, log):
    r = _js(tab, "(()=>{const e=[...document.querySelectorAll('textarea')]"
                 ".find(x=>x.offsetParent!==null);if(!e)return 'NO';"
                 "e.focus();return 'OK'})()")
    if r != "OK":
        return False
    time.sleep(0.3)
    for typ in ("keyDown", "keyUp"):
        tab.send("Input.dispatchKeyEvent", type=typ, key="a", code="KeyA",
                 windowsVirtualKeyCode=65, nativeVirtualKeyCode=65, modifiers=2)
    for typ in ("keyDown", "keyUp"):
        tab.send("Input.dispatchKeyEvent", type=typ, key="Backspace", code="Backspace",
                 windowsVirtualKeyCode=8, nativeVirtualKeyCode=8)
    time.sleep(0.3)
    tab.send("Input.insertText", text=prompt)
    time.sleep(0.8)
    got = str(_js(tab, "(()=>{const e=[...document.querySelectorAll('textarea')]"
                       ".find(x=>x.offsetParent!==null);return e?e.value||'':''})()") or "")
    log("  vidu：填词 %s len=%d" % ("OK" if got else "空", len(got)))
    return bool(got)


def _set_combo(tab, group, want, log):
    """group=ratio|resolution，按当前 combobox 文本识别是哪一组。"""
    if not want:
        return
    vals = RATIO_VALUES if group == "ratio" else IMAGE_RES + VIDEO_RES
    want = str(want).strip()
    if group == "resolution":
        want = want.upper().replace("P", "p") if want.upper().endswith("P") else want
    idx = _js(tab, "(()=>{const bs=[...document.querySelectorAll('[role=combobox]')]"
                   ".filter(e=>e.offsetParent!==null);"
                   "const vals=%s;const i=bs.findIndex(b=>vals.some(v=>(b.innerText||'').includes(v)));"
                   "if(i<0)return -1;bs[i].click();return i})()" % json.dumps(list(vals)))
    if idx is False or idx is None or idx == -1:
        log("  vidu：%s 组合框未找到" % group)
        return
    time.sleep(1.0)
    ok = _js(tab, "(()=>{const opts=[...document.querySelectorAll('[role=option]')]"
                  ".filter(e=>e.offsetParent!==null);"
                  "const it=opts.find(e=>((e.innerText||'').trim()===%s)"
                  "||(e.innerText||'').trim().startsWith(%s));"
                  "if(!it)return false;it.click();return true})()" % (json.dumps(want), json.dumps(want)))
    log("  vidu：%s %s -> %s" % (group, want, "OK" if ok else "未找到"))
    _js(tab, "document.body.click()")
    time.sleep(0.6)


def _ref_count(tab):
    try:
        return int(_js(tab, "String(document.querySelectorAll('img[src^=\"blob:\"]').length)") or 0)
    except Exception:  # noqa: BLE001
        return 0


def _upload_refs(tab, refs, log):
    if not refs:
        return 0
    tab.send("DOM.enable")
    ok = 0
    for p in refs[:3]:
        try:
            doc = tab.send("DOM.getDocument", depth=-1, pierce=True)
            node = tab.send("DOM.querySelector", nodeId=doc["root"]["nodeId"],
                            selector="input[type=file][accept*='image/jpeg']")
            nid = (node or {}).get("nodeId")
            if not nid:
                log("  vidu：找不到参考图 input")
                break
            tab.send("DOM.setFileInputFiles", files=[str(p)], nodeId=nid)
            log("  vidu：参考图已塞入 %s" % os.path.basename(str(p)))
            ok += 1
            time.sleep(2.5)
        except Exception as e:  # noqa: BLE001
            log("  vidu：参考图失败 %s" % e)
    log("  vidu：参考图区 blob 计数 %d" % _ref_count(tab))
    return ok


def _send(tab, log):
    r = _js(tab, "(()=>{const bs=[...document.querySelectorAll('button')]"
                 ".filter(e=>e.offsetParent!==null&&!e.disabled);"
                 "if(bs.some(e=>/积分不足/.test(e.innerText||'')))return 'QUOTA';"
                 "const b=bs.find(e=>(e.innerText||'').trim().startsWith(%s));"
                 "if(!b)return 'NO';b.click();return 'OK'})()" % json.dumps(SEND_TEXT))
    log("  vidu：点创作 %s" % r)
    if r == "QUOTA":
        raise RuntimeError("Vidu：积分不足，请先领取每日免费积分或换低价模型")
    return r == "OK"


def _err(tab):
    try:
        t = str(_js(tab, "document.body.innerText") or "")[-700:]
        for h in ("积分不足", "余额不足", "生成失败", "内容违规", "服务异常", "创作失败"):
            if h in t:
                return h
    except Exception:  # noqa: BLE001
        pass
    return ""


def _snapshot(tab, kind):
    if kind == "image":
        expr = ("JSON.stringify([...document.querySelectorAll('img')]"
                ".map(i=>i.getAttribute('src')||'')"
                ".filter(s=>s.startsWith('http')&&/files-aliyun\\.vidu\\.cn\\/infer\\//.test(s)))")
    else:
        expr = r"""JSON.stringify([...document.querySelectorAll('video,video source,a[href]')]
          .map(e=>e.tagName==='A'?(e.getAttribute('href')||''):
               (e.getAttribute('src')||''))
          .filter(s=>s.startsWith('http')&&/\.mp4/i.test(s)))"""
    try:
        return set(json.loads(_js(tab, expr) or "[]"))
    except Exception:  # noqa: BLE001
        return set()


def _wait_result(tab, kind, before, timeout, log):
    t0 = time.time()
    while time.time() - t0 < timeout:
        time.sleep(6)
        e = _err(tab)
        if e:
            raise RuntimeError("Vidu：" + e)
        new = sorted(_snapshot(tab, kind) - before)
        if new:
            log("  vidu：出片（%.0fs）" % (time.time() - t0))
            return [u for u in new if not u.startswith("data:")]
    raise RuntimeError("Vidu：等待结果超时 %ds" % timeout)


def download(url):
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Referer": "https://www.vidu.cn/"})
    with urllib.request.urlopen(req, timeout=180) as r:
        return r.read()


def generate_image(prompt, refs=None, ratio="16:9", resolution="1080p",
                   n=1, timeout=IMAGE_TIMEOUT, log=print):
    refs = [str(p) for p in (refs or []) if p]
    tab = _tab("image", log)
    _set_mode(tab, "参考生图" if refs else "文生图片", log)
    _set_model(tab, os.environ.get("VIDU_IMAGE_MODEL", DEFAULT_IMAGE_MODEL), log)
    _set_combo(tab, "ratio", ratio, log)
    _set_combo(tab, "resolution", resolution, log)
    if refs:
        _upload_refs(tab, refs, log)
    before = _snapshot(tab, "image")
    if not _fill(tab, prompt, log):
        raise RuntimeError("Vidu 生图：提示词没填进去")
    if not _send(tab, log):
        raise RuntimeError("Vidu 生图：创作按钮不可用")
    return _wait_result(tab, "image", before, timeout, log)


def generate_video(prompt, refs=None, ratio="16:9", resolution="1080p",
                   duration=4, timeout=VIDEO_TIMEOUT, log=print):
    refs = [str(p) for p in (refs or []) if p]
    tab = _tab("video", log)
    _set_mode(tab, "图生视频" if refs else "文生视频", log)
    want_model = os.environ.get("VIDU_VIDEO_MODEL") or (DEFAULT_VIDEO_MODEL if refs else DEFAULT_TEXT_VIDEO_MODEL)
    _set_model(tab, want_model, log)
    _set_combo(tab, "ratio", ratio, log)
    _set_combo(tab, "resolution", resolution, log)
    if refs:
        _upload_refs(tab, refs, log)
    before = _snapshot(tab, "video")
    if not _fill(tab, prompt, log):
        raise RuntimeError("Vidu 视频：提示词没填进去")
    if not _send(tab, log):
        raise RuntimeError("Vidu 视频：创作按钮不可用")
    return _wait_result(tab, "video", before, timeout, log)


def ready():
    try:
        tab = _tab("video")
        return {"cdp": True,
                "url": str(_js(tab, "location.href") or "")[:120],
                "textarea": bool(_js(tab, "!!document.querySelector('textarea')")),
                "send": bool(_js(tab, "[...document.querySelectorAll('button')].some(b=>(b.innerText||'').trim()==='创作')"))}
    except Exception as e:  # noqa: BLE001
        return {"cdp": False, "error": str(e)}
