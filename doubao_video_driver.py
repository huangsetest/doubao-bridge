# -*- coding: utf-8 -*-
"""豆包网页图生视频驱动 —— 裸 CDP（分镜1 实测流程封装）。

流程：新对话 → 点「视频生成」→ 上传图 → paste 提示词 → 发送
      → 豆包回脚本 → 发「确认」→ 等生成完 → 点击卡片 → video src → 下载。

坑位（实测）：
- tiptap 输入：Input.insertText/execCommand 全无效，必须 DataTransfer paste 事件；
- 视频卡片懒加载：坐标点击中心后 <video> 才挂载；
- fiber 深递归会卡死 evaluate，标签冻结只能关标签重开；
- 「你的视频生成好了」要按出现次数计数，避免旧消息误判。
"""
import json
import time
import urllib.request

import quark_cdp as cdp

CHAT_HOME = "https://www.doubao.com/chat/"
GEN_TIMEOUT = 420


def _doubao_tabs():
    return [t for t in cdp.targets()
            if t.get("type") == "page" and "doubao.com/chat" in (t.get("url") or "")]


def _tab(log):
    """每次都开**全新标签页**。

    ⚠️ 2026-12-05 实测坑：复用旧标签页会让「你的视频生成好了」计数和
    `[class*=block-video]` 末位卡片都指向**上一轮**的成片，导致拿到旧视频
    却报成功（md5 与上次完全相同）。必须每次新开页面，基线才干净。
    """
    t = cdp.new_tab(CHAT_HOME)
    log("  豆包：新建标签页 %s" % t["id"][:8])
    tab = cdp.Tab(t["webSocketDebuggerUrl"], timeout=25)
    try:
        # ⚠️ 2026-12-09 实测：标签页在**后台**时豆包会延迟渲染底部参数栏（模型/时长），
        # 表现为「参数栏未就绪」→ 找不到模型按钮 → 时长永远停在默认 10s。
        # 把标签页提到前台，参数栏 0s 就绪。
        tab.send("Page.bringToFront")
    except Exception:  # noqa: BLE001
        pass
    time.sleep(7)
    return tab, CHAT_HOME


def _paste(tab, text):
    tab.eval(
        "(()=>{const e=document.querySelector('[contenteditable=\"true\"]');"
        "if(!e) return 'NO_EDITOR';e.focus();"
        "const dt=new DataTransfer();dt.setData('text/plain'," +
        json.dumps(text, ensure_ascii=False) + ");"
        "e.dispatchEvent(new ClipboardEvent('paste',{clipboardData:dt,bubbles:true,cancelable:true}));"
        "return 'PASTED'})()")
    time.sleep(0.8)


def _send(tab):
    r = tab.eval(
        "(()=>{const b=[...document.querySelectorAll('button')]"
        ".find(x=>x.getAttribute('aria-label')==='发送');"
        "if(!b||b.disabled) return 'NO_SEND';"
        "for(const t of ['pointerdown','mousedown','pointerup','mouseup','click'])"
        "{b.dispatchEvent(new MouseEvent(t,{bubbles:true,cancelable:true,view:window}))}"
        "return 'SENT'})()")
    time.sleep(3)
    return r


def _count(tab, needle):
    try:
        n = tab.eval(
            "(()=>{const t=document.body.innerText;"
            "return String(t.split(" + json.dumps(needle, ensure_ascii=False) + ").length-1)})()")
        return int(n)
    except Exception:  # noqa: BLE001
        return 0


def _click_video_skill(tab, log):
    """点技能面板里的「视频生成」（2026-12-05 豆包改版：不再是独立按钮）。

    结构：LI > BUTTON.flex.h-32 > SPAN... > SPAN(文本「视频生成」)
    """
    r = tab.eval(
        "(()=>{const leaves=[...document.querySelectorAll('*')].filter(e=>"
        "e.children.length===0&&(e.innerText||'').trim()==='视频生成'&&e.offsetParent!==null);"
        "if(!leaves.length) return 'NOT_FOUND';"
        "let t=leaves[0];for(let i=0;i<4&&t.parentElement;i++){"
        "if(t.parentElement.tagName==='BUTTON'||t.parentElement.getAttribute('role')==='button')"
        "{t=t.parentElement;break}t=t.parentElement}"
        "t.click();return 'CLICKED '+t.tagName})()")
    log("  豆包：点视频生成 -> %s" % r)
    return r


