# -*- coding: utf-8 -*-
"""豆包网页版生图驱动 —— 裸 CDP 版（绕开 bsk 扩展的 shared page control 冲突）。

与 hunyuan_driver 同一模式：直连夸克 --remote-debugging-port，说 CDP 协议。
豆包输入框是 [contenteditable="true"]，用 Input.insertText 真实输入；
成品图 img.src 含 rc_gen_image，等 naturalWidth>200 的新图出现。
"""
import json
import re
import time
import urllib.request
import urllib.parse

import quark_cdp as cdp

DOUBAO_CHAT = "https://www.doubao.com/chat/"
LOAD_TIMEOUT = 45
POLL_TIMEOUT = 300
# ⚠️ 这些词必须够精确：豆包页面底部有「免费额度」之类的推广文案，
# 用「额度」「违规」这种宽泛词会误判成错误。2026-12-03 收紧过。
_ERR_HINTS = ("服务访问频繁", "系统繁忙", "生成失败", "内容不合规", "请稍后重试",
              "额度不足", "次数已用完", "触发风控", "违规内容", "登录已过期",
              # 「图片生成」模式独有的每日额度（对话模式不受限）
              "图片生成免费额度已用完", "今日图片生成免费额度已用完")


def _is_doubao(t):
    u = t.get("url") or ""
    return t.get("type") == "page" and "doubao.com/chat" in u


def _wait_ready(tab, timeout=LOAD_TIMEOUT):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            d = json.loads(tab.eval(
                "JSON.stringify({e:!!document.querySelector('[contenteditable=\"true\"]'),"
                "b:(document.body?document.body.innerText.slice(0,400):'')})"))
            if d.get("e"):
                return d
        except Exception:  # noqa: BLE001
            pass
        time.sleep(1.2)
    return {}


def _probe(tab):
    """返回 (有输入框, 已登录)。"""
    d = _wait_ready(tab, timeout=10)
    body = d.get("b") or ""
    logged = not re.search(r"扫码登录|手机号登录|立即登录", body)
    return bool(d.get("e")), logged


def wait_editor(tab, timeout=25, log=None):
    """等豆包输入框出现且可见。返回 True/False。

    ⚠️ 必须轮询等待，不能一次查询就下结论。实测（2026-12-03）：
    - 导航到 /chat/ 后输入框要 **6.3 秒** 才挂载（其间 has=false）
    - 点「新对话」按钮后输入框会在 **t=+2.4s 消失、+2.8s 才回来**
    所以任何「查一次没有就报错」的写法都会随机翻车。
    """
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            ok = tab.eval(
                "(()=>{const e=document.querySelector('[contenteditable=\"true\"]');"
                "return !!(e&&e.offsetParent)})()")
            if ok:
                return True
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.5)
    if log:
        log("  豆包：等待输入框 %.0fs 未出现" % timeout)
    return False


def _tab(log):
    """复用已登录豆包标签；没有就新建。

    优先挑 URL 已经是 /chat/ 首页的那个（省一次导航，也避开旧会话页的输入框重建竞态）。
    """
    cands = [t for t in cdp.targets() if _is_doubao(t)]
    cands.sort(key=lambda t: 0 if (t.get("url") or "").rstrip("/").endswith("/chat") else 1)
    for t in cands:
        try:
            tab = cdp.Tab(t["webSocketDebuggerUrl"], timeout=15)
            ok, logged = _probe(tab)
            if ok and logged:
                return tab, t["id"]
            tab.close()
        except Exception:  # noqa: BLE001
            continue
    t = cdp.new_tab(DOUBAO_CHAT)
    log("  豆包：新建标签页 %s" % t["id"][:8])
    tab = cdp.Tab(t["webSocketDebuggerUrl"], timeout=25)
    if not wait_editor(tab, timeout=40, log=log):
        raise RuntimeError("豆包输入框未出现（页面加载失败/未登录）")
    return tab, t["id"]


