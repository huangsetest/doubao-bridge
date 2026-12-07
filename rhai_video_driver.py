# -*- coding: utf-8 -*-
"""RunningHub **国际站** Runow 视频驱动（runninghub.ai）。

与 `runow_video_driver.py`（.cn）同构，但账号/积分/CDN 独立。
页面：https://www.runninghub.ai/runow/home?mode=video

2026-12-07 实测：
- 默认免费模型 `Minimax H3-RH Enhanced`，页面标注「免费」。
- 编辑器 `.qcv2-hero-mention-editor`，发送 `.qcv2-composer-button.is-send`。
- 参数 chip `.qcv2-hero-chip.is-params`，比例/质量按钮要用 JS .click()（坐标点击不生效）。
- 参考图用 `input[data-qcv2-local-reference-input]` 直塞。
- 出片在 `<video><source src>`，CDN 多为 rh-hk-qc-files.xiaoyaoyou.com/qc/archive/*.mp4。
- 生成前调用 `daily_credits.claim_rhai()` 检查/领取每日免费积分。
"""
import json
import os
import time
import urllib.request

import daily_credits
import quark_cdp as cdp

HOME_URL = "https://www.runninghub.ai/runow/home?mode=video"
DEFAULT_MODEL = "Minimax H3-RH Enhanced"
LOAD_TIMEOUT = 90
GEN_TIMEOUT = 1200

EDITOR = ".qcv2-hero-mention-editor"
SEND = ".qcv2-composer-button.is-send"
MODEL_CHIP = ".qcv2-hero-chip.is-model"
MODEL_PANEL = ".qcv2-model-dropdown"
PARAMS_CHIP = ".qcv2-hero-chip.is-params"
PARAMS_PANEL = ".qcv2-panel-params"
REF_INPUT = "input[data-qcv2-local-reference-input]"

_RATIO_MAP = {
    "16:9": "16:9 (Widescreen)", "9:16": "9:16 (Portrait Widescreen)",
    "1:1": "1:1 (Square)", "4:3": "4:3 (Standard)",
    "3:4": "3:4 (Portrait Standard)", "2:3": "2:3 (Portrait Photo)",
    "3:2": "3:2 (Photo)", "21:9": "21:9 (Ultrawide)", "auto": "Auto",
}


def _js(tab, expr):
    return tab.eval(expr)


def _rect_js(tab, finder):
    r = _js(tab, "JSON.stringify((()=>{const e=%s;if(!e)return null;"
                 "const b=e.getBoundingClientRect();"
                 "if(b.width<2||b.height<2)return null;"
                 "return {x:b.x+b.width/2,y:b.y+b.height/2}})())" % finder)
    return json.loads(r) if r and r not in ("null", "") else None


