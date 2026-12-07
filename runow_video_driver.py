# -*- coding: utf-8 -*-
"""RunningHub Runow 视频生成驱动（国内站 runninghub.cn）。

页面：https://www.runninghub.cn/runow/home?mode=video
与 runow_driver.py（生图）同构，都是 qcv2-* 类名。

2026-12-07 实测要点：
- 模型 chip `.qcv2-hero-chip.is-model`，默认 `Minimax H3-RH增强版`（**免费**）。
  下拉里有 Seedance 2.5 / 可灵 4.0 / WAN 3.0 / 海螺 H3 / HappyHorse 1.1 等。
- 模式 chip `.qcv2-hero-chip.is-mode`，默认「多模态参考」。
- 参数 chip `.qcv2-hero-chip.is-params` → `.qcv2-panel-params`：
  视频比例（Auto / 1:1 / 2:3 / 3:2 / 3:4 / 4:3 / 9:16 / 16:9 / 21:9）
  视频质量（480p / 768p / 1080p）、视频时长（只有 10 秒）。
- 编辑器 `.qcv2-hero-mention-editor`（contenteditable），输入后发送按钮才 enabled。
- 发送 `.qcv2-composer-button.is-send`（圆形箭头），提交后跳 `/runow/<id>?view=chat`。
- 参考上传：`input[type=file][accept*='image/*']` 在 `.qcv2-hero-input-main` 里，
  直塞 nodeId 待验证（生图版走 fileChooser 才稳）。
- ⚠️ 标签页必须在前台，否则后台节流让进度计时卡死（同生图版）。

⚠️ 未实测：出片抓取。实在免费模型，余额不是问题，首次真跑盯 bridge.log。
"""
import json
import os
import time
import urllib.request

import quark_cdp as cdp

HOME_URL = "https://www.runninghub.cn/runow/home?mode=video"
DEFAULT_MODEL = "Minimax H3-RH增强版"
LOAD_TIMEOUT = 90
GEN_TIMEOUT = 1200

EDITOR = ".qcv2-hero-mention-editor"
SEND = ".qcv2-composer-button.is-send"
MODEL = ".qcv2-hero-chip.is-model"
PARAMS = ".qcv2-hero-chip.is-params"
MODE = ".qcv2-hero-chip.is-mode"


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


def _click_text_js(tab, text, tags=("button", "div", "span"), pick="last"):
    """面板选项用 JS .click() 比坐标点击稳（实测 768p 坐标点击不生效）。"""
    r = _js(tab, "JSON.stringify((()=>{const es=[...document.querySelectorAll(%s)]"
                 ".filter(e=>e.offsetParent!==null&&(e.innerText||'').trim()===%s);"
                 "if(!es.length)return '';const e=%s;e.click();return e.outerHTML.slice(0,120)})())"
             % (",".join(json.dumps(t) for t in tags), json.dumps(text),
                "es[es.length-1]" if pick == "last" else "es[0]"))
    return bool(r and r != '""')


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


def _tab(log=print):
    """复用已登录 Runow 标签；确保切到视频创作页。"""
    cands = [t for t in cdp.targets()
             if t.get("type") == "page" and "runninghub.cn/runow" in (t.get("url") or "")]
    t = cands[0] if cands else None
    if not t:
        t = cdp.new_tab(HOME_URL)
    tab = cdp.Tab(t["webSocketDebuggerUrl"], timeout=40)
    _bring(tab)
    cur = str(_js(tab, "location.href") or "")
    if "mode=video" not in cur:
        log("  runow视频：导航到视频页（原 %s）" % cur[:60])
        tab.send("Page.navigate", url=HOME_URL)
    if not _wait_ready(tab):
        raise RuntimeError("Runow 视频页未就绪（未登录或加载失败）")
    return tab, not bool(cands)


