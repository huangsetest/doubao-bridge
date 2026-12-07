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
    time.sleep(7)
    return cdp.Tab(t["webSocketDebuggerUrl"], timeout=25), CHAT_HOME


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
    """等豆包页面真正可用：编辑器挂载 + 「技能」按钮出现。"""
    for i in range(tries):
        try:
            ok = tab.eval(
                "(()=>{const ed=document.querySelector('[contenteditable=\"true\"]');"
                "const sk=[...document.querySelectorAll('button,[role=button]')]"
                ".filter(e=>e.offsetParent!==null)"
                ".some(e=>/^(技能|更多技能)$/.test((e.innerText||'').trim()));"
                "return (ed&&sk)?'READY':'WAIT'})()")
            if ok == "READY":
                log("  豆包：页面就绪（%ds）" % ((i + 1) * 2))
                return True
        except Exception:  # noqa: BLE001
            pass
        time.sleep(2)
    return False


def _new_video_chat(tab, log):
    """点「新对话」→「技能」→「视频生成」进入视频模式。"""
    if not _wait_ready(tab, log):
        raise RuntimeError("豆包页面未就绪（编辑器或技能栏未出现）")

    tab.eval(
        "(()=>{const b=[...document.querySelectorAll('[data-testid],button,div[role=button]')]"
        ".find(e=>/^新对话/.test((e.innerText||'').trim().replace(/\\s+/g,' '))&&e.offsetParent!==null);"
        "if(b){b.click();return 'OK'}return 'NONE'})()")
    time.sleep(3)

    # 兼容旧版（独立按钮）与新版（技能面板）
    r = tab.eval(
        "(()=>{const b=[...document.querySelectorAll('button')]"
        ".find(e=>(e.innerText||'').trim()==='视频生成'&&e.offsetParent!==null);"
        "if(!b) return 'NONE';b.click();return 'OK'})()")
    if "OK" not in r:
        # 技能面板可能要点两次才展开（首次点击有时只是聚焦输入区）
        for attempt in range(3):
            _open_skill_panel(tab, log)
            time.sleep(2.5)
            cr = _click_video_skill(tab, log)
            if "CLICKED" in cr:
                break
            time.sleep(2)
    time.sleep(3)

    ph = _placeholder(tab)
    log("  豆包：视频模式 placeholder=%s" % ph)
    if "视频" not in ph:
        raise RuntimeError("豆包未进入视频模式（placeholder=%s）" % (ph or "空"))
    return ph


def _upload(tab, image_path, log):
    doc = tab.send("DOM.getDocument", depth=1)
    nid = tab.send("DOM.querySelector", nodeId=doc["root"]["nodeId"],
                   selector='input[data-testid="upload-file-input"]')
    if not nid.get("nodeId"):
        raise RuntimeError("找不到 upload-file-input")
    tab.send("DOM.setFileInputFiles", files=[image_path], nodeId=nid["nodeId"])
    # 等缩略图出现（blob: src）
    for _ in range(20):
        time.sleep(1.5)
        try:
            n = tab.eval(
                "(()=>{const c=document.querySelector('[data-testid=\"chat_input_input\"]');"
                "if(!c) return '-1';let z=c;for(let i=0;i<8&&z;i++)z=z.parentElement;"
                "return z?String(z.querySelectorAll('img').length):'-1'})()")
            if int(n) >= 1:
                log("  豆包：图片已挂载（等待上传完成…）")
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


def _generate_video_legacy(image_path, motion_prompt, timeout=GEN_TIMEOUT, log=print):
    """图生视频，返回视频 bytes（原实现）。"""
    tab, url0 = _tab(log)
    try:
        _new_video_chat(tab, log)
        _upload(tab, image_path, log)
        _paste(tab, motion_prompt)
        r = _send(tab)
        log("  豆包：脚本发送 %s" % r)
        if "SENT" not in r:
            raise RuntimeError("发送失败（发送按钮不可用）")

        # 等脚本回复
        base_done = _count(tab, "你的视频生成好了")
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

        # 等生成完成（计数增长）
        t0 = time.time()
        while time.time() - t0 < timeout:
            time.sleep(8)
            c = _count(tab, "你的视频生成好了")
            if c > base_done and _card_count(tab) > base_cards:
                log("  豆包：视频生成完毕（%.0fs，卡片 %d→%d）"
                    % (time.time() - t0, base_cards, _card_count(tab)))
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
                   timeout=900, log=print):
    """桥接统一接口，返回 [(bytes, "mp4")]。

    豆包视频是**图生视频 + 二次确认**：先给首帧图和运动描述，它会回一版分镜脚本，
    再发「确认」才开始生成。所以必须有 1 张首帧图。
    （时长/比例由豆包自己的视频卡片决定，这里只透传，实际以页面为准。）
    """
    refs = [str(p) for p in (refs or []) if p]
    if not refs:
        raise RuntimeError("豆包视频需要 1 张参考图（首帧）")
    data = _generate_video_legacy(refs[0], prompt, timeout=timeout, log=log)
    return [(data, "mp4")]


def ready():
    try:
        tab, _ = _tab(log=lambda *a: None)
        txt = tab.eval("(()=>document.body.innerText.slice(0,400))()")
        return {"cdp": True, "tab": True,
                "logged_in": not ("登录" in (txt or "")[:300])}
    except Exception as e:  # noqa: BLE001
        return {"cdp": False, "tab": False, "logged_in": False, "error": str(e)}