def _new_chat(tab, log):
    """开一个干净的新对话。

    ⚠️ 三条实测结论（别再改回去）：
    1) 点「新对话」按钮**不换会话** —— 实测点完 URL 仍是旧 `chat/<数字>`，
       历史消息和输入框残留都还在，多轮提示词会黏成一条超长消息。
       → 必须**导航**到 /chat/ 首页拿全新会话。
    2) 导航后输入框要 **6 秒左右** 才挂载 → 必须轮询等待（wait_editor）。
    3) 点「新对话」按钮后豆包会短暂卸载再重建输入框（实测 t=+2.4s 消失、+2.8s 回来）
       → **绝不点那个按钮**，导航本身已经是全新会话，点击只会制造竞态窗口。
       （2026-12-03 就是在这里随机翻车的：sleep(2) 恰好撞进消失窗口，
         报「豆包输入框未找到」。）
    """
    try:
        tab.goto(DOUBAO_CHAT)
    except Exception as e:  # noqa: BLE001
        raise RuntimeError("豆包新对话打开失败: %s" % e)
    if not wait_editor(tab, timeout=40, log=log):
        raise RuntimeError("豆包输入框未出现（页面加载失败/未登录）")
    log("  豆包：已开新对话")


def _imgs(tab):
    try:
        return set(json.loads(tab.eval(
            "JSON.stringify([...document.querySelectorAll('img')]"
            ".filter(x=>(x.src||'').includes('rc_gen_image'))"
            ".map(x=>(x.currentSrc||x.src).split('?')[0]))")))
    except Exception:  # noqa: BLE001
        return set()


def _tail(tab):
    try:
        return tab.eval("(()=>document.body.innerText.slice(-400))()")
    except Exception:  # noqa: BLE001
        return ""


def _find_file_input(tab):
    """拿到图片上传 input 的 backendNodeId。

    ⚠️ 两个坑（2026-12-03 实测）：
    1) 不能用 DOM.getDocument(depth=1)+DOM.querySelector：depth=1 只推送浅层节点，
       控件埋在七八层里，永远查不到（报「上传控件未找到」）。
       → 用 Runtime.evaluate 直接拿元素对象，再 DOM.describeNode 换 backendNodeId。
    2) 普通对话页只有一个 `accept=""` 的 input（那是上传文档用的，塞图片进去页面
       完全不响应，files 会被立刻清成 0）。**必须先进「图片生成」模式**，
       那时才会出现 `input[data-testid="upload-file-input"]`（accept=.jpg,.png,…）。
    """
    tab.send("DOM.enable")
    expr = "(()=>document.querySelector('input[data-testid=\"upload-file-input\"]')||null)()"
    r = tab.send("Runtime.evaluate", expression=expr, returnByValue=False)
    obj = (r.get("result") or {})
    oid = obj.get("objectId")
    if not oid:
        raise RuntimeError("豆包上传控件未找到（没进「图片生成」模式）")
    d = tab.send("DOM.describeNode", objectId=oid)
    node = d.get("node") or {}
    bid = node.get("backendNodeId")
    if not bid:
        raise RuntimeError("豆包上传控件未找到（拿不到 backendNodeId）")
    return bid, node


IMG_MODE_TEXT = "图片生成"
UPLOAD_INPUT = 'input[data-testid="upload-file-input"]'
RATIOS = ("1:1", "4:3", "3:4", "16:9", "9:16", "3:2", "2:3")


def _click_el(tab, js_expr, wait=0.6):
    """用真实鼠标点某个元素（坐标取它的中心）。返回 True/False。

    ⚠️ 豆包这批 shadcn 按钮（upload_file_button / 比例下拉）**JS .click() 无效**：
    data-state 一直是 closed，菜单不弹。必须走 Input.dispatchMouseEvent。
    """
    try:
        r = tab.eval("(()=>{const e=%s;if(!e)return 'null';"
                     "const b=e.getBoundingClientRect();"
                     "if(!b.width||!b.height)return 'null';"
                     "return JSON.stringify({x:b.x+b.width/2,y:b.y+b.height/2})})()" % js_expr)
    except Exception:  # noqa: BLE001
        return False
    if not r or r == "null":
        return False
    d = json.loads(r)
    for tp in ("mouseMoved", "mousePressed", "mouseReleased"):
        kw = {"type": tp, "x": d["x"], "y": d["y"]}
        if tp != "mouseMoved":
            kw.update(button="left", clickCount=1)
        tab.send("Input.dispatchMouseEvent", **kw)
        time.sleep(0.12)
    time.sleep(wait)
    return True


def _has_upload_input(tab):
    try:
        return tab.eval("(()=>String(!!document.querySelector('%s')))()" % UPLOAD_INPUT) == "true"
    except Exception:  # noqa: BLE001
        return False