def _open_skill_panel(tab, log):
    """展开「技能」面板（「视频生成」藏在里面）。

    2026-12-07 豆包改版：侧栏「技能」被收进「更多技能」，不再有精确等于「技能」
    的可见按钮。按 技能 / 更多技能 顺序找，兼容新旧版。
    """
    r = tab.eval(
        "(()=>{const bs=[...document.querySelectorAll('button,[role=button]')]"
        ".filter(e=>e.offsetParent!==null);"
        "let b=bs.find(e=>(e.innerText||'').trim()==='技能');"
        "if(!b) b=bs.find(e=>(e.innerText||'').trim()==='更多技能');"
        "if(!b) return 'NO_SKILL_BTN';b.click();return 'CLICKED'})()")
    log("  豆包：展开技能面板 -> %s" % r)
    return r


def _placeholder(tab):
    try:
        return tab.eval(
            "(()=>{const e=document.querySelector('[contenteditable=\"true\"] p');"
            "return e?(e.getAttribute('data-placeholder')||''):''})()") or ""
    except Exception:  # noqa: BLE001
        return ""


def _wait_ready(tab, log, tries=30):
    """等豆包页面真正可用：编辑器挂载 + 技能/视频生成入口出现。

    ⚠️ 2026-12-09 实测：新版首页已经没有独立的「技能」按钮，
    快捷入口直接是「视频生成 / 图片生成 / PPT 生成…」（可能是 div 不是 button），
    只认 `button,[role=button]` + 文本 `^(技能|更多技能)$` 会一直 WAIT 到超时。
    现在放宽：任一 `技能/更多技能/视频生成` 文本可见即可。
    """
    for i in range(tries):
        try:
            ok = tab.eval(
                "(()=>{const ed=document.querySelector('[contenteditable=\"true\"]');"
                "const ent=[...document.querySelectorAll('button,[role=button],div,span,a')]"
                ".filter(e=>e.offsetParent!==null&&(e.innerText||'').trim().length<=8)"
                ".some(e=>/^(技能|更多技能|视频生成)$/.test((e.innerText||'').replace(/\\s+/g,' ').trim()));"
                "return (ed&&ent)?'READY':'WAIT'})()")
            if ok == "READY":
                log("  豆包：页面就绪（%ds）" % ((i + 1) * 2))
                return True
        except Exception:  # noqa: BLE001
            pass
        time.sleep(2)
    return False


def _new_video_chat(tab, log):
    """点「新对话」→「视频生成」进入视频模式（兼容新版无「技能」按钮的 UI）。"""
    if not _wait_ready(tab, log):
        raise RuntimeError("豆包页面未就绪（编辑器或技能栏未出现）")

    tab.eval(
        "(()=>{const b=[...document.querySelectorAll('[data-testid],button,div[role=button]')]"
        ".find(e=>/^新对话/.test((e.innerText||'').trim().replace(/\\s+/g,' '))&&e.offsetParent!==null);"
        "if(b){b.click();return 'OK'}return 'NONE'})()")
    time.sleep(3)

    # 新版首页把入口做成了快捷 chip（可能是 div/span），旧版是「技能」面板里的按钮。
    # 两个路径都试，并且**按 placeholder 是否变成「视频」来判定成功**，失败就重试。
    # ⚠️ 2026-12-09 实测：标签页提到前台后页面渲染变快，但入口可能还没挂载，
    # 只点一次会静默落到普通对话模式（placeholder=发消息或按住空格说话…）。
    click_js = (
        "(()=>{const cand=[...document.querySelectorAll('button,[role=button],div,span,a')]"
        ".filter(e=>e.offsetParent!==null&&(e.innerText||'').replace(/\\s+/g,' ').trim()==='视频生成');"
        "if(!cand.length) return 'NONE';"
        "cand.sort((a,b)=>a.getBoundingClientRect().width-b.getBoundingClientRect().width);"
        "let e=cand[0];"
        "const clk=e.closest('button,[role=button]')||e;"
        "for(const t of ['pointerdown','mousedown','pointerup','mouseup','click'])"
        "{try{clk.dispatchEvent(new MouseEvent(t,{bubbles:true,cancelable:true,view:window}));}catch(err){}}"
        "return 'OK';})()")

    ph = ""
    for attempt in range(6):
        r = tab.eval(click_js)
        if "OK" not in str(r):
            _open_skill_panel(tab, log)
            time.sleep(2)
            r = _click_video_skill(tab, log)
            log("  豆包：技能面板路径 -> %s" % r)
        for _ in range(10):
            time.sleep(1)
            ph = _placeholder(tab)
            if "视频" in (ph or ""):
                break
        if "视频" in (ph or ""):
            break
        log("  豆包：进视频模式未生效（第 %d 次，placeholder=%s）" % (attempt + 1, ph))

    log("  豆包：视频模式 placeholder=%s" % ph)
    if "视频" not in (ph or ""):
        raise RuntimeError("豆包未进入视频模式（placeholder=%s）" % (ph or "空"))
    # 参数栏（模型/时长）比编辑器晚挂载，先等它
    _wait_params_bar(tab, log)
    return ph


