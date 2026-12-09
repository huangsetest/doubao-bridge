# -*- coding: utf-8 -*-
"""腾讯元宝视频生成驱动（图生视频，裸 CDP 版）。

配方（2026-12-09 全部重新实测踩通）：
1. 入口：https://yuanbao.tencent.com/chat/ai-creation
   ⚠️ 页面**默认停在「图片生成」**，必须点「视频生成」切过去并校验 aria-selected；
   不切的话参数条是「智能比例 · 2K」、模型是 Hy Image3.5，挂图也挂不上。
2. 点击：所有按钮只能用 CDP 坐标点击，且 **mousePressed 必须带 buttons=1**
   （不带 buttons 时 Chrome 不当作真实点击，React 完全不响应；
    element.click() 同样无效）。
3. 参数：button[aria-label="比例"] 打开浮层 → 比例按文字点（aria-pressed 判选中）；
   时长是 **range slider**（input[type=range][aria-label="时长"]，min=0→4s，max=11→15s，
   value=N → (4+N)s，React 需原生 setter）。设完点空白关浮层。
4. 传图：**只能 DataTransfer + ClipboardEvent('paste') 派发到 .ql-editor**。
   ⚠️ DOM.setFileInputFiles 在这个站无效 —— file input 的 value 确实被写入
   （读得到 C:/fakepath/xxx.png），但 React 不处理，页面永远不出预览，
   最后卡在「参考图未挂到创作区」。合成 drop 也无效。
   图片先压到 768 长边（~80KB base64），原图 4MB 转 base64 太大。
5. 提示词：Quill .ql-editor + Input.insertText；发送按钮 [class*=SendButton_sendButton]。
6. 结果：跳到 /chat/xxx 对话页，完成后 body 出现「视频已生成，今天还能生成N个」，
   <video> 标签自动挂载（无需点击卡片），src 是 hunyuan-prod COS 直链可直接下载。
"""
import base64
import io
import json
import os
import time
import urllib.request

import quark_cdp as cdp

CREATION_URL = "https://yuanbao.tencent.com/chat/ai-creation"
_ERR_HINTS = ("额度", "不足", "开通", "失败", "违规", "频繁", "繁忙", "上限")


def _yuanbao_tab():
    for x in cdp.targets():
        if x.get("type") == "page" and "yuanbao.tencent.com" in x.get("url", ""):
            return cdp.attach(x)
    t = cdp.new_tab(CREATION_URL)
    time.sleep(6)
    return cdp.attach(t)