def _enter_image_mode(tab, log=print, timeout=25):
    """切到「图片生成」模式。

    只有这个模式下才会挂载 input[data-testid=upload-file-input]，
    参考图才能真的传上去；普通对话页那个 accept="" 的 input 是传文档的，不认图片。

    实测（2026-12-03）三条关键：
    1) 豆包**会记住上次用的模式**：用图片生成开过新对话之后，下次进 /chat/ 它自己
       也会回到图片模式，只是要 1~10 秒才渲染完 → 先等它自然出现，别急着点。
    2) 新对话页的「图片生成」快捷卡片比输入框晚 1~2 秒，甚至有时根本不渲染
       （已经在图片模式时）→ 先查模式、再等、最后才点卡片。
    3) 卡片要用真实鼠标点，且要重试：首页推荐卡片异步插入会让布局跳动，一次可能点空。
    """
    if _has_upload_input(tab):
        return "ALREADY"
    # 阶段一：等页面自己回到图片模式（实测要 5~10 秒，最长见过 12 秒）
    t0 = time.time()
    while time.time() - t0 < max(timeout, 20):
        if _has_upload_input(tab):
            time.sleep(0.6)
            return "RESTORED"
        time.sleep(0.6)

    entry = ("[...document.querySelectorAll('*')].filter(e=>e.children.length===0"
             "&&(e.innerText||'').trim()==='%s'&&e.offsetParent!==null).pop()" % IMG_MODE_TEXT)
    for _ in range(3):
        t_try = time.time()
        while time.time() - t_try < 3:
            try:
                if tab.eval("(()=>String(!!(%s)))()" % entry) == "true":
                    break
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.4)
        if not _click_el(tab, entry, wait=1.2):
            time.sleep(1.5)
            continue
        t1 = time.time()
        while time.time() - t1 < 8:
            if _has_upload_input(tab):
                time.sleep(0.6)
                return "PICKED"
            time.sleep(0.6)
    return "FAIL"


def _ratio_trigger_js():
    """比例按钮（「自动比例」或已选的「16:9」）。

    ⚠️ 不要用输入框位置做过筛：图片模式下页面上同时存在一个
    `pointer-events-none invisible` 的 ghost 编辑器，它的 rect 会把候选全滤掉
    （实测 → NO_TRIGGER）。直接按文案找可见元素，优先取 dbd-button 那一层。
    """
    cands = ("const c=[...document.querySelectorAll('*')].filter(x=>{"
             "if(x.offsetParent===null)return false;"
             "const t=(x.innerText||'').trim();"
             "if(!/^(自动比例|比例|\\d+:\\d+)$/.test(t))return false;"
             "const b=x.getBoundingClientRect();return b.width>0&&b.height>0;});")
    return ("(()=>{" + cands +
            "const b=c.find(x=>/dbd-button/.test((x.className||'').toString()))||c[c.length-1];"
            "return b||null})()")


def _ratio_trigger_text_js():
    return ("(()=>{" +
            "const c=[...document.querySelectorAll('*')].filter(x=>{"
            "if(x.offsetParent===null)return false;"
            "const t=(x.innerText||'').trim();"
            "if(!/^(自动比例|比例|\\d+:\\d+)$/.test(t))return false;"
            "const b=x.getBoundingClientRect();return b.width>0&&b.height>0;});"
            "return c.length?(c[c.length-1].innerText||'').trim():''})()")


def _set_ratio(tab, ratio, log=print):
    """设置出图比例（图片模式输入框下方的「自动比例」下拉）。"""
    if not ratio:
        return "SKIP"
    ratio = str(ratio).strip()
    if ratio not in RATIOS:
        return "SKIP(%s)" % ratio
    cur = tab.eval(_ratio_trigger_text_js())
    if cur == ratio:
        return "OK(已选)"
    if not _click_el(tab, _ratio_trigger_js(), wait=1.5):
        # 2026-12-03：新版 UI 底部改成技能胶囊栏（对话/项目/视频生成/图片生成/…），
        # 原来的「自动比例」下拉已移除，页面上找不到任何比例控件。
        # 实测此时出图仍是 1344×1792（3:4 竖图），配合提示词里的「（画面比例 X:Y）」够用。
        return "NO_CTRL(新版UI无比例下拉)"
    opt = ("[...document.querySelectorAll('[role=menuitem],[role=option],li,button,div,span')]"
           ".filter(x=>x.offsetParent!==null&&(x.innerText||'').trim()==='%s'"
           "&&x.children.length===0).pop()" % ratio)
    if not _click_el(tab, opt, wait=1.0):
        return "NO_OPTION"
    return "OK"