def _click_xy(tab, x, y, wait=1.0):
    """用 CDP 派发真实鼠标事件点击坐标。

    ⚠️ Radix 菜单项只认真实指针事件（带坐标）；JS 合成的 MouseEvent
    会被忽略或点不中（实测：菜单里只有最后两项能生效）。
    """
    tab.send("Input.dispatchMouseEvent", type="mouseMoved", x=int(x), y=int(y), buttons=0)
    time.sleep(0.12)
    tab.send("Input.dispatchMouseEvent", type="mousePressed", x=int(x), y=int(y),
             button="left", buttons=1, clickCount=1)
    time.sleep(0.12)
    tab.send("Input.dispatchMouseEvent", type="mouseReleased", x=int(x), y=int(y),
             button="left", buttons=0, clickCount=1)
    time.sleep(wait)


def _click_js(tab, expr):
    """用 JS 合成完整 pointer 事件序列点击。

    ⚠️ 2026-12-07 实测：豆包参数栏是 Radix UI menu trigger
    （`aria-haspopup="menu"`），只发 CDP `Input.dispatchMouseEvent` 的
    mousePressed/mouseReleased **打不开**面板；必须走
    pointerdown→mousedown→pointerup→mouseup→click 全序列。
    """
    return tab.eval(
        "(()=>{const e=(" + expr + ");"
        "if(!e) return 'NOT_FOUND';"
        "for(const t of ['pointerdown','mousedown','pointerup','mouseup','click'])"
        "{try{e.dispatchEvent(new MouseEvent(t,{bubbles:true,cancelable:true,view:window}));}"
        "catch(err){}}"
        "return 'CLICKED';})()")


def _param_btn(tab, kind):
    """找底部参数栏按钮：kind='model' → '模型 Seedance 2.0 Mini'；kind='duration' → '自动 · 10s'。"""
    if kind == "model":
        pat = "e.getAttribute('data-input-engine-actionbar-render-entry-key')==='video-generation-params-panel'"
    else:
        pat = "/^自动\\s*·\\s*\\d+\\s*s$/.test(t)"
    return tab.eval(
        "(()=>{const bs=document.querySelectorAll('button');"
        "for(let i=0;i<bs.length;i++){const e=bs[i];"
        "if(e.offsetParent===null) continue;"
        "const t=(e.innerText||'').replace(/\\s+/g,' ').trim();"
        "if(!t||t.length>26) continue;"
        + ("if(e.getAttribute('data-input-engine-actionbar-render-entry-key')==='video-generation-params-panel'"
           "&&/^模型/.test(t)) return 'FOUND';" if kind == "model"
           else "if(/^自动\\s*·\\s*\\d+\\s*s$/.test(t)) return 'FOUND';") +
        "}return 'NONE';})()")


def _current_model(tab):
    """当前模型名（底部 '模型 Seedance 2.0 Mini' 按钮里的模型部分）。"""
    try:
        r = tab.eval(
            "(()=>{const bs=document.querySelectorAll('button');"
            "for(let i=0;i<bs.length;i++){const e=bs[i];"
            "if(e.offsetParent===null) continue;"
            "const t=(e.innerText||'').replace(/\\s+/g,' ').trim();"
            "if(t.indexOf('模型')===0&&t.length<40){"
            "return t.slice(2).trim();}}"
            "return '';})()")
        return (r or "").strip()
    except Exception:  # noqa: BLE001
        return ""


def _wait_params_bar(tab, log, tries=20):
    """等底部参数栏（模型/时长按钮）渲染出来。

    ⚠️ 2026-12-07 实测：进入视频模式后参数栏不是立刻就绪，
    早一步找会「找不到模型按钮」，得轮询等它挂载。
    """
    for i in range(tries * 4):
        try:
            ok = tab.eval(
                "(()=>{const bs=document.querySelectorAll('button');"
                "for(let i=0;i<bs.length;i++){const e=bs[i];"
                "if(e.offsetParent===null) continue;"
                "const t=(e.innerText||'').replace(/\\s+/g,' ').trim();"
                "if(t.indexOf('模型')===0&&t.length<40) return 'YES';}"
                "return 'NO';})()")
            if ok == "YES":
                log("  豆包：参数栏就绪（%.0fs）" % (i * 0.5))
                return True
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.5)
    log("  豆包：参数栏未就绪")
    return False


