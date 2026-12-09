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
STALL_TIMEOUT = 120      # 提交后这么久既没新图、页面也没有「生成中」迹象 → 判静默失败
_QUOTA_HINTS = ("次数已用完", "额度不足", "开通会员", "购买", "余额不足", "今日次数")
_FAIL_HINTS = ("生成失败", "无法生成", "不符合规范", "换个描述", "内容违规", "审核未通过",
               "请先上传图片", "请先上传参考图", "未能理解图片")
_GEN_HINTS = ("生成中", "绘制中", "图片灵感", "正在生成", "排队中")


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
    """总是新开一个干净标签页。

    ⚠️ 以前会复用老板已开的文心首页：一旦两个请求同时拿到同一个标签，
    两个线程抢同一个 CDP session 互相阻塞，表现就是「卡死」（无日志、无进度）。
    而且复用页会带着上一轮的草稿文本 / 残留附件，导致提交后被判「请先上传图片」。
    """
    t = cdp.new_tab(WENXIN_URL)
    log("  百度：新建标签页 %s" % t["id"][:8])
    tab = cdp.Tab(t["webSocketDebuggerUrl"], timeout=25)
    if not _wait_ready(tab).get("e"):
        try:
            cdp.close_tab(t["id"])
        except Exception:  # noqa: BLE001
            pass
        raise RuntimeError("百度输入框未出现（页面加载失败/未登录）")
    time.sleep(1.5)
    return tab, t["id"], True


def _click_xy(tab, x, y):
    for typ in ("mouseMoved", "mousePressed", "mouseReleased"):
        kw = {"type": typ, "x": x, "y": y}
        if typ != "mouseMoved":
            # buttons 必须显式给（按下 1 / 抬起 0），否则 React 不认这次点击且不报错
            kw.update(button="left", clickCount=1, buttons=1 if typ == "mousePressed" else 0)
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


# ---------------------------------------------------------------- 参考图（对话模式）

_PREFIX_ON_JS = ("(()=>{const p=document.querySelector('.ci-prefix[data-function-type=\"photo_editing\"]');"
                 "return (p&&p.offsetParent!==null)?'ON':'OFF'})()")

_REF_COUNT_JS = ("(()=>{const c=document.querySelector('.ci-file-container');"
                 "return String(c?c.querySelectorAll('img.ci-image-bg').length:0)})()")


def _ref_count(tab):
    try:
        return int(str(tab.eval(_REF_COUNT_JS)) or "0")
    except Exception:  # noqa: BLE001
        return 0


def _ensure_chat_mode(tab):
    """带参考图时必须留在「对话」模式。

    ⚠️ 2026-12-09 实测：`图片生成` 模式的工具栏只有 语音/清空/发送，**没有上传入口**；
    在对话模式挂好图再点「图片生成」会**清空附件**，然后页面回
    「请先上传图片，我再帮你完成处理哦～」并且永远不出图（= 用户看到的卡死）。
    所以有参考图时一律走对话模式，比例只能靠提示词（对话出图默认 1:1）。
    """
    if str(tab.eval(_PREFIX_ON_JS)) != "ON":
        return "CHAT"
    d = _rect(tab, "document.querySelector('.ci-toolbar-prefix-close')")
    if d:
        _click_xy(tab, d["x"], d["y"])
    else:
        tab.eval("(()=>{const c=document.querySelector('.ci-toolbar-prefix-close');"
                 "if(c)c.dispatchEvent(new MouseEvent('click',{bubbles:true}));return 1})()")
    for _ in range(16):
        time.sleep(0.5)
        if str(tab.eval(_PREFIX_ON_JS)) != "ON":
            return "CHAT"
    return "CHAT_FAIL"


def _upload_refs(tab, paths, log=print):
    """对话模式上传参考图：点「+」→「上传文件或图片」→ 拦截文件选择器 → 注入全部文件。

    返回实际挂上的张数。文件选择器是**动态弹出**的，必须
    Page.setInterceptFileChooserDialog 拦住，再用 DOM.setFileInputFiles 按
    backendNodeId 注入；直接给页面上那个常驻 hidden input 塞文件 React 不认。
    """
    want = len(paths)
    if _ref_count(tab) >= want:
        return _ref_count(tab)

    for attempt in range(1, 4):
        d = _rect(tab, "document.querySelector('#ci-merge-upload-btn')")
        if not d:
            time.sleep(1.0)
            continue
        _click_xy(tab, d["x"], d["y"])          # 弹出上传菜单
        time.sleep(0.8)
        it = _rect(tab, "document.querySelector('.ci-merge-upload-item')")
        if not it:
            continue                            # 菜单没出来，重试
        try:
            tab.send("Page.enable")
            tab.send("Page.setInterceptFileChooserDialog", enabled=True)
        except Exception:  # noqa: BLE001
            pass
        _click_xy(tab, it["x"], it["y"])
        ev = tab.wait_event("Page.fileChooserOpened", timeout=6)
        try:
            tab.send("Page.setInterceptFileChooserDialog", enabled=False)
        except Exception:  # noqa: BLE001
            pass
        if not ev or not ev.get("backendNodeId"):
            log("  百度：上传菜单点了但没弹文件选择器（第 %d 次）" % attempt)
            continue
        tab.send("DOM.setFileInputFiles", files=list(paths), backendNodeId=ev["backendNodeId"])
        for i in range(26):                     # 最多等 26s 让缩略图挂上
            time.sleep(1.0)
            got = _ref_count(tab)
            if got >= want:
                return got
        log("  百度：参考图只挂上 %d/%d 张（第 %d 次）" % (_ref_count(tab), want, attempt))
        if _ref_count(tab) >= want:
            return _ref_count(tab)
    return _ref_count(tab)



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