def _click_xy(tab, x, y):
    tab.send("Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y)
    time.sleep(0.12)
    tab.send("Input.dispatchMouseEvent", type="mousePressed", x=x, y=y, button="left", clickCount=1)
    time.sleep(0.05)
    tab.send("Input.dispatchMouseEvent", type="mouseReleased", x=x, y=y, button="left", clickCount=1)


def _click(tab, finder, wait=0.8):
    r = _rect_js(tab, finder)
    if not r:
        return False
    _click_xy(tab, r["x"], r["y"])
    time.sleep(wait)
    return True


def _click_text_js(tab, text, selector="button", panel=None):
    scope = "document" if not panel else "document.querySelector(%s)" % json.dumps(panel)
    r = _js(tab, "(()=>{const es=[...%s.querySelectorAll(%s)]"
                 ".filter(e=>e.offsetParent!==null&&(e.innerText||'').trim()===%s);"
                 "if(!es.length)return false;es[es.length-1].click();return true})()"
             % (scope, json.dumps(selector), json.dumps(text)))
    return bool(r)


def _click_param_js(tab, group_label, text):
    """只在指定参数组里点按钮，避免 .ai 站多出一个 resolution 组时点错。"""
    r = _js(tab, "(()=>{const g=[...document.querySelectorAll('%s .qcv2-panel-param')]"
                 ".find(e=>(e.innerText||'').trim().indexOf(%s)===0);"
                 "if(!g)return false;const b=[...g.querySelectorAll('button')]"
                 ".find(e=>(e.innerText||'').trim()===%s);"
                 "if(!b)return false;b.click();return true})()"
             % (PARAMS_PANEL, json.dumps(group_label), json.dumps(text)))
    return bool(r)


def _bring(tab):
    try:
        tab.send("Page.bringToFront")
        tab.send("Emulation.setFocusEmulationEnabled", enabled=True)
    except Exception:  # noqa: BLE001
        pass


def _wait_ready(tab, timeout=LOAD_TIMEOUT):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            if _js(tab, "(()=>!!document.querySelector('%s'))()" % EDITOR):
                time.sleep(1.2)
                return True
        except Exception:  # noqa: BLE001
            pass
        time.sleep(1.5)
    return False


def _is_rhai(t):
    return t.get("type") == "page" and "runninghub.ai" in (t.get("url") or "")


def _tab(log=print):
    cands = [t for t in cdp.targets() if _is_rhai(t)]
    t = cands[0] if cands else None
    if not t:
        t = cdp.new_tab(HOME_URL)
    tab = cdp.Tab(t["webSocketDebuggerUrl"], timeout=40)
    _bring(tab)
    cur = str(_js(tab, "location.href") or "")
    if "mode=video" not in cur:
        log("  runow.ai视频：导航到视频页（原 %s）" % cur[:60])
        tab.send("Page.navigate", url=HOME_URL)
    if not _wait_ready(tab):
        raise RuntimeError("Runow(ai) 视频页未就绪（未登录或加载失败）")
    daily_credits.claim_rhai(tab, log)
    return tab, not bool(cands)


def _model_now(tab):
    return str(_js(tab, "(()=>{const e=document.querySelector('%s');"
                       "return e?(e.innerText||'').replace(/\\n/g,' ').trim():''})()"
                 % MODEL_CHIP) or "")


def _set_model(tab, want, log):
    if not want:
        return
    now = _model_now(tab)
    if want in now:
        log("  runow.ai视频：模型已是 %s" % now)
        return
    _js(tab, "(()=>{const e=document.querySelector('%s');if(e)e.click();return 1})()" % MODEL_CHIP)
    time.sleep(1.2)
    ok = _js(tab, "(()=>{const rows=[...document.querySelectorAll('%s .qcv2-model-row')];"
                  "const it=rows.find(e=>((e.querySelector('strong')||e).innerText||'').trim()===%s);"
                  "if(!it)return false;it.scrollIntoView({block:'center'});it.click();return true})()"
             % (MODEL_PANEL, json.dumps(want)))
    time.sleep(1.2)
    log("  runow.ai视频：选模型 %s -> %s" % (want, "OK" if ok else "未找到"))


def _open_params(tab, log):
    opened = _js(tab, "(()=>{const e=document.querySelector('%s');"
                      "return e&&e.offsetParent!==null})()" % PARAMS_PANEL)
    if opened is True or opened == "true":
        return True
    if not _click(tab, "document.querySelector('%s')" % PARAMS_CHIP, wait=1.0):
        log("  runow.ai视频：参数面板打不开")
        return False
    return True


def _set_params(tab, ratio, resolution, log):
    if not ratio and not resolution:
        return
    if not _open_params(tab, log):
        return
    want_ratio = _RATIO_MAP.get((ratio or "").strip(), ratio)
    if want_ratio:
        ok = _click_param_js(tab, "视频比例", want_ratio)
        log("  runow.ai视频：比例 %s -> %s" % (want_ratio, "OK" if ok else "未找到"))
        time.sleep(0.8)
    if resolution:
        res = str(resolution).upper().replace("P", "") + "p"
        if res not in ("480p", "768p", "1080p"):
            log("  runow.ai视频：不支持 %s，回退 768p" % res)
            res = "768p"
        if not _open_params(tab, log):
            return
        ok = _click_param_js(tab, "视频质量", res)
        log("  runow.ai视频：质量 %s -> %s" % (res, "OK" if ok else "未找到"))
    now = str(_js(tab, "(()=>{const e=document.querySelector('%s');"
                       "return e?(e.innerText||'').trim():''})()" % PARAMS_CHIP) or "")
    log("  runow.ai视频：当前参数 %s" % now)
    _js(tab, "document.body.click()")
    time.sleep(0.5)


def _attach_refs(tab, refs, log):
    if not refs:
        return 0
    tab.send("DOM.enable")
    ok = 0
    for p in refs[:3]:
        try:
            doc = tab.send("DOM.getDocument", depth=-1, pierce=True)
            node = tab.send("DOM.querySelector", nodeId=doc["root"]["nodeId"], selector=REF_INPUT)
            nid = (node or {}).get("nodeId")
            if not nid:
                log("  runow.ai视频：找不到参考上传 input")
                break
            tab.send("DOM.setFileInputFiles", files=[str(p)], nodeId=nid)
            log("  runow.ai视频：参考图已塞入 %s" % os.path.basename(str(p)))
            ok += 1
            time.sleep(3.0)
        except Exception as e:  # noqa: BLE001
            log("  runow.ai视频：参考图失败 %s" % e)
    return ok


def _fill(tab, prompt, log):
    try:
        r = _js(tab, "(()=>{const e=document.querySelector('%s');"
                     "if(!e)return 'NO';e.focus();return 'OK'})()" % EDITOR)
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
        got = str(_js(tab, "(()=>{const e=document.querySelector('%s');"
                           "return e?(e.innerText||'').trim():''})()" % EDITOR) or "")
        log("  runow.ai视频：填词 %s len=%d" % ("OK" if got else "空", len(got)))
        return bool(got)
    except Exception as e:  # noqa: BLE001
        log("  runow.ai视频：填词异常 %s" % e)
        return False


def _send_state(tab):
    return _js(tab, "(()=>{const b=document.querySelector('%s');"
                    "return b?(b.disabled?'DISABLED':'OK'):'NO_BTN'})()" % SEND)


def _err(tab):
    try:
        t = str(_js(tab, "document.body.innerText") or "")[-600:]
        for h in ("余额不足", "积分不足", "Insufficient", "生成失败", "服务异常", "配额不足"):
            if h in t:
                return h
    except Exception:  # noqa: BLE001
        pass
    return ""


def _video_urls(tab):
    try:
        r = _js(tab, r"""(()=>{
          const out=[];
          for(const v of document.querySelectorAll('video')){
            const s=v.getAttribute('src')||v.querySelector('source')?.getAttribute('src')||'';
            if(s.startsWith('http')) out.push(s);
          }
          for(const a of document.querySelectorAll('a[href]')){
            const h=a.getAttribute('href')||'';
            if(/\.mp4(\?|$)/i.test(h)) out.push(new URL(h,location.href).href);
          }
          return JSON.stringify([...new Set(out)].slice(-8));
        })()""")
        return json.loads(r) if r else []
    except Exception:  # noqa: BLE001
        return []


def download(url):
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Referer": "https://www.runninghub.ai/"})
    with urllib.request.urlopen(req, timeout=180) as r:
        return r.read()


def generate_video(prompt, refs=None, duration=10, ratio="9:16", resolution="768P",
                   timeout=GEN_TIMEOUT, log=print):
    refs = [str(p) for p in (refs or []) if p]
    tab, own = _tab(log)
    try:
        _bring(tab)
        # 模型切换会重渲染 editor，必须先设模型/参数再挂图填词。
        _set_model(tab, os.environ.get("RHAI_VIDEO_MODEL", DEFAULT_MODEL).strip(), log)
        _set_params(tab, ratio, resolution, log)
        if refs:
            _attach_refs(tab, refs, log)
        if not _fill(tab, prompt, log):
            raise RuntimeError("Runow(ai)视频：提示词没填进去")

        before = set(_video_urls(tab))
        state = _send_state(tab)
        log("  runow.ai视频：发送按钮 %s" % state)
        if state != "OK":
            time.sleep(2.5)
            _fill(tab, prompt, log)
            time.sleep(1.0)
            state = _send_state(tab)
            log("  runow.ai视频：发送按钮重试 %s" % state)
        if state != "OK":
            raise RuntimeError("Runow(ai)视频：发送按钮不可用(%s)" % state)
        if not _click(tab, "document.querySelector('%s')" % SEND, wait=2.5):
            raise RuntimeError("Runow(ai)视频：点发送失败")
        log("  runow.ai视频：已提交")

        t0 = time.time()
        while time.time() - t0 < timeout:
            time.sleep(6)
            e = _err(tab)
            if e:
                raise RuntimeError("Runow(ai)视频：" + e)
            new = [u for u in _video_urls(tab) if u not in before]
            if new:
                log("  runow.ai视频：出片（%.0fs）" % (time.time() - t0))
                data = download(new[-1])
                log("  runow.ai视频：下载 %.2f MB" % (len(data) / 1048576.0))
                return [(data, "mp4")]
        raise RuntimeError("Runow(ai)视频：等待出片超时 %ds" % timeout)
    finally:
        try:
            if own:
                tab.close()
        except Exception:  # noqa: BLE001
            pass


def ready():
    try:
        tab, _ = _tab()
        return {"cdp": True,
                "editor": bool(_js(tab, "!!document.querySelector('%s')" % EDITOR)),
                "model": _model_now(tab),
                "videos": len(_video_urls(tab))}
    except Exception as e:  # noqa: BLE001
        return {"cdp": False, "error": str(e)}