def _upload_refs(tab, paths, log):
    """把本地参考图塞进豆包输入区（走 CDP DOM.setFileInputFiles）。

    ⚠️ 顺序很重要：先切「图片生成」模式，再找上传控件。普通对话页塞图会静默失败
    （files 立刻归 0，页面毫无反应，也不报错）。
    """
    mode = _enter_image_mode(tab, log)
    log("  豆包：图片生成模式 %s" % mode)
    if mode in ("NO_ENTRY", "FAIL"):
        # 回退：老流程（普通对话 + 让它画图），至少不要整条链挂掉
        log("  豆包：切不到图片生成模式，参考图可能不生效")
    bid, node = _find_file_input(tab)
    attrs = node.get("attributes") or []
    if "multiple" not in attrs:
        log("  豆包：上传控件不支持多选，只传第一张")
        paths = paths[:1]
    tab.send("DOM.setFileInputFiles", files=[str(p) for p in paths], backendNodeId=bid)
    log("  豆包：已上传参考图 %d 张" % len(paths))
    # 等缩略图挂到输入区（files 先到，缩略图后到）
    ok_cnt = 0
    for _ in range(15):
        time.sleep(1)
        n = tab.eval(
            "(()=>{const a=[...document.querySelectorAll('img')]"
            ".filter(i=>{const s=i.src||'';return s.startsWith('blob:')&&i.naturalWidth>100});"
            "return String(a.length)})()")
        if n and n.isdigit():
            ok_cnt = int(n)
            if ok_cnt >= len(paths):
                time.sleep(1.5)
                return True
    if ok_cnt:
        log("  豆包：只认到 %d/%d 张缩略图，继续提交" % (ok_cnt, len(paths)))
        return True
    raise RuntimeError("豆包参考图没有挂上去（缩略图为 0）")


def _fill_and_send(tab, prompt, log):
    # ⚠️ 必须轮询等输入框：豆包会短暂卸载再重建它（见 wait_editor 注释）
    if not wait_editor(tab, timeout=25, log=log):
        raise RuntimeError("豆包输入框未找到（等待 25 秒仍未出现）")
    ok = tab.eval(
        "(()=>{const e=document.querySelector('[contenteditable=\"true\"]');"
        "if(!e)return 'NO_EDITOR';e.focus();return 'OK'})()")
    if "OK" not in ok:
        raise RuntimeError("豆包输入框未找到")
    # ⚠️ 必须先清空：Input.insertText 是在光标处插入，编辑器里的残留会被一起发出去，
    # 导致多个请求的提示词黏成一条超长消息，豆包直接不回。
    tab.eval(
        "(()=>{const e=document.querySelector('[contenteditable=\"true\"]');"
        "if(!e)return 'NO';const s=window.getSelection();const r=document.createRange();"
        "r.selectNodeContents(e);s.removeAllRanges();s.addRange(r);"
        "document.execCommand('delete');e.innerHTML='';"
        "e.dispatchEvent(new InputEvent('input',{bubbles:true}));"
        "return (e.innerText||'').trim().length})()")
    time.sleep(0.3)
    tab.send("Input.insertText", text=prompt)
    time.sleep(0.8)
    # 发送按钮：等它出现且 enabled（点按钮才是可靠发送方式，ProseMirror 里 Enter 会被当换行）
    sent = ""
    for _ in range(20):
        sent = tab.eval(
            "(()=>{const b=[...document.querySelectorAll('button')]"
            ".find(x=>x.getAttribute('aria-label')==='发送');"
            "if(!b)return 'NO_BTN';if(b.disabled)return 'DISABLED';"
            "for(const t of ['pointerdown','mousedown','pointerup','mouseup','click'])"
            "{b.dispatchEvent(new MouseEvent(t,{bubbles:true,cancelable:true,view:window}))}"
            "return 'SENT'})()")
        if sent == "SENT":
            break
        time.sleep(0.5)
    if sent != "SENT":
        # 兜底：焦点在编辑器上时派发完整 Enter 键序列（keydown + keypress + keyup）
        log("  豆包：发送按钮不可用(%s)，回退键盘 Enter" % (sent or "?"))
        tab.eval(
            "(()=>{const e=document.querySelector('[contenteditable=\"true\"]');"
            "if(!e)return 'NO';e.focus();"
            "for(const t of ['keydown','keypress','keyup'])"
            "{e.dispatchEvent(new KeyboardEvent(t,{key:'Enter',code:'Enter',keyCode:13,"
            "which:13,charCode:13,bubbles:true,cancelable:true}))}"
            "return 'E'})()")
    log("  豆包：已点发送")
    # 确认输入框清空
    for _ in range(15):
        time.sleep(1)
        n = tab.eval(
            "(()=>{const e=document.querySelector('[contenteditable=\"true\"]');"
            "return e?String((e.innerText||'').trim().length):'?'})()")
        if n in ("0", "1", "2"):
            return True
    raise RuntimeError("豆包消息发送失败（输入框未清空）")


