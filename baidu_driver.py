# -*- coding: utf-8 -*-
"""百度文心助手（wenxin.baidu.com）网页版生图驱动 —— 裸 CDP 版。

页面：https://wenxin.baidu.com/  （文心助手，会话式）
与 doubao_cdp_driver / jimeng_driver 同一模式：直连夸克 --remote-debugging-port。

页面结构（2026-12-03 下午改版后实测，两套输入框）：
- **首页/对话模式**：只有 `textarea#chat-textarea.ci-textarea`（占位是热点词），
  **此时不存在 `#ci-editor`**。
- **图片生成模式**：必须先在输入区底部点「图片生成」，才会出现
  `#ci-editor[contenteditable=true]`（内部 `.ci-text-node`），
  同时出现 `.ci-prefix[data-function-type="photo_editing"]` +
  `.ci-task-filter-item[data-filter-item-key=ratio|style]`（比例/风格筛选）。
  ⚠️ 老版本 driver 是「先等 #ci-editor 再点模式」，首页永远等不到 → 报
  「百度输入框未出现」，这是 2026-12-03 百度生图失败的直接原因。
- 发送按钮：`#ci-submit-button-ai`（图片模式下 class 带 `-active`）
- 成图：`https://gipsN.baidu.com/it/u=...&fm=3086&app=3086&f=JPEG&wm=1,baiduai3...`
  尺寸固定 864×N（带「百度AI」水印），加 w/h 参数不会变大。
"""
import json
import re
import time

import quark_cdp as cdp

WENXIN_URL = "https://wenxin.baidu.com/"
LOAD_TIMEOUT = 45
POLL_TIMEOUT = 420
_QUOTA_HINTS = ("次数已用完", "额度不足", "开通会员", "购买", "余额不足", "今日次数")
_FAIL_HINTS = ("生成失败", "无法生成", "不符合规范", "换个描述", "内容违规", "审核未通过")


def _is_baidu(t):
    u = t.get("url") or ""
    return t.get("type") == "page" and "wenxin.baidu.com" in u


def _is_home(t):
    """只复用文心**首页**标签。会话页（/search/<id>）里可能没有「图片生成」入口，
    复用进去会导致切模式失败，所以新开一个。"""
    u = (t.get("url") or "").split("?")[0].rstrip("/")
    return _is_baidu(t) and u in ("https://wenxin.baidu.com", "http://wenxin.baidu.com")


def _has_input_js():
    """任一输入框存在即算页面就绪（首页只有 textarea，图片模式才有 #ci-editor）。"""
    return ("(()=>{const e=document.querySelector('#ci-editor');"
            "const t=document.querySelector('#chat-textarea');"
            "return !!( (e&&e.offsetParent!==null) || (t&&t.offsetParent!==null) )})()")


def _wait_ready(tab, timeout=LOAD_TIMEOUT):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            ok = tab.eval(_has_input_js())
            if ok is True or str(ok).lower() == "true":
                body = str(tab.eval("document.body?document.body.innerText.slice(0,300):''") or "")
                return {"e": True, "b": body}
        except Exception:  # noqa: BLE001
            pass
        time.sleep(1.2)
    return {}


def _tab(log):
    """返回 (tab, tid, own)。own=True 表示这个标签页是我们新开的，用完可以关。"""
    for t in cdp.targets():
        if _is_home(t):
            try:
                tab = cdp.Tab(t["webSocketDebuggerUrl"], timeout=15)
                if _wait_ready(tab, timeout=8).get("e"):
                    return tab, t["id"], False
                tab.close()
            except Exception:  # noqa: BLE001
                continue
    t = cdp.new_tab(WENXIN_URL)
    log("  百度：新建标签页 %s" % t["id"][:8])
    tab = cdp.Tab(t["webSocketDebuggerUrl"], timeout=25)
    if not _wait_ready(tab).get("e"):
        raise RuntimeError("百度输入框未出现（页面加载失败/未登录）")
    time.sleep(2)
    return tab, t["id"], True
    return tab, t["id"]


def _click_xy(tab, x, y):
    for typ in ("mouseMoved", "mousePressed", "mouseReleased"):
        kw = {"type": typ, "x": x, "y": y}
        if typ != "mouseMoved":
            kw.update(button="left", clickCount=1)
        tab.send("Input.dispatchMouseEvent", **kw)
        time.sleep(0.12)