def _click_menu_item(tab, want, log, exact=True):
    """点 Radix 菜单里文本等于 want 的项。

    ⚠️ 2026-12-07 实测坑：
    - 菜单项是 role=menuitem，首个 span 是名称（后面跟 '升级' 等角标）
    - 点**文字 span** Radix 不选中；点 menuitem 自身中心才行
    - JS 合成 MouseEvent 与 CDP 坐标事件各有失效场景，这里两种都试
    返回 True 表示已点。
    """
    # 定位 menuitem 中心坐标
    pos = tab.eval(
        "(()=>{const want=" + json.dumps(want) + ";"
        "const menus=[...document.querySelectorAll('[role=menu]')].filter(e=>e.offsetParent!==null);"
        "for(const m of menus){"
        "const items=m.querySelectorAll('[role=menuitem],[role=menuitemradio],[role=menuitemcheckbox]');"
        "for(let i=0;i<items.length;i++){const it=items[i];"
        "if(it.offsetParent===null) continue;"
        "const sp=it.querySelector('span');"
        "const t=(sp?sp.textContent:(it.textContent||'')).replace(/\\s+/g,' ').trim();"
        "if(t!==want) continue;"
        "const rc=it.getBoundingClientRect();"
        "if(rc.width<10||rc.height<10) continue;"
        "return JSON.stringify({x:Math.round(rc.x+rc.width/2),y:Math.round(rc.y+rc.height/2)});}}"
        "return 'null';})()")
    if pos == "null" or not pos:
        # 退化：菜单项不是 role=menuitem 时，找文本匹配的叶子元素
        pos = tab.eval(
            "(()=>{const want=" + json.dumps(want) + ";"
            "const menus=[...document.querySelectorAll('[role=menu]')].filter(e=>e.offsetParent!==null);"
            "for(const m of menus){"
            "const all=m.querySelectorAll('span,div,button,label');"
            "for(let i=0;i<all.length;i++){const e=all[i];"
            "if(e.offsetParent===null) continue;"
            "const t=(e.textContent||'').replace(/\\s+/g,' ').trim();"
            "if(t.toLowerCase()!==want.toLowerCase()) continue;"
            "const rc=e.getBoundingClientRect();"
            "if(rc.width<10||rc.height<10) continue;"
            "return JSON.stringify({x:Math.round(rc.x+rc.width/2),y:Math.round(rc.y+rc.height/2)});}}"
            "return 'null';})()")
    if pos == "null" or not pos:
        return False
    o = json.loads(pos)
    # 策略 1：JS 合成事件（点 menuitem 本身）
    tab.eval(
        "(()=>{const want=" + json.dumps(want) + ";"
        "const menus=[...document.querySelectorAll('[role=menu]')].filter(e=>e.offsetParent!==null);"
        "for(const m of menus){"
        "const items=m.querySelectorAll('[role=menuitem],[role=menuitemradio],[role=menuitemcheckbox]');"
        "for(let i=0;i<items.length;i++){const it=items[i];"
        "if(it.offsetParent===null) continue;"
        "const sp=it.querySelector('span');"
        "const t=(sp?sp.textContent:(it.textContent||'')).replace(/\\s+/g,' ').trim();"
        "if(t!==want) continue;"
        "for(const ev of ['pointerdown','mousedown','pointerup','mouseup','click'])"
        "{try{it.dispatchEvent(new MouseEvent(ev,{bubbles:true,cancelable:true,view:window}));}catch(err){}}"
        "return 'CLICKED';}}"
        "return 'NONE';})()")
    time.sleep(1.2)
    return True