_CLEAR_CE_JS = r"""
(()=>{
  const e=document.querySelector('#ci-editor');
  if(!e)return 'NO_ED';
  e.focus();
  // ⚠️ 切到「图片生成」时百度会自动预填模板：「帮我画 [窗台上的白玫瑰] 。」
  //   其中「窗台上的白玫瑰」是 ci-custom-input 自定义 chip，不在文本节点里，
  //   只 selectNodeContents 第一个 .ci-text-node 清不掉 → 每次出图都被塞进白玫瑰。
  const wipe=()=>{
    const r=document.createRange();
    r.selectNodeContents(e);
    const s=window.getSelection();
    s.removeAllRanges(); s.addRange(r);
    document.execCommand('delete');
  };
  wipe();
  if((e.innerText||'').replace(/[\u200b\s]/g,'')) {
    // 全选删不掉（chip 里还留着字）→ 直接摘掉 chip 再删一次
    e.querySelectorAll('.ci-custom-input-wrapper').forEach(x=>x.remove());
    wipe();
  }
  // 清完必须把光标放回编辑器末尾，否则紧接着的 Input.insertText 会落空（填 0 字）
  const r2=document.createRange();
  r2.selectNodeContents(e); r2.collapse(false);
  const s2=window.getSelection();
  s2.removeAllRanges(); s2.addRange(r2);
  return String((e.innerText||'').replace(/[\u200b\s]/g,'').length)
})()
"""

_TEXT_CE_JS = ("(()=>{const e=document.querySelector('#ci-editor');"
               "return String((e.innerText||'').replace(/[\\u200b\\s]/g,'').length)})()")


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
        left = tab.eval(_CLEAR_CE_JS)
        if str(left) == "NO_ED":
            raise RuntimeError("百度输入框未找到")
        try:
            if int(str(left)) > 0:
                raise RuntimeError("百度编辑器清不干净（残留 %s 字），拒绝提交" % left)
        except ValueError:
            raise RuntimeError("百度编辑器清理异常：%s" % left)
        count_js = _TEXT_CE_JS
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
    # 填完复核：多出来的字数说明还有模板/草稿残留（字符数按去空白算，比 prompt 略少属正常）
    if n > len(prompt) * 1.2 + 12:
        raise RuntimeError("百度提示词串味（填了 %d 字，实际 %d 字），拒绝提交"
                           % (len(prompt), n))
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


def generate(prompt, ratio="9:16", timeout=POLL_TIMEOUT, log=print, refs=None):
    """生图，返回图片 URL 列表（864px 带水印）。

    refs：本地参考图路径列表（≤3）。非空时走「对话模式」上传，提示词里用
          「第N张图」指代（和别的渠道一致，由 bridge.humanize_refs 翻译）。
          ⚠️ 对话模式出图固定 1:1（实测 600×600），比例参数对它无效。
    """
    tab, tid, own = _tab(log)
    try:
        if refs:
            mode = _ensure_chat_mode(tab)
            log("  百度：参考图 %d 张（对话模式，出图 1:1）" % len(refs))
            if str(mode).startswith("CHAT_FAIL"):
                raise RuntimeError("百度退回不了「对话」模式（%s）" % mode)
            got = _upload_refs(tab, refs, log)
            if got <= 0:
                raise RuntimeError("百度参考图上传失败（0 张挂上）")
            log("  百度：参考图 %d/%d 已挂上" % (got, len(refs)))
            if got < len(refs):
                log("  百度：⚠️ 只挂上 %d/%d 张，继续生成" % (got, len(refs)))
        else:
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
        last_tick = 0
        while time.time() - t0 < timeout:
            time.sleep(4)
            el = time.time() - t0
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
            # 心跳 + 静默失败检测：不再让请求在页面上空转到 420s
            if el >= last_tick + 30:
                last_tick = el
                gen = any(h in body for h in _GEN_HINTS)
                log("  百度：仍在生成 %.0fs%s（页面图 %d 张）"
                    % (el, "" if gen else "·无生成迹象", len(_results(tab))))
                if not gen and el >= STALL_TIMEOUT:
                    raise RuntimeError(
                        "百度提交后 %ds 无任何生成迹象（既无「生成中」也无新图），"
                        "多为附件没挂上或页面拦了：%s" % (el, body[-120:].replace("\n", "/")))
        raise RuntimeError("百度生成超时 %ds，页面尾部: %s" % (timeout, _body(tab)[-120:]))
    finally:
        # 必须用 cdp.close_tab 真关页面；tab.close() 只断 websocket，页面会一直堆着
        if own:
            try:
                cdp.close_tab(tid)
            except Exception:  # noqa: BLE001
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
            # 只读探测，别在老板正用的页面上点「图片生成」改状态
            out["image_mode"] = "ON" if str(tab.eval(_PREFIX_ON_JS)) == "ON" else "OFF"
            out["refs_supported"] = True
            tab.close()
    except Exception as e:  # noqa: BLE001
        out["error"] = str(e)
    return out


if __name__ == "__main__":
    import sys
    print(json.dumps(ready(), ensure_ascii=False))
    if len(sys.argv) > 1:
        print(json.dumps(generate(sys.argv[1]), ensure_ascii=False))