def _ensure_image_mode(tab):
    """确保输入区处于「图片生成」模式。

    改版后必须真的点一下底部工具栏的「图片生成」，#ci-editor 才会被挂载出来。
    优先用真实鼠标事件（JS .click() 点到的是外层容器，无效），失败再兜底 JS click。
    """
    on = tab.eval(
        "(()=>{const p=document.querySelector('.ci-prefix[data-function-type=\"photo_editing\"]');"
        "return (p&&p.offsetParent!==null)?'ON':'OFF'})()")
    if on == "ON":
        return "ON"

    # 底部工具栏比输入框晚 2 秒左右才渲染出来，必须轮询等它出现
    btn_js = ("[...document.querySelectorAll('*')].filter(x=>"
              "(x.innerText||'').trim()==='图片生成'&&x.offsetParent!==null"
              "&&x.querySelectorAll('*').length<4).pop()")
    d = None
    for _ in range(16):
        d = _rect(tab, btn_js)
        if d:
            break
        time.sleep(0.8)

    clicked = "JS"
    if d:
        _click_xy(tab, d["x"], d["y"])
        clicked = "MOUSE"
    else:
        tab.eval(
            "(()=>{const c=[...document.querySelectorAll('*')].filter(x=>"
            "(x.innerText||'').trim()==='图片生成'&&x.offsetParent!==null);"
            "if(!c.length)return 0;let n=c[c.length-1];for(let i=0;i<3;i++){if(!n.parentElement)break;n=n.parentElement;}"
            "n.click();return 1})()")
    # 等 #ci-editor 挂载（最多 12 秒）
    for _ in range(24):
        time.sleep(0.5)
        ok = tab.eval(
            "(()=>{const p=document.querySelector('.ci-prefix[data-function-type=\"photo_editing\"]');"
            "const e=document.querySelector('#ci-editor');"
            "return !!( (p&&p.offsetParent!==null) || (e&&e.offsetParent!==null) )})()")
        if ok is True or str(ok).lower() == "true":
            return "PICKED(%s)" % clicked
    return "FAIL(%s)" % clicked


def _rect(tab, js):
    r = tab.eval("JSON.stringify((()=>{const e=%s;if(!e)return null;"
                 "const b=e.getBoundingClientRect();"
                 "if(!b.width||!b.height)return null;"
                 "return{x:b.x+b.width/2,y:b.y+b.height/2}})())" % js)
    if not r or r == "null":
        return None
    try:
        return json.loads(r)
    except Exception:  # noqa: BLE001
        return None


RATIO_TRIGGER = "document.querySelector('.ci-filter-trigger[title=\"比例\"]')"


def _set_ratio(tab, ratio):
    """设置出图比例。不设的话默认 16:9（实测 1280×720，分镜要竖图必须设 9:16）。"""
    if not ratio:
        return "SKIP"
    cur = str(tab.eval("(()=>{const e=%s;return e?e.innerText.trim():''})()" % RATIO_TRIGGER) or "").strip()
    if cur == ratio:
        return "SAME"

    # 点一下「比例」打开面板（hover 不展开，必须真点；重复点会 toggle 关闭）
    for attempt in range(3):
        d = _rect(tab, RATIO_TRIGGER)
        if not d:
            return "NO_TRIGGER"
        _click_xy(tab, d["x"], d["y"])
        got = 0
        for _ in range(10):
            time.sleep(0.5)
            got = int(str(tab.eval(
                "String(document.querySelectorAll('.draw-ratio-content-item').length)") or "0"))
            if got:
                break
        if got:
            break
    if not got:
        return "NO_PANEL"

    it = _rect(tab, "[...document.querySelectorAll('.draw-ratio-content-item')]"
                    ".find(e=>(e.innerText||'').trim()===%r)" % ratio)
    if not it:
        # 关掉面板，免得挡着输入框
        tab.send("Input.dispatchKeyEvent", type="keyDown", key="Escape", code="Escape",
                 windowsVirtualKeyCode=27, nativeVirtualKeyCode=27)
        tab.send("Input.dispatchKeyEvent", type="keyUp", key="Escape", code="Escape",
                 windowsVirtualKeyCode=27, nativeVirtualKeyCode=27)
        return "NO_ITEM"
    _click_xy(tab, it["x"], it["y"])
    time.sleep(1.0)
    cur = str(tab.eval("(()=>{const e=%s;return e?e.innerText.trim():''})()" % RATIO_TRIGGER) or "").strip()
    return "SET(%s)" % (cur or ratio)