def _pick_model(tab, want, log):
    """把模型切到 want（如 'Seedance 2.0 Mini'）。

    2026-12-07 实测：下拉是 Radix menu，选项文本形如
    'Seedance 2.5 升级 旗舰视频标杆 • 5 倍消耗'（首行是模型名，后面是描述）。
    ⚠️ 'Seedance 2.0' 是 'Seedance 2.0 Fast' / 'Seedance 2.0 Mini' 的前缀，
    必须**首行精确匹配**，否则会切到 Fast 或 Mini。
    """
    if not want:
        return True
    _wait_params_bar(tab, log)
    cur = _current_model(tab)
    if cur and cur.lower() == want.lower():
        log("  豆包：模型已是 %s" % cur)
        return True

    # 打开模型下拉：用 JS 合成事件（实测 Radix trigger 只对这个响应；
    # CDP 坐标点虽然会置 aria-expanded，但菜单内容不渲染）
    r = _click_js(tab,
                  "[...document.querySelectorAll('button')].find(e=>{"
                  "if(e.offsetParent===null) return false;"
                  "const t=(e.innerText||'').replace(/\\s+/g,' ').trim();"
                  "return t.indexOf('模型')===0&&t.length<40;})")
    if "CLICKED" not in str(r):
        log("  豆包：找不到模型按钮（%s）" % r)
        return False
    time.sleep(2.0)

    # 选项：菜单容器内的 menuitem。模型名在 `div.flex > span.truncate` 里，
    # 旁边还挂着「升级 / 2 倍消耗」角标和描述行。
    # ⚠️ 2026-12-09 实测：item 的**第一个 span 是 hidden="" 的占位**，
    # 老写法 `it.querySelector('span').textContent` 会拿到整段长文本
    # （"Seedance 2.5 升级 旗舰视频标杆 • 5 倍消耗"），永远匹配不上 →
    # 模型一直停在 Mini，调用方却以为换成了别的型号。
    # 现在改成：找**可见的叶子 span**，其文本精确等于模型名，再点它的 menuitem。
    r = tab.eval(
        "(()=>{const want=" + json.dumps(want) + ".toLowerCase();"
        "const menus=[...document.querySelectorAll('[role=menu]')].filter(e=>e.offsetParent!==null);"
        "for(const m of menus){"
        "const items=m.querySelectorAll('[role=menuitem],[role=menuitemradio]');"
        "for(const it of items){"
        "if(it.offsetParent===null) continue;"
        "const spans=[...it.querySelectorAll('span')].filter(s=>!s.hidden&&s.offsetParent!==null&&!s.children.length);"
        "const hit=spans.find(s=>(s.innerText||'').replace(/\\s+/g,' ').trim().toLowerCase()===want);"
        "if(!hit) continue;"
        "const rc=it.getBoundingClientRect();"
        "if(rc.width<10||rc.height<10) continue;"
        "for(const ev of ['pointerdown','mousedown','pointerup','mouseup','click'])"
        "{try{it.dispatchEvent(new MouseEvent(ev,{bubbles:true,cancelable:true,view:window}));}catch(err){}}"
        "return 'CLICKED';}}"
        "return 'NONE';})()")
    if "CLICKED" not in str(r):
        # 兜底：老结构（首个 span 就是模型名）
        if not _click_menu_item(tab, want, log):
            log("  豆包：模型下拉里没有 %s" % want)
            return False
    time.sleep(2.0)
    now = _current_model(tab)
    if now and now.lower() == want.lower():
        log("  豆包：切换模型 -> %s (OK)" % now)
        return True

    # 切换没生效：多半是点了带「升级」角标的付费型号 → 弹出豆包订阅窗。
    # 老代码只记一句「未生效」就继续跑，结果**用错的型号出片**，比报错更坑。
    # 这里关掉付费窗再试一次，仍失败就明确报错。
    _close_popover(tab)
    time.sleep(0.8)
    now = _current_model(tab)
    if now and now.lower() == want.lower():
        log("  豆包：切换模型 -> %s (OK，关闭付费窗后生效)" % now)
        return True
    log("  豆包：切换模型 -> %s (未生效)" % (now or "?"))
    raise RuntimeError(
        "豆包：模型没能切到「%s」（页面停在「%s」）—— 该型号可能需要豆包会员/升级，"
        "换个免费型号（Seedance 2.0 Mini / 2.0 Fast）再试" % (want, now or "?"))


_DUR_BTN = ("[...document.querySelectorAll('button')].find(e=>{"
            "if(e.offsetParent===null) return false;"
            "const t=(e.innerText||'').replace(/\\s+/g,' ').trim();"
            "return /^(自动|\\d+:\\d+)\\s*·\\s*\\d+\\s*s$/.test(t)&&t.length<24;})")


def _dur_secs(tab):
    """当前时长（秒），从参数栏按钮 '自动 · 10s' / '9:16 · 15s' 里读。"""
    try:
        r = tab.eval(
            "(()=>{const bs=document.querySelectorAll('button');"
            "for(let i=0;i<bs.length;i++){const e=bs[i];"
            "if(e.offsetParent===null) continue;"
            "const t=(e.innerText||'').replace(/\\s+/g,' ').trim();"
            "if(t.length>24) continue;"
            "const m=t.match(/(\\d+)\\s*s$/);"
            "if(m&&/^(自动|\\d+:\\d+)/.test(t)) return m[1];}"
            "return '';})()")
        return int(r) if r not in ("", None) else None
    except Exception:  # noqa: BLE001
        return None