def _check_error(body):
    for h in _ERR_HINTS:
        if h in body:
            return h
    return None


# ------------------------------------------------------------------ 对话（文本）

CHAT_POLL = 2          # 轮询间隔（秒）
CHAT_STABLE = 3        # 连续 N 次文本不变即认为生成结束


def _msgs(tab):
    """返回豆包对话里的消息列表（用户 + AI），按出现顺序。"""
    try:
        raw = tab.eval(
            "JSON.stringify([...document.querySelectorAll("
            "'[data-testid=\"message_text_content\"]')].map(n=>"
            "((n.innerText||n.textContent)||'').trim()))")
        return json.loads(raw or "[]")
    except Exception:  # noqa: BLE001
        return []


def _ai_msgs(tab):
    """只返回 AI 回复的消息文本。

    豆包页里用户气泡的祖先是 `flex justify-end`（右对齐），
    AI 气泡是 `flex w-full flex-col block`（左对齐整宽）。
    靠这个区分，否则用户那条超长提示词会被当成 AI 回复取走。
    """
    try:
        raw = tab.eval(
            "JSON.stringify([...document.querySelectorAll("
            "'[data-testid=\"message_text_content\"]')]"
            ".filter(n=>{let a=n.parentElement;"
            "for(let i=0;i<5&&a;i++){const c=String(a.className||'');"
            "if(/justify-end/.test(c))return false;"
            "if(/flex-col/.test(c))return true;a=a.parentElement;}return false;})"
            ".map(n=>((n.innerText||n.textContent)||'').trim()))")
        return json.loads(raw or "[]")
    except Exception:  # noqa: BLE001
        return []


def _chat_once(prompt, timeout, log, on_delta):
    """跑一轮豆包网页对话（内部用，不直接调）。"""
    tab, tid = _tab(log)
    try:
        _new_chat(tab, log)
        # 基线用「AI 回复条数」，不用总消息数：
        # 总数会把用户气泡也算进去，而新对话按钮有时没真正清空历史。
        baseline = len(_ai_msgs(tab))
        log("  豆包：基线 AI 回复 %d 条" % baseline)

        _fill_and_send(tab, prompt, log)
        log("  豆包：已发送，等待回复…")

        t0 = time.time()
        last = ""
        stable = 0
        while time.time() - t0 < timeout:
            time.sleep(CHAT_POLL)
            ai = _ai_msgs(tab)
            if len(ai) <= baseline:
                # 还没出新回复，顺便看一眼是不是报错
                err = _check_error(_tail(tab))
                if err:
                    raise RuntimeError("豆包返回错误: %s" % err)
                continue
            text = ai[-1].strip()
            if not text:
                continue
            if text != last:
                if on_delta and text.startswith(last) and len(text) > len(last):
                    on_delta(text[len(last):])
                last = text
                stable = 0
            else:
                stable += 1
                if stable >= CHAT_STABLE:
                    log("  豆包：回复完成 %d 字" % len(last))
                    return last
        if last:
            log("  豆包：超时返回已有 %d 字" % len(last))
            return last
        raise RuntimeError("豆包回复超时（%d 秒无内容）" % timeout)
    finally:
        try:
            tab.close()
        except Exception:  # noqa: BLE001
            pass


def chat(prompt, timeout=180, log=print, on_delta=None, retries=1):
    """豆包网页版对话 —— 裸 CDP 直连。

    bsk 0.6.0 在夸克上对 doubao.com/chat 取 snapshot 会报
    "Chrome blocked CDP access to another extension's content in this tab"，
    拿不到输入框，所以对话也必须走裸 CDP（和生图同一条路）。

    on_delta(delta) 用于流式增量推送。

    retries：失败重试次数。**只在还没往客户端推过任何内容时才重试**，
    否则会重复推送同一段文字。
    """
    pushed = {"n": 0}

    def _push(delta):
        if not delta:
            return
        pushed["n"] += len(delta)
        if on_delta:
            on_delta(delta)

    err = None
    for attempt in range(retries + 1):
        try:
            return _chat_once(prompt, timeout, log, _push)
        except Exception as e:  # noqa: BLE001
            err = e
            if pushed["n"]:
                # 已经推过内容给客户端了，重试会造成重复，直接抛
                raise
            if attempt < retries:
                log("  豆包：第 %d 次尝试失败（%s），重试" % (attempt + 1, e))
                time.sleep(3)
            else:
                log("  豆包：第 %d 次尝试失败（%s）" % (attempt + 1, e))
    raise err