# ---------------------------------------------------------------- 底层动作
def _click(tab, x, y, pause=0.12):
    """CDP 坐标点击（元宝的 React 组件只认这个）。

    ⚠️ 必须带 buttons（按下=1 / 抬起=0）并在 press 与 release 之间留间隔。
       少了 buttons 参数，Chrome 不会把这次点击当成真实鼠标操作，
       按钮毫无反应（实测「视频生成」tab 的 aria-selected 一直是 false）。
    ⚠️ element.click() 同样无效，别图省事。
    """
    tab.send("Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y, buttons=0)
    time.sleep(pause)
    tab.send("Input.dispatchMouseEvent", type="mousePressed", x=x, y=y,
             button="left", buttons=1, clickCount=1)
    time.sleep(pause)
    tab.send("Input.dispatchMouseEvent", type="mouseReleased", x=x, y=y,
             button="left", buttons=0, clickCount=1)


def _center(tab, expr):
    """expr 取到元素就返回 (x, y) 中心坐标；取不到返回 None。"""
    r = tab.eval("(()=>{const e=%s;if(!e)return 'NONE';"
                 "const rc=e.getBoundingClientRect();"
                 "if(!rc.width||!rc.height)return 'NONE';"
                 "return JSON.stringify({x:Math.round(rc.x+rc.width/2),"
                 "y:Math.round(rc.y+rc.height/2)});})()" % expr)
    if not r or r == "NONE":
        return None
    d = json.loads(r)
    return d["x"], d["y"]


def _selected_mode(tab):
    return tab.eval("(()=>{const s=[...document.querySelectorAll('button[role=tab]')]"
                    ".find(x=>x.getAttribute('aria-selected')==='true');"
                    "return s?s.innerText.trim():'';})()") or ""


def _wait_ready(tab, timeout=30, log=print):
    """等创作页真正就绪：readyState=complete 且两个「生成」tab 都渲染出来。

    不能只 sleep 固定秒数 —— Page.navigate 之后是 SPA 重新挂载，
    太早点 tab 会点在还没绑定事件的按钮上，点了等于没点。
    """
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            d = json.loads(tab.eval(
                "JSON.stringify({rs:document.readyState,"
                "tabs:[...document.querySelectorAll('button[role=tab]')]"
                ".filter(e=>/^(图片生成|视频生成)$/.test(e.innerText.trim())).length})") or "{}")
            if d.get("rs") == "complete" and d.get("tabs", 0) >= 2:
                time.sleep(1.0)          # 再给 React 一拍去绑定事件
                return True
        except Exception:
            pass
        time.sleep(0.8)
    log("  元宝视频：创作页加载超时 %.0fs（继续硬试）" % (time.time() - t0))
    return False


def _ensure_video_mode(tab, log=print):
    """切到「视频生成」tab 并校验（返回 True 才算成功）。

    页面默认停在「图片生成」，不切过来的话：参数条是「智能比例 · 2K」（图片参数）、
    模型是 Hy Image3.5、点「添加图片」也挂不上参考图。
    之前元宝视频报「Uncaught / 参考图未挂到创作区」的根因就是这个。
    判断选中态用 button[role=tab] 的 aria-selected。
    """
    for n in range(5):
        if _selected_mode(tab) == "视频生成":
            return True
        pos = _center(tab, "[...document.querySelectorAll('button[role=tab]')]"
                           ".find(x=>x.innerText.trim()==='视频生成')")
        if not pos:
            log("  元宝视频：页面上找不到「视频生成」tab，等待重试")
            time.sleep(1.5)
            continue
        _click(tab, *pos)
        time.sleep(2.2)
        log("  元宝视频：切模式第 %d 次 → 当前 %s" % (n + 1, _selected_mode(tab) or "未知"))
    cur = _selected_mode(tab)
    if cur == "视频生成":
        return True
    raise RuntimeError("切不到「视频生成」模式（当前=%s）" % (cur or "未知"))


def _setup(tab, ratio="9:16", duration_value=4, log=print):
    """进视频生成模式，设比例/时长，然后关掉浮层。返回参数条文字。"""
    tab.send("Page.navigate", url=CREATION_URL)
    _wait_ready(tab, log=log)
    _ensure_video_mode(tab, log=log)

    # 比例和时长在同一个浮层里（入口就是参数条按钮「9:16 · 4s」）
    bar = _center(tab, "document.querySelector('button[aria-label=\"比例\"]')")
    if bar:
        _click(tab, *bar)
        time.sleep(1.2)
    else:
        log("  元宝视频：找不到参数条按钮")

    # 比例：浮层里按文字点，选中态看 aria-pressed
    picked = False
    for _ in range(2):
        pos = _center(tab, "[...document.querySelectorAll('button,[role=radio]')]"
                           ".find(x=>x.innerText.trim()==='%s'&&x.offsetParent!==null)" % ratio)
        if not pos:
            break
        _click(tab, *pos)
        time.sleep(0.9)
        picked = tab.eval("(()=>{const e=[...document.querySelectorAll('button,[role=radio]')]"
                          ".find(x=>x.innerText.trim()==='%s'&&x.offsetParent!==null);"
                          "return e?e.getAttribute('aria-pressed'):'NONE';})()" % ratio) == "true"
        if picked:
            break
    if not picked:
        log("  元宝视频：比例 %s 未确认选中（继续）" % ratio)

    # 时长是 range slider：min=0 → 4s，max=11 → 15s，React 要原生 setter
    ok = tab.eval("(()=>{const inp=document.querySelector('input[type=range][aria-label=\"时长\"]');"
                  "if(!inp)return 0;"
                  "const s=Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype,'value').set;"
                  "s.call(inp,'%d');"
                  "inp.dispatchEvent(new Event('input',{bubbles:true}));"
                  "inp.dispatchEvent(new Event('change',{bubbles:true}));return 1})()" % duration_value)
    time.sleep(0.6)

    # 关浮层：点创作区空白（同样要带 buttons，否则浮层不关、挡住后面的「添加图片」）
    tab.send("Input.dispatchMouseEvent", type="mousePressed", x=600, y=250,
             button="left", buttons=1, clickCount=1)
    time.sleep(0.1)
    tab.send("Input.dispatchMouseEvent", type="mouseReleased", x=600, y=250,
             button="left", buttons=0, clickCount=1)
    time.sleep(0.7)

    cur = tab.eval("(()=>{const b=document.querySelector('button[aria-label=\"比例\"]');"
                   "return b?b.innerText.replace(/\\n+/g,' '):'NONE'})()")
    log("  元宝视频：参数 %s（时长滑块 %s）" % (cur, "OK" if ok else "未找到"))
    return cur


def _img_payload(path, max_side=768):
    """读图并压到长边 768，返回 (base64, mime, 文件名)。

    paste 是把 base64 当字符串塞进 CDP 表达式，4MB 原图转 base64 有 5MB+，
    缩到 768 长边只有 80KB 左右，挂参考图完全够用。
    """
    try:
        from PIL import Image
        import io as _io
        im = Image.open(path).convert("RGB")
        im.thumbnail((max_side, max_side))
        buf = _io.BytesIO()
        im.save(buf, "JPEG", quality=80)
        return base64.b64encode(buf.getvalue()).decode(), "image/jpeg", "ref.jpg"
    except Exception:                                    # Pillow 缺失就退回原图
        with open(path, "rb") as f:
            raw = f.read()
        name = os.path.basename(path) or "ref.png"
        ext = (os.path.splitext(path)[1].lstrip(".") or "png").lower()
        return base64.b64encode(raw).decode(), "image/%s" % ext, name


def _has_preview(tab):
    return bool(tab.eval("(()=>[...document.querySelectorAll('[aria-label]')].some(e=>{"
                         "const a=e.getAttribute('aria-label')||'';"
                         "return a.startsWith('预览图片')||a==='删除文件';}))()"))


def _upload(tab, image_path, log=print):
    """挂参考图：只能走 DataTransfer + ClipboardEvent('paste')。

    ⚠️ DOM.setFileInputFiles 在元宝这个站**无效**：file input 的 value 确实写进去了
       （能读到 C:\\fakepath\\xxx.png），但 React 不处理，页面永远不出预览，
       最后卡在「参考图未挂到创作区（file input 已设置但页面无预览/删除按钮）」。
       合成 drop 也无效。只有往 .ql-editor 派发 paste 才会被当成附件接收。
    """
    if _has_preview(tab):
        log("  元宝视频：已有参考图，跳过上传")
        return
    b64, mime, fname = _img_payload(image_path)
    js = """(async()=>{
      const bin = atob(%s);
      const arr = new Uint8Array(bin.length);
      for (let i=0;i<bin.length;i++) arr[i]=bin.charCodeAt(i);
      const f = new File([arr], %s, {type:%s});
      const dt = new DataTransfer(); dt.items.add(f);
      const ed = document.querySelector('.ql-editor') || document.querySelector('[contenteditable="true"]');
      if (!ed) return 'NOED';
      ed.focus();
      ed.dispatchEvent(new ClipboardEvent('paste',
        {clipboardData: dt, bubbles: true, cancelable: true}));
      return 'DISPATCHED';
    })()""" % (json.dumps(b64), json.dumps(fname), json.dumps(mime))
    r = tab.eval(js, await_promise=True)
    if r == "NOED":
        raise RuntimeError("找不到提示词编辑器（.ql-editor）")
    for _ in range(24):
        if _has_preview(tab):
            label = tab.eval("""(()=>{const e=[...document.querySelectorAll('[aria-label]')]
                .find(x=>(x.getAttribute('aria-label')||'').startsWith('预览图片'));
                return e?e.getAttribute('aria-label'):'';})()""")
            log("  元宝视频：图片已挂载 [%s]" % label)
            return
        time.sleep(0.5)
    raise RuntimeError("paste 已派发但参考图没出现（页面没接收粘贴的图片）")


def _generate_video_legacy(image_path, prompt, timeout=600, log=print,
                           ratio="9:16", duration_value=4):
    """图生视频，返回视频 bytes。duration_value: 0=4s ... 11=15s。"""
    tab = _yuanbao_tab()
    _setup(tab, ratio=ratio, duration_value=duration_value, log=log)
    _upload(tab, image_path, log=log)

    tab.eval("(()=>{const e=document.querySelector('.ql-editor');e.focus();return 1})()")
    time.sleep(0.3)
    tab.send("Input.insertText", text=prompt)
    time.sleep(0.6)
    r = tab.eval("(()=>{const b=document.querySelector('[class*=SendButton_sendButton]');"
                 "if(!b)return 'NONE';if(b.disabled||b.getAttribute('aria-disabled')==='true')"
                 "return 'DISABLED';const rc=b.getBoundingClientRect();"
                 "return JSON.stringify({x:rc.x+rc.width/2,y:rc.y+rc.height/2})})()")
    if r in ("NONE", "DISABLED"):
        raise RuntimeError("发送按钮不可用: %s" % r)
    pos = json.loads(r)
    _click(tab, pos["x"], pos["y"])      # 必须带 buttons，否则发送键不响应
    log("  元宝视频：已发送")
    time.sleep(5)

    # 等生成完成：<video> 挂载即完成（无需点卡片）
    t0 = time.time()
    err_hit = ""
    while time.time() - t0 < timeout:
        time.sleep(8)
        st = tab.eval("JSON.stringify({v:document.querySelectorAll('video').length,"
                      "txt:(document.body.innerText.match(/视频已生成[^\\n]*/)||[''])[0],"
                      "err:/(额度不足|开通订阅|今日额度|已达上限|今日视频|生成失败|操作过于频繁|系统繁忙)/.test(document.body.innerText)})")
        d = json.loads(st)
        if d["v"]:
            log("  元宝视频：完成 %s（%.0fs）" % (d["txt"], time.time() - t0))
            src = tab.eval("(()=>{const v=[...document.querySelectorAll('video')].pop();"
                           "return v?(v.currentSrc||v.src||''):''})()")
            if not src:
                time.sleep(3)
                src = tab.eval("(()=>{const v=[...document.querySelectorAll('video')].pop();"
                               "return v?(v.currentSrc||v.src||''):''})()")
            if not src:
                raise RuntimeError("video 挂载但拿不到 src")
            req = urllib.request.Request(src, headers={
                "User-Agent": "Mozilla/5.0", "Referer": "https://yuanbao.tencent.com/"})
            return urllib.request.urlopen(req, timeout=180).read()
        if d["err"]:
            err_hit = d.get("txt") or "额度/风控错误"
            break
    raise RuntimeError("元宝视频生成超时/失败%s" % (("（%s）" % err_hit) if err_hit else ""))


# ---------------------------------------------------------------- 统一接口
def generate_video(prompt, refs=None, duration=5, ratio="9:16", resolution="720P",
                   timeout=900, log=print):
    """桥接统一接口，返回 [(bytes, "mp4")]。

    refs：本地参考图路径（元宝只能 1 张）。没有参考图时元宝仍走「图生视频」，
    但缺首帧会被页面拒绝，所以这里直接报错而不是静默降级成文生视频。
    """
    refs = [str(p) for p in (refs or []) if p]
    if not refs:
        raise RuntimeError("元宝视频需要 1 张参考图（首帧），请先在节点上挂参考图")
    sec = max(4, min(int(duration or 5), 15))
    data = _generate_video_legacy(refs[0], prompt, timeout=timeout, log=log,
                                  ratio=ratio, duration_value=sec - 4)
    return [(data, "mp4")]


def ready():
    try:
        tab = _yuanbao_tab()
        txt = tab.eval("(()=>document.body.innerText.slice(0,600))()")
        return {"cdp": True, "tab": True,
                "logged_in": not ("登录" in (txt or "")[:200] and "注册" in (txt or "")[:400])}
    except Exception as e:  # noqa: BLE001
        return {"cdp": False, "tab": False, "logged_in": False, "error": str(e)}