def _press_key(tab, key, code, vk, n=1, gap=0.28):
    for _ in range(n):
        tab.send("Input.dispatchKeyEvent", type="keyDown", key=key, code=code,
                 windowsVirtualKeyCode=vk)
        tab.send("Input.dispatchKeyEvent", type="keyUp", key=key, code=code,
                 windowsVirtualKeyCode=vk)
        time.sleep(gap)


def _close_popover(tab):
    for _ in range(2):
        tab.send("Input.dispatchKeyEvent", type="keyDown", key="Escape",
                 code="Escape", windowsVirtualKeyCode=27)
        tab.send("Input.dispatchKeyEvent", type="keyUp", key="Escape",
                 code="Escape", windowsVirtualKeyCode=27)
        time.sleep(0.35)


def _pick_duration(tab, want, log):
    """把时长切到 want 秒。

    ⚠️ 2026-12-09 实测（UI 已改版）：点「自动 · 10s」弹出的**不是菜单**，而是一个参数弹层：
       - 上半部分是「比例」chips：自动 / 3:4 / 4:3 / 9:16 / 16:9 / 1:1 / 21:9
       - 下半部分是「时长」**滑块**：`[role=slider]`，aria-valuemin=0 / aria-valuemax=11，
         **档位 = 秒数 − 4**（0→4s，6→10s，11→15s）
    所以老代码「在菜单里点文本 15s」永远点不到 → 页面一直是 10s，而调用方以为设了 15s。
    新做法：聚焦滑块 → 按 End 到最大 → 用 ← 回退到目标秒数 → 用按钮文本复核。
    旧版 UI（真·菜单）作为兜底。
    """
    want = int(want or 0)
    if want <= 0:
        return True
    _wait_params_bar(tab, log)
    if _dur_secs(tab) == want:
        log("  豆包：时长已是 %ds" % want)
        return True

    r = _click_js(tab, _DUR_BTN)
    if "CLICKED" not in str(r):
        log("  豆包：找不到时长按钮（%s）" % r)
        return False
    time.sleep(1.6)

    ok = False
    has_slider = tab.eval(
        "(()=>String([...document.querySelectorAll('[role=slider]')]"
        ".some(e=>e.offsetParent!==null)))()") == "true"
    if has_slider:
        tab.eval("(()=>{const s=[...document.querySelectorAll('[role=slider]')]"
                 ".find(e=>e.offsetParent!==null);if(s){s.focus();return 'F'}return 'N'})()")
        time.sleep(0.3)
        _press_key(tab, "End", "End", 35, gap=0.7)
        top = _dur_secs(tab)
        if top == want:
            ok = True
        elif top and top > want:
            _press_key(tab, "ArrowLeft", "ArrowLeft", 37, n=top - want)
            time.sleep(0.5)
            ok = _dur_secs(tab) == want
        else:
            log("  豆包：该模型时长上限 %ss，设不到 %ss（需要换模型或降时长）" % (top, want))
    if not ok:
        # 旧版 UI：时长是 Radix 菜单项
        if _click_menu_item(tab, "%ds" % want, log):
            time.sleep(1.2)
            ok = _dur_secs(tab) == want

    _close_popover(tab)
    now = _dur_secs(tab)
    log("  豆包：切换时长 -> %ss (%s)" % (now or "?", "OK" if ok else "未生效"))
    if not ok:
        raise RuntimeError(
            "豆包：时长没能设成 %ss（页面停在 %ss）—— 该模型可能不支持这个时长，"
            "请在节点里换一个时长或换模型" % (want, now or "?"))
    return True


def _set_ratio(tab, ratio, log):
    """在同一个参数弹层里点「比例」chip（自动 / 9:16 / 16:9 …）。

    ⚠️ 豆包驱动此前**完全忽略** ratio：节点里选了 9:16，页面实际还是「自动」。
    这里做成 best-effort：点不中就只记日志，不打断生成。
    """
    ratio = (ratio or "").strip()
    if not ratio:
        return True
    _wait_params_bar(tab, log)
    if "CLICKED" not in str(_click_js(tab, _DUR_BTN)):
        log("  豆包：找不到参数按钮，跳过比例")
        return False
    time.sleep(1.5)
    r = tab.eval(
        "(()=>{const want=" + json.dumps(ratio) + ";"
        "const cand=[...document.querySelectorAll('button,div,span')]"
        ".filter(e=>e.offsetParent!==null&&(e.innerText||'').replace(/\\s+/g,' ').trim()===want);"
        "if(!cand.length) return 'NOT_FOUND';"
        "cand.sort((a,b)=>a.getBoundingClientRect().width-b.getBoundingClientRect().width);"
        "const e=cand[0];const clk=e.closest('button,[role=radio],div')||e;"
        "for(const t of ['pointerdown','mousedown','pointerup','mouseup','click'])"
        "{try{clk.dispatchEvent(new MouseEvent(t,{bubbles:true,cancelable:true,view:window}));}catch(err){}}"
        "return 'CLICKED';})()")
    time.sleep(1.2)
    _close_popover(tab)
    log("  豆包：比例 -> %s (%s)" % (ratio, r))
    return True