def generate(prompt, timeout=POLL_TIMEOUT, log=print, refs=None, ratio=None, image_mode=None):
    """生图，返回原图 URL 列表。

    refs：本地参考图路径列表（按顺序对应提示词里的「第N张图」）。
    ratio：1:1 / 4:3 / 3:4 / 16:9 / 9:16 / 3:2 / 2:3，None 表示保持页面默认。
    image_mode：
        None（默认）= **只有带参考图才进「图片生成」模式** —— 那条路才能上传图、
                       才能选比例，但它吃「今日图片生成免费额度」；
                       不带参考图时保持老的对话模式，不消耗该额度。
        True  = 强制图片生成模式
        False = 强制对话模式（老流程，传不了参考图）

    ⚠️ 2026-12-03 实测：豆包「图片生成」模式有**每日免费额度**，
       连出 4 张后页面提示「今日图片生成免费额度已用完」；对话模式让它画图不受这个限制。
    """
    need_img = image_mode if image_mode is not None else bool(refs)
    tab, tid = _tab(log)
    try:
        _new_chat(tab, log)
        if need_img:
            mode = _enter_image_mode(tab, log)
            log("  豆包：图片生成模式 %s" % mode)
            if ratio:
                st = _set_ratio(tab, ratio, log)
                log("  豆包：比例 %s" % st)
                if st.startswith("NO_CTRL"):
                    # 2026-12-03 起豆包新版 UI（底部技能胶囊那一版）已下线「自动比例」下拉，
                    # 页面上再也没有比例控件，只能靠提示词尾部的「（画面比例 X:Y）」让模型自己理解。
                    log("  豆包：比例靠提示词语义控制（新版 UI 无比例下拉，非故障）")
        baseline = _imgs(tab)
        log("  豆包：基线图 %d 张" % len(baseline))
        if refs:
            _upload_refs(tab, refs, log)
        _fill_and_send(tab, prompt, log)

        t0 = time.time()
        while time.time() - t0 < timeout:
            time.sleep(3)
            cur = _imgs(tab)
            body = _tail(tab)
            err = _check_error(body)
            # 前 8 秒不判错：页面可能还挂着上一轮残留的提示，等本轮回复开始再说
            if err and time.time() - t0 > 8:
                raise RuntimeError("豆包返回错误: %s | %s" % (err, body[-120:].replace("\n", "/")))
            new = cur - baseline
            if new:
                time.sleep(2)  # 等大图加载完
                urls = []
                raw = json.loads(tab.eval(
                    "JSON.stringify([...document.querySelectorAll('img')]"
                    ".filter(x=>(x.src||'').includes('rc_gen_image')&&(x.naturalWidth||0)>200)"
                    ".map(x=>x.currentSrc||x.src))"))
                for u in raw:
                    if u.split("?")[0] in new:
                        urls.append(u)
                if urls:
                    log("  豆包：出图 %d 张（%.0fs）" % (len(urls), time.time() - t0))
                    return urls
        raise RuntimeError("豆包生成超时 %ds，页面尾部: %s" % (timeout, _tail(tab)[-150:].replace("\n", "/")))
    finally:
        try:
            tab.close()
        except Exception:  # noqa: BLE001
            pass


def ready():
    out = {"cdp": False, "tab": False, "logged_in": None}
    try:
        out["cdp"] = True
        t = cdp.find(_is_doubao)
        out["tab"] = bool(t)
        if t:
            tab = cdp.Tab(t["webSocketDebuggerUrl"], timeout=12)
            ok, logged = _probe(tab)
            out["logged_in"] = logged if ok else None
            tab.close()
    except Exception as e:  # noqa: BLE001
        out["error"] = str(e)
    return out


if __name__ == "__main__":
    import sys
    print(json.dumps(ready(), ensure_ascii=False))
    if len(sys.argv) > 1:
        p = sys.argv[1]
        n = int(sys.argv[2]) if len(sys.argv) > 2 else 1
        for i in range(n):
            urls = generate(p)
            print("URLS", json.dumps(urls, ensure_ascii=False))