def _set_model(tab, want, log):
    if not want:
        return
    now = str(_js(tab, "(()=>{const e=document.querySelector('%s');"
                       "return e?(e.innerText||'').trim():''})()" % MODEL) or "")
    if now == want:
        log("  runow视频：模型已是 %s" % now)
        return
    if not _click(tab, "document.querySelector('%s')" % MODEL, wait=1.2):
        log("  runow视频：模型 chip 打不开")
        return
    ok = _click(tab, r"""[...document.querySelectorAll('div,button')].find(e=>
        e.offsetParent!==null && (e.innerText||'').trim()===%s
        && e.closest('[class*=dropdown],[class*=panel],[class*=list]'))""" % json.dumps(want), wait=1.2)
    log("  runow视频：选模型 %s -> %s" % (want, "OK" if ok else "未找到"))


_RATIO_MAP = {"16:9": "16:9 (Widescreen)", "9:16": "9:16 (Portrait Widescreen)",
              "1:1": "1:1 (Square)", "4:3": "4:3 (Standard)", "3:4": "3:4 (Portrait Standard)",
              "2:3": "2:3 (Portrait Photo)", "3:2": "3:2 (Photo)",
              "21:9": "21:9 (Ultrawide)", "auto": "Auto"}


def _open_params(tab, log):
    opened = _js(tab, "(()=>{const e=document.querySelector('%s');"
                      "return e&&e.offsetParent!==null})()" % ".qcv2-panel-params")
    if opened is True or opened == "true":
        return True
    if not _click(tab, "document.querySelector('%s')" % PARAMS, wait=1.0):
        log("  runow视频：参数面板打不开")
        return False
    return True


def _set_params(tab, ratio, resolution, log):
    if not ratio and not resolution:
        return
    if not _open_params(tab, log):
        return
    want_ratio = _RATIO_MAP.get((ratio or "").strip(), ratio)
    if want_ratio:
        ok = _click_text_js(tab, want_ratio, tags=("button",), pick="last")
        log("  runow视频：比例 %s -> %s" % (want_ratio, "OK" if ok else "未找到"))
        time.sleep(0.8)
    if resolution:
        res = str(resolution).upper().replace("P", "") + "p"
        if res not in ("480p", "768p", "1080p"):
            log("  runow视频：不支持 %s，回退 768p" % res)
            res = "768p"
        if not _open_params(tab, log):  # 选比例后面板可能收起
            return
        ok = _click_text_js(tab, res, tags=("button",), pick="last")
        log("  runow视频：质量 %s -> %s" % (res, "OK" if ok else "未找到"))
    now = str(_js(tab, "(()=>{const e=document.querySelector('%s');"
                       "return e?(e.innerText||'').trim():''})()" % PARAMS) or "")
    log("  runow视频：当前参数 %s" % now)
    # 点空白收起面板
    try:
        _js(tab, "document.body.click()")
    except Exception:  # noqa: BLE001
        pass
    time.sleep(0.5)


def _attach_refs(tab, refs, log):
    if not refs:
        return 0
    tab.send("DOM.enable")
    ok = 0
    for p in refs[:3]:
        try:
            doc = tab.send("DOM.getDocument", depth=-1, pierce=True)
            node = tab.send("DOM.querySelector", nodeId=doc["root"]["nodeId"],
                            selector="[class*=qcv2-hero-input-main] input[type=file]")
            nid = (node or {}).get("nodeId")
            if not nid:
                log("  runow视频：找不到参考上传 input")
                break
            tab.send("DOM.setFileInputFiles", files=[str(p)], nodeId=nid)
            log("  runow视频：参考图已塞入 %s" % os.path.basename(str(p)))
            ok += 1
            time.sleep(3.0)
        except Exception as e:  # noqa: BLE001
            log("  runow视频：参考图失败 %s" % e)
    try:
        n = int(_js(tab, "String(document.querySelectorAll('[class*=reference-item],[class*=ref-item]').length)") or 0)
        log("  runow视频：参考区计数 %d" % n)
    except Exception:  # noqa: BLE001
        pass
    return ok