def _upload(tab, image_paths, log):
    """上传参考图（支持 1~4 张，多图参考）。

    ⚠️ `input[data-testid="upload-file-input"]` 原生 multiple=true，
    一次传多个本地路径即可（2026-12-07 实测）。
    """
    image_paths = list(image_paths)
    doc = tab.send("DOM.getDocument", depth=1)
    nid = tab.send("DOM.querySelector", nodeId=doc["root"]["nodeId"],
                   selector='input[data-testid="upload-file-input"]')
    if not nid.get("nodeId"):
        raise RuntimeError("找不到 upload-file-input")
    tab.send("DOM.setFileInputFiles", files=image_paths, nodeId=nid["nodeId"])
    # 等缩略图出现（blob: src）
    for _ in range(20):
        time.sleep(1.5)
        try:
            n = tab.eval(
                "(()=>{const c=document.querySelector('[data-testid=\"chat_input_input\"]');"
                "if(!c) return '-1';let z=c;for(let i=0;i<8&&z;i++)z=z.parentElement;"
                "return z?String(z.querySelectorAll('img').length):'-1'})()")
            if int(n) >= len(image_paths):
                log("  豆包：图片已挂载 %s 张（等待上传完成…）" % n)
                break
        except Exception:  # noqa: BLE001
            pass
    # 等上传完成（进度百分比消失）
    for _ in range(30):
        time.sleep(2)
        try:
            z = tab.eval(
                "(()=>{const c=document.querySelector('[data-testid=\"chat_input_input\"]');"
                "let n=c;for(let i=0;i<8&&n;i++)n=n.parentElement;"
                "return n?n.innerText.replace(/\\s+/g,' ').slice(0,40):'?'})()")
            if "%" not in z:
                log("  豆包：上传完成")
                return
        except Exception:  # noqa: BLE001
            pass
    log("  豆包：上传状态未知，继续尝试发送")


def _card_count(tab):
    try:
        return int(tab.eval(
            "(()=>String(document.querySelectorAll('[class*=block-video]').length))()") or 0)
    except Exception:  # noqa: BLE001
        return 0


# 视频生成完成的文案提示（豆包版本不同措辞不同）：
#   旧版：「你的视频生成好了」
#   2026-12 新版：「视频已生成完成」
_DONE_NEEDLES = ("你的视频生成好了", "视频已生成完成")


def _done_count(tab):
    """统计「视频生成完成」文案的总出现次数（兼容新旧措辞）。"""
    total = 0
    for needle in _DONE_NEEDLES:
        total += _count(tab, needle)
    return total


def _generate_video_legacy(image_paths, motion_prompt, timeout=GEN_TIMEOUT, log=print,
                            model="", duration=0, ratio=""):
    """图生视频，返回视频 bytes（原实现）。"""
    tab, url0 = _tab(log)
    try:
        _new_video_chat(tab, log)
        # 参数栏：模型 + 比例 + 时长（必须在上传前定好，页面会随图片数变化）
        if model:
            _pick_model(tab, model, log)
        if ratio:
            _set_ratio(tab, ratio, log)
        if duration:
            _pick_duration(tab, duration, log)
        _upload(tab, image_paths, log)
        _paste(tab, motion_prompt)
        r = _send(tab)
        log("  豆包：脚本发送 %s" % r)
        if "SENT" not in r:
            raise RuntimeError("发送失败（发送按钮不可用）")

        # 等脚本回复
        base_done = _done_count(tab)
        base_cards = _card_count(tab)
        for _ in range(40):
            time.sleep(3)
            if "确认后我再开始生成视频" in _tail(tab):
                break
        else:
            raise RuntimeError("豆包未返回视频脚本: %s" % _tail(tab)[-100:])
        log("  豆包：脚本已出，发确认")
        _paste(tab, "确认")
        _send(tab)

        # 等生成完成（文案计数增长 或 卡片数增长，任一满足即算完成）
        t0 = time.time()
        while time.time() - t0 < timeout:
            time.sleep(8)
            c = _done_count(tab)
            cc = _card_count(tab)
            if c > base_done or cc > base_cards:
                log("  豆包：视频生成完毕（%.0fs，完成文案 %d→%d，卡片 %d→%d）"
                    % (time.time() - t0, base_done, c, base_cards, cc))
                break
        else:
            raise RuntimeError("视频生成超时 %ds" % timeout)

        # 点击最后一个视频卡片播放
        time.sleep(3)
        src = _mount_and_get_src(tab, log)
        if not src:
            raise RuntimeError("video 标签未加载，拿不到视频地址")
        log("  豆包：视频地址已取得 (%d chars)" % len(src))

        req = urllib.request.Request(src, headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
            "Referer": "https://www.doubao.com/"})
        data = urllib.request.urlopen(req, timeout=180).read()
        log("  豆包：下载 %.2f MB" % (len(data) / 1048576.0))
        return data
    finally:
        pass