def _fill(tab, prompt):
    """填提示词。图片模式用 #ci-editor（contenteditable），首页用 #chat-textarea。"""
    kind = tab.eval(
        "(()=>{const e=document.querySelector('#ci-editor');"
        "if(e&&e.offsetParent!==null)return 'CE';"
        "const t=document.querySelector('#chat-textarea');"
        "if(t&&t.offsetParent!==null)return 'TA';return 'NONE'})()")
    if kind == "NONE":
        raise RuntimeError("百度输入框未找到")

    if kind == "CE":
        r = tab.eval(
            "(()=>{const e=document.querySelector('#ci-editor');if(!e)return 'NO_ED';"
            "e.focus();const n=e.querySelector('.ci-text-node')||e;"
            "const r=document.createRange();r.selectNodeContents(n);"
            "const s=window.getSelection();s.removeAllRanges();s.addRange(r);"
            "document.execCommand('delete');return 'CLEARED'})()")
        if "NO_ED" in str(r):
            raise RuntimeError("百度输入框未找到")
        count_js = ("(()=>{const e=document.querySelector('#ci-editor');"
                    "return String((e.innerText||'').replace(/\\u200b/g,'').trim().length)})()")
    else:
        # textarea 是 React 受控组件：必须走原生 setter 再派发 input 才会被接管
        tab.eval(
            "(()=>{const t=document.querySelector('#chat-textarea');t.focus();"
            "const set=Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype,'value').set;"
            "set.call(t,'');t.dispatchEvent(new Event('input',{bubbles:true}));return 1})()")
        count_js = ("(()=>{const t=document.querySelector('#chat-textarea');"
                    "return String((t.value||'').trim().length)})()")

    tab.send("Input.insertText", text=prompt)
    time.sleep(0.8)
    try:
        n = int(str(tab.eval(count_js)) or "0")
    except Exception:  # noqa: BLE001
        n = 0
    if n < 4:
        raise RuntimeError("百度提示词填写失败（%s 输入框长度 %d）" % (kind, n))
    return n


def _submit(tab):
    return tab.eval(
        "(()=>{const b=document.querySelector('#ci-submit-button-ai')||"
        "document.querySelector('span.ci-submit-button');"
        "if(!b)return 'NO_BTN';"
        "for(const t of ['pointerdown','mousedown','pointerup','mouseup','click'])"
        "{b.dispatchEvent(new MouseEvent(t,{bubbles:true,cancelable:true,view:window}))}"
        "return 'CLICKED'})()")


def _results(tab):
    try:
        raw = tab.eval(
            "JSON.stringify([...document.querySelectorAll('img')]"
            ".map(i=>i.getAttribute('src')||'')"
            ".filter(s=>s.indexOf('app=3086')>=0&&s.indexOf('fm=3086')>=0))")
        return set(json.loads(raw or "[]"))
    except Exception:  # noqa: BLE001
        return set()


def _body(tab):
    try:
        return str(tab.eval("document.body.innerText.slice(-600)") or "")
    except Exception:  # noqa: BLE001
        return ""


def generate(prompt, ratio="9:16", timeout=POLL_TIMEOUT, log=print):
    """生图，返回图片 URL 列表（864px 带水印）。"""
    tab, tid, own = _tab(log)
    try:
        mode = _ensure_image_mode(tab)
        log("  百度：图片生成模式 %s" % mode)
        if str(mode).startswith("FAIL"):
            raise RuntimeError("百度切不到「图片生成」模式（%s）" % mode)
        log("  百度：比例 %s" % _set_ratio(tab, ratio))
        baseline = _results(tab)
        log("  百度：基线图 %d 张" % len(baseline))
        n = _fill(tab, prompt)
        log("  百度：提示词已填（%d 字）" % n)
        time.sleep(0.8)
        sent = _submit(tab)
        if sent != "CLICKED":
            raise RuntimeError("百度提交失败：%s" % sent)
        log("  百度：已提交")

        t0 = time.time()
        while time.time() - t0 < timeout:
            time.sleep(5)
            body = _body(tab)
            for h in _QUOTA_HINTS:
                if h in body:
                    raise RuntimeError("百度额度不足: %s" % body[-120:].replace("\n", "/"))
            for h in _FAIL_HINTS:
                if h in body:
                    raise RuntimeError("百度生成失败: %s" % body[-120:].replace("\n", "/"))
            new = _results(tab) - baseline
            if new:
                time.sleep(3)
                urls = sorted(_results(tab) - baseline)
                log("  百度：出图 %d 张（%.0fs）" % (len(urls), time.time() - t0))
                return urls
        raise RuntimeError("百度生成超时 %ds，页面尾部: %s" % (timeout, _body(tab)[-120:]))
    finally:
        # 自己新开的标签关掉；复用老板已开的首页就别动
        if own:
            try:
                tab.close()
            except Exception:  # noqa: BLE001
                pass


def ready():
    out = {"cdp": False, "tab": False, "logged_in": None}
    try:
        out["cdp"] = True
        t = cdp.find(_is_baidu)
        out["tab"] = bool(t)
        if t:
            tab = cdp.Tab(t["webSocketDebuggerUrl"], timeout=12)
            d = _wait_ready(tab, timeout=8)
            body = d.get("b") or ""
            out["logged_in"] = not re.search(r"登录|扫码", body)
            out["image_mode"] = _ensure_image_mode(tab)
            tab.close()
    except Exception as e:  # noqa: BLE001
        out["error"] = str(e)
    return out


if __name__ == "__main__":
    import sys
    print(json.dumps(ready(), ensure_ascii=False))
    if len(sys.argv) > 1:
        print(json.dumps(generate(sys.argv[1]), ensure_ascii=False))
