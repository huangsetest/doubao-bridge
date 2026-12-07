# -*- coding: utf-8 -*-
"""腾讯元宝视频生成驱动（图生视频，裸 CDP 版）。

配方（全部实测踩通）：
1. 入口：左侧「AI 创作」→ 顶部「视频生成」tab → https://yuanbao.tencent.com/chat/ai-creation
2. 参数：button[aria-label="比例"] 打开浮层 → 9:16 文本点击 + 时长是 **range slider**
   （input[aria-label="时长"]，min=0→4s，max=11→15s，value=N → (4+N)s，React 需原生 setter）
3. 传图：trusted click「添加图片」→ 页面出现 input[type=file](accept jpg/png) →
   先 Esc 关掉系统对话框（input 会常驻 DOM）→ DOM.setFileInputFiles 注入。
   ⚠️ DataTransfer 合成 drop 无效；拦截 fileChooser 也抓不到事件；重复注入会挂多张图。
4. 提示词：Quill .ql-editor + Input.insertText；发送按钮 [class*=SendButton_sendButton]。
5. 结果：跳到 /chat/xxx 对话页，完成后 body 出现「视频已生成，今天还能生成N个」，
   <video> 标签自动挂载（无需点击卡片），src 是 hunyuan-prod COS 直链可直接下载。
"""
import json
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


def _setup(tab, ratio="9:16", duration_value=4, log=print):
    """进视频生成 tab，设比例/时长，返回 None。"""
    tab.send("Page.navigate", url=CREATION_URL)
    time.sleep(6)
    tab.eval("(()=>{const els=[...document.querySelectorAll('button,[role=button],[class*=tab]')];"
             "const b=els.find(x=>(x.innerText||'').trim()==='视频生成');if(b)b.click();return 1})()")
    time.sleep(2)
    tab.eval("(()=>{const b=document.querySelector('button[aria-label=\"比例\"]');b.click();return 1})()")
    time.sleep(1.2)
    tab.eval("(()=>{const els=[...document.querySelectorAll('div,span,li')];"
             "const b=els.find(x=>{const t=(x.innerText||'').trim();return t==='%s'&&x.children.length<=1});"
             "if(b)b.click();return 1})()" % ratio)
    time.sleep(0.8)
    tab.eval("(()=>{const inp=document.querySelector('input[aria-label=\"时长\"]');if(!inp)return 0;"
             "const s=Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype,'value').set;"
             "s.call(inp,'%d');inp.dispatchEvent(new Event('input',{bubbles:true}));"
             "inp.dispatchEvent(new Event('change',{bubbles:true}));return 1})()" % duration_value)
    time.sleep(0.5)
    cur = tab.eval("(()=>{const b=document.querySelector('button[aria-label=\"比例\"]');"
                   "return b?b.innerText.replace(/\\n+/g,' '):'NONE'})()")
    log("  元宝视频：参数 %s" % cur)
    tab.send("Input.dispatchMouseEvent", type="mousePressed", x=600, y=300, button="left", clickCount=1)
    tab.send("Input.dispatchMouseEvent", type="mouseReleased", x=600, y=300, button="left", clickCount=1)


def _upload(tab, image_path, log=print):
    r = tab.eval("(()=>{const b=document.querySelector('button[aria-label=\"添加图片\"]');"
                 "if(!b)return 'NOBTN';const rc=b.getBoundingClientRect();"
                 "return JSON.stringify({x:rc.x+rc.width/2,y:rc.y+rc.height/2})})()")
    if r == "NOBTN":
        raise RuntimeError("找不到「添加图片」按钮")
    pos = json.loads(r)
    for typ in ("mouseMoved", "mousePressed", "mouseReleased"):
        tab.send("Input.dispatchMouseEvent", type=typ, x=pos["x"], y=pos["y"],
                 button="left", clickCount=1)
    time.sleep(1.2)
    # Esc 关掉弹出的系统对话框；input[type=file] 会常驻 DOM
    tab.send("Input.dispatchKeyEvent", type="keyDown", key="Escape", code="Escape",
             windowsVirtualKeyCode=27)
    tab.send("Input.dispatchKeyEvent", type="keyUp", key="Escape", code="Escape",
             windowsVirtualKeyCode=27)
    time.sleep(0.8)
    # 页面会同时存在两个 file input：
    #   [0] 全局隐藏的 <input type=file name=file>（空 accept），不是创作区上传框
    #   [1] 点「添加图片」后才出现，accept=".jpg,.png,.jpeg" multiple
    # 必须选后者，否则 setFileInputFiles 看似成功但图片根本没挂上去。
    selector = 'input[type=file][accept*=".png"]'
    n = tab.eval("document.querySelectorAll(%s).length" % json.dumps(selector))
    if not n:
        raise RuntimeError("上传 file input 未出现（已点「添加图片」）")
    doc = tab.send("DOM.getDocument", depth=1)
    node = tab.send("DOM.querySelector", nodeId=doc["root"]["nodeId"],
                    selector=selector)
    if not node.get("nodeId"):
        raise RuntimeError("上传 file input 节点解析失败")
    tab.send("DOM.setFileInputFiles", files=[image_path], nodeId=node["nodeId"])
    # 等 React 把文件挂到创作区，用可访问的 aria-label 校验，别用坐标猜缩略图
    attached = ""
    for _ in range(20):
        state = tab.eval("""(()=>{const els=[...document.querySelectorAll('[aria-label]')];
            const p=els.map(e=>e.getAttribute('aria-label')||'')
                       .find(x=>x.startsWith('预览图片')||x==='删除文件');
            return p||''})()""")
        if state:
            attached = state
            break
        time.sleep(0.5)
    if not attached:
        raise RuntimeError("参考图未挂到创作区（file input 已设置但页面无预览/删除按钮）")
    log("  元宝视频：图片已挂载 [%s]" % attached)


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
    for typ in ("mouseMoved", "mousePressed", "mouseReleased"):
        tab.send("Input.dispatchMouseEvent", type=typ, x=pos["x"], y=pos["y"],
                 button="left", clickCount=1)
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