def _mount_and_get_src(tab, log=print):
    """让结果卡片挂载出 <video> 并返回可下载地址。

    ⚠️ 两个实测坑（2026-12-03 修）：
    1. 卡片是「**悬停即挂载**」，不需要点击：`mouseMoved` 到卡片中心后
       `<video>` 立刻出现。之前用「坐标点击 y+height/3」总是打空——因为生成完
       页面滚在底部，卡片常跑到视口外，点击坐标落在视口外等于没点。
       必须先 `scrollIntoView({block:'center'})` 再悬停。
    2. 视频地址在 `<source src>` 里，`video.src` / `video.currentSrc` **都是空**
       （xgplayer 用 source 子元素），按 src 取会得到空串。
    """
    tab.eval("(()=>{const c=[...document.querySelectorAll('[class*=block-video]')];"
             "if(c.length) c[c.length-1].scrollIntoView({block:'center'});return 1})()")
    time.sleep(1.5)
    r = tab.eval(
        "(()=>{const c=[...document.querySelectorAll('[class*=block-video]')];"
        "if(!c.length) return 'null';const r=c[c.length-1].getBoundingClientRect();"
        "return JSON.stringify({x:r.x+r.width/2,y:r.y+r.height/2})})()")
    if r == "null":
        return ""
    pos = json.loads(r)
    x, y = int(pos["x"]), int(pos["y"])
    tab.send("Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y, buttons=0)
    time.sleep(1.2)
    for i in range(12):
        src = tab.eval(
            "(()=>{const v=[...document.querySelectorAll('video')].pop();"
            "if(!v) return '';const s=v.querySelector('source');"
            "return (s&&s.src)||v.currentSrc||v.src||''})()")
        if src:
            log("  豆包：video 已挂载（hover 第 %d 次探测）" % (i + 1))
            return src
        # 再补一次真实点击（有的版本需要点播放）
        if i == 3:
            tab.send("Input.dispatchMouseEvent", type="mousePressed", x=x, y=y,
                     button="left", buttons=1, clickCount=1)
            tab.send("Input.dispatchMouseEvent", type="mouseReleased", x=x, y=y,
                     button="left", buttons=0, clickCount=1)
        time.sleep(1.5)
    return ""


def _tail(tab):
    try:
        return tab.eval("(()=>document.body.innerText.slice(-300))()")
    except Exception:  # noqa: BLE001
        return ""


# ---------------------------------------------------------------- 统一接口
def generate_video(prompt, refs=None, duration=5, ratio="9:16", resolution="720P",
                   timeout=900, log=print, model=""):
    """桥接统一接口，返回 [(bytes, "mp4")]。

    豆包视频是**图生视频 + 二次确认**：先给首帧图和运动描述，它会回一版分镜脚本，
    再发「确认」才开始生成。所以至少有 1 张图。
    2026-12-07：支持多图（最多4张）、显式模型（如 Seedance 2.0 Mini）、
    显式时长（10s）。模型/时长由页面参数栏设置。
    """
    refs = [str(p) for p in (refs or []) if p]
    if not refs:
        raise RuntimeError("豆包视频需要 1 张参考图（首帧）")
    refs = refs[:4]  # 豆包多图参考上限 4 张
    data = _generate_video_legacy(refs, prompt, timeout=timeout, log=log,
                                  model=model, duration=duration, ratio=ratio)
    return [(data, "mp4")]


def ready():
    try:
        tab, _ = _tab(log=lambda *a: None)
        txt = tab.eval("(()=>document.body.innerText.slice(0,400))()")
        return {"cdp": True, "tab": True,
                "logged_in": not ("登录" in (txt or "")[:300])}
    except Exception as e:  # noqa: BLE001
        return {"cdp": False, "tab": False, "logged_in": False, "error": str(e)}