def _fill(tab, prompt, log):
    try:
        r = _js(tab, "(()=>{const e=document.querySelector('%s');"
                     "if(!e)return 'NO';e.focus();return 'OK'})()" % EDITOR)
        if r != "OK":
            return False
        time.sleep(0.3)
        tab.send("Input.insertText", text=prompt)
        time.sleep(0.7)
        got = str(_js(tab, "(()=>{const e=document.querySelector('%s');"
                           "return e?(e.innerText||'').trim():''})()" % EDITOR) or "")
        log("  runow视频：填词 %s len=%d" % ("OK" if got else "空", len(got)))
        return bool(got)
    except Exception as e:  # noqa: BLE001
        log("  runow视频：填词异常 %s" % e)
        return False


def _err(tab):
    try:
        t = str(_js(tab, "document.body.innerText") or "")
        tail = t[-500:]
        for h in ("余额不足", "积分不足", "免费次数已用完", "请开通会员", "生成失败",
                  "内容不合规", "服务异常", "配额不足"):
            if h in tail:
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
        "Referer": "https://www.runninghub.cn/"})
    with urllib.request.urlopen(req, timeout=180) as r:
        return r.read()


def generate_video(prompt, refs=None, duration=10, ratio="9:16", resolution="768P",
                   timeout=GEN_TIMEOUT, log=print):
    refs = [str(p) for p in (refs or []) if p]
    tab, own = _tab(log)
    try:
        _bring(tab)
        # 模型切换会重渲染 composer 并可能清空提示词，所以模型和参数必须先设。
        _set_model(tab, os.environ.get("RUNOW_VIDEO_MODEL", DEFAULT_MODEL).strip(), log)
        _set_params(tab, ratio, resolution, log)
        if refs:
            _attach_refs(tab, refs, log)
        if not _fill(tab, prompt, log):
            raise RuntimeError("Runow视频：提示词没填进去")

        before = set(_video_urls(tab))
        r = _js(tab, "(()=>{const b=document.querySelector('%s');"
                     "return b?(b.disabled?'DISABLED':'OK'):'NO_BTN'})()" % SEND)
        log("  runow视频：发送按钮 %s" % r)
        if r != "OK":
            # 页面偶尔重渲染慢半拍，等一下再重填一次，别直接判失败。
            time.sleep(2.5)
            _fill(tab, prompt, log)
            time.sleep(1.0)
            r = _js(tab, "(()=>{const b=document.querySelector('%s');"
                         "return b?(b.disabled?'DISABLED':'OK'):'NO_BTN'})()" % SEND)
            log("  runow视频：发送按钮重试 %s" % r)
        if r != "OK":
            raise RuntimeError("Runow视频：发送按钮不可用(%s)" % r)
        ok = _click(tab, "document.querySelector('%s')" % SEND, wait=2.5)
        if not ok:
            raise RuntimeError("Runow视频：点发送失败")
        log("  runow视频：已提交")

        t0 = time.time()
        while time.time() - t0 < timeout:
            time.sleep(6)
            e = _err(tab)
            if e:
                raise RuntimeError("Runow视频：" + e)
            new = [u for u in _video_urls(tab) if u not in before]
            if new:
                log("  runow视频：出片（%.0fs）" % (time.time() - t0))
                data = download(new[-1])
                log("  runow视频：下载 %.2f MB" % (len(data) / 1048576.0))
                return [(data, "mp4")]
        raise RuntimeError("Runow视频：等待出片超时 %ds" % timeout)
    finally:
        try:
            if own:
                tab.close()
        except Exception:  # noqa: BLE001
            pass


def ready():
    try:
        tab, _ = _tab()
        return {"cdp": True, "tab": bool(_js(tab, "!!document.querySelector('%s')" % EDITOR)),
                "model": str(_js(tab, "(()=>{const e=document.querySelector('%s');"
                                      "return e?(e.innerText||'').trim():''})()" % MODEL) or "")}
    except Exception as e:  # noqa: BLE001
        return {"cdp": False, "error": str(e)}
