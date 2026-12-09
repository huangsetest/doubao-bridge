# -*- coding: utf-8 -*-
"""即梦 AI 网页版生图驱动 —— 裸 CDP 版。

页面：https://jimeng.jianying.com/ai-tool/generate/?type=image
与 doubao_cdp_driver / hunyuan_driver 同一模式：直连夸克 --remote-debugging-port。

要点（2026-12-02 实测，见 browser-skill/references/jimeng-automation.md）：
- 提示词框是 tiptap：`div[contenteditable=true].ProseMirror`
  → Input.insertText 不可靠，必须用合成 ClipboardEvent('paste')
- 提交按钮：`button[data-testid="dreamina.generator.submit"]`
- 成图 URL 只认 `aigc_resize_mark`（= 2K 无压缩原图）；
  其它 `~tplv-...resize:` 是缩略模板，且 tplv 参与签名，改参数会 403
- 积分耗尽时点提交会弹 `CommerceMiniSubscribeModal`（开会员推销窗），任务不创建
"""
import base64
import json
import re
import time

import quark_cdp as cdp

JIMENG_URL = "https://jimeng.jianying.com/ai-tool/generate/?type=image"
LOAD_TIMEOUT = 45
POLL_TIMEOUT = 420
_QUOTA_HINTS = ("开通会员", "积分不足", "余额不足", "购买", "升级会员", "次数已用完")
_FAIL_HINTS = ("生成失败", "违规", "内容不合规", "审核未通过")


def _is_jimeng(t):
    u = t.get("url") or ""
    return t.get("type") == "page" and "jimeng.jianying.com" in u


def _wait_ready(tab, timeout=LOAD_TIMEOUT):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            d = json.loads(tab.eval(
                "JSON.stringify({e:!!document.querySelector('div[contenteditable=true]'),"
                "b:(document.body?document.body.innerText.slice(0,300):'')})"))
            if d.get("e"):
                return d
        except Exception:  # noqa: BLE001
            pass
        time.sleep(1.2)
    return {}


def _tab(log):
    """复用已登录即梦标签；没有就新建。"""
    for t in cdp.targets():
        if _is_jimeng(t):
            try:
                tab = cdp.Tab(t["webSocketDebuggerUrl"], timeout=15)
                if _wait_ready(tab, timeout=10).get("e"):
                    return tab, t["id"]
                tab.close()
            except Exception:  # noqa: BLE001
                continue
    t = cdp.new_tab(JIMENG_URL)
    log("  即梦：新建标签页 %s" % t["id"][:8])
    tab = cdp.Tab(t["webSocketDebuggerUrl"], timeout=25)
    if not _wait_ready(tab).get("e"):
        raise RuntimeError("即梦提示词框未出现（页面加载失败/未登录）")
    time.sleep(2)
    return tab, t["id"]


def _ensure_image_mode(tab):
    """确保处于「图片生成」模式（页面刷新会掉回视频模式，那样会撞会员墙）。"""
    ok = tab.eval(
        "(()=>{const b=document.body.innerText;"
        "if(/图片生成/.test(b)&&!/(Seedance|视频生成)/.test(b.slice(-400)))return 'ON';"
        "const chip=[...document.querySelectorAll('div,span,button')]"
        ".find(e=>/^图片生成$/.test((e.innerText||'').trim())&&e.offsetParent!==null);"
        "if(chip)return 'CHIP';return 'OFF'})()")
    if ok in ("ON", "CHIP"):
        return ok
    tab.send("Page.navigate", url=JIMENG_URL)
    time.sleep(8)
    return "NAV"


def _set_count(tab, n=1):
    """把「生成数量」设成 n（默认 1，否则一次 4 张很烧积分）。"""
    cur = tab.eval(
        "(()=>{const e=[...document.querySelectorAll('div,span')]"
        ".find(x=>/^\\d+张$/.test((x.innerText||'').trim())&&x.offsetParent!==null);"
        "return e?e.innerText.trim():'NA'})()")
    want = "%d张" % n
    if cur == want:
        return want
    if cur == "NA":
        return "NO_CHIP"
    tab.eval(
        "(()=>{const e=[...document.querySelectorAll('div,span')]"
        ".find(x=>/^\\d+张$/.test((x.innerText||'').trim())&&x.offsetParent!==null);"
        "if(e)e.click();return 'OPEN'})()")
    time.sleep(1.5)
    tab.eval(
        "(()=>{const it=[...document.querySelectorAll('div,span,li,button')]"
        ".filter(e=>e.children.length===0&&(e.innerText||'').trim()==='%d'&&e.offsetParent!==null);"
        "if(it.length)it[it.length-1].click();return 'PICK'})()" % n)
    time.sleep(1.2)
    now = tab.eval(
        "(()=>{const e=[...document.querySelectorAll('div,span')]"
        ".find(x=>/^\\d+张$/.test((x.innerText||'').trim())&&x.offsetParent!==null);"
        "return e?e.innerText.trim():'NA'})()")
    return now


# 参数条按钮：文本形如「16:9 2K」「9:16 2K」「1:1 2K」（中间是换行，归一成空格）
_BAR_SEL = ("[...document.querySelectorAll('button')].find(e=>"
            "e.offsetParent!==null&&/^\\d+:\\d+\\s+\\d?K$/.test("
            "(e.innerText||'').replace(/\\s+/g,' ').trim()))")


def _click(tab, x, y, pause=0.12):
    """CDP 坐标点击，必须带 buttons —— 不带的话 React 组件完全不响应。"""
    tab.send("Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y, buttons=0)
    time.sleep(pause)
    tab.send("Input.dispatchMouseEvent", type="mousePressed", x=x, y=y,
             button="left", buttons=1, clickCount=1)
    time.sleep(pause)
    tab.send("Input.dispatchMouseEvent", type="mouseReleased", x=x, y=y,
             button="left", buttons=0, clickCount=1)


def _reveal(tab, expr):
    """把元素滚到视口中间，返回是否找到。"""
    return tab.eval("(()=>{const e=%s;if(!e)return 'NONE';"
                    "e.scrollIntoView({block:'center'});return 'OK';})()" % expr) == "OK"


def _center(tab, expr):
    """取元素中心坐标；取不到返回 None。"""
    r = tab.eval("(()=>{const e=%s;if(!e)return 'NONE';"
                 "const rc=e.getBoundingClientRect();"
                 "if(!rc.width||!rc.height)return 'NONE';"
                 "return JSON.stringify({x:Math.round(rc.x+rc.width/2),"
                 "y:Math.round(rc.y+rc.height/2)});})()" % expr)
    if not r or r == "NONE":
        return None
    d = json.loads(r)
    return d["x"], d["y"]


def _bar_text(tab):
    return (tab.eval("(()=>{const b=%s;"
                     "return b?b.innerText.replace(/\\s+/g,' ').trim():''})()" % _BAR_SEL)
            or "")


def _set_ratio(tab, ratio):
    r"""设画面比例：点参数条 → 面板里点 label.lv-radio → 回读参数条校验。

    ⚠️ 老实现用 /比例|尺寸|画面比/ 找入口按钮 —— 但现在的参数条文本是「16:9 2K」，
       三个词一个都不含，于是面板永远打不开，后面找选项必然 NO_ITEM，
       比例就一直停在默认值（用户看到的就是「9:16 没改」）。
       入口必须按 /\d+:\d+\s+\d?K/ 认。
    ⚠️ 选项是 label.lv-radio，不是 div/li/span，而且要用坐标点击 + 回读校验。
    """
    if not ratio:
        return "SKIP"
    cur = _bar_text(tab)
    if cur.startswith(ratio):
        return "ALREADY:%s" % cur
    if not _reveal(tab, _BAR_SEL):
        return "NO_BAR"
    time.sleep(0.3)
    pos = _center(tab, _BAR_SEL)
    if not pos:
        return "NO_BAR_POS"
    _click(tab, *pos)
    time.sleep(1.5)

    opt = ("[...document.querySelectorAll('label.lv-radio')].find(e=>"
           "(e.innerText||'').trim()==='%s'&&e.offsetParent!==null)" % ratio)
    if not _reveal(tab, opt):
        # 面板可能没开（点偏/动画未完成），再点一次
        _click(tab, *pos)
        time.sleep(1.5)
        if not _reveal(tab, opt):
            return "NO_ITEM(bar=%s)" % _bar_text(tab)
    time.sleep(0.3)
    p2 = _center(tab, opt)
    if p2:
        _click(tab, *p2)
    time.sleep(1.0)
    now = _bar_text(tab)
    if now.startswith(ratio):
        return "PICKED:%s" % now
    # 兜底：JS click（有些版本 lv-radio 直接监听 click）
    tab.eval("(()=>{const e=%s;if(e){e.click();return 1}return 0})()" % opt)
    time.sleep(1.0)
    now = _bar_text(tab)
    return ("PICKED_JS:%s" if now.startswith(ratio) else "FAIL:%s") % now


_PLACEHOLDER_HINT = "描述你想如何调整图片"


def _editor_len(tab):
    """输入框里**真实**的字符数（placeholder 不算）。"""
    v = tab.eval(
        "(()=>{const ed=[...document.querySelectorAll('div[contenteditable=true]')]"
        ".find(e=>(e.className||'').includes('ProseMirror'));"
        "return ed?String((ed.innerText||'').trim().length):'-1'})()")
    try:
        return int(str(v))
    except Exception:  # noqa: BLE001
        return -1


def _clear_input(tab):
    """清空输入框（复用标签页时必须先做）。

    ⚠️ 这是「即梦生图老是卡住」的头号原因：
       不带参考图时驱动会**复用已有标签页**，而输入框里还留着上一轮的提示词。
       _fill 用的是 paste 事件 —— 语义是**插入**，不是替换 → 提示词一路累加，
       实测滚到 1633 字（一条 1300 字的长提示词 + 前几轮的残留）。
       即梦对超长输入是**静默失败**：页面不报错、不生成、也不出红字，
       驱动于是死等 420s 超时，用户看到的就是「卡住」。
    """
    tab.eval(
        "(()=>{const ed=[...document.querySelectorAll('div[contenteditable=true]')]"
        ".find(e=>(e.className||'').includes('ProseMirror'))"
        "||document.querySelector('div[contenteditable=true]');"
        "if(!ed)return 'NOED';ed.focus();"
        "document.execCommand('selectAll');document.execCommand('delete');"
        "return 'CLEARED'})()")
    time.sleep(0.4)
    n = _editor_len(tab)
    # placeholder 也算字符，命中说明其实已经空了
    txt = str(tab.eval(
        "(()=>{const ed=[...document.querySelectorAll('div[contenteditable=true]')]"
        ".find(e=>(e.className||'').includes('ProseMirror'));"
        "return ed?(ed.innerText||'').trim().slice(0,40):''})()") or "")
    if _PLACEHOLDER_HINT in txt:
        return 0
    return n


def _fill(tab, prompt):
    before = _clear_input(tab)
    if before > 0:
        # 清不干净就再试一次（tiptap 偶尔把上一次的选区状态带回来）
        before = _clear_input(tab)
    tab.eval("window.__jm_pt=%s;'SET'" % json.dumps(prompt, ensure_ascii=False))
    r = tab.eval(
        "(()=>{const ed=[...document.querySelectorAll('div[contenteditable=true]')]"
        ".find(e=>(e.className||'').includes('ProseMirror'))||document.querySelector('div[contenteditable=true]');"
        "if(!ed)return 'NO_ED';ed.focus();"
        "const dt=new DataTransfer();dt.setData('text/plain',window.__jm_pt);"
        "ed.dispatchEvent(new ClipboardEvent('paste',{bubbles:true,cancelable:true,clipboardData:dt}));"
        "return 'PASTED:'+((ed.innerText||'').trim().length)})()")
    n = 0
    m = re.search(r"PASTED:(\d+)", str(r))
    if m:
        n = int(m.group(1))
    if n < 4:
        # 兜底：直接 insertText
        tab.send("Input.insertText", text=prompt)
        time.sleep(0.8)
        n = max(0, _editor_len(tab))
    if n < 4:
        raise RuntimeError("即梦提示词填写失败（长度 %d）" % n)
    # 校验没被追加：允许 20% 误差（粘贴可能吃掉换行）
    if n > len(prompt) * 1.2 + 40:
        raise RuntimeError("即梦输入框没清干净（要 %d 字，实际 %d 字），"
                           "拒绝提交以免静默失败" % (len(prompt), n))
    return n


def _submit(tab):
    return tab.eval(
        "(()=>{const b=document.querySelector('button[data-testid=\"dreamina.generator.submit\"]');"
        "if(!b)return 'NO_BTN';"
        "if(b.disabled)return 'DISABLED';"
        "for(const t of ['pointerdown','mousedown','pointerup','mouseup','click'])"
        "{b.dispatchEvent(new MouseEvent(t,{bubbles:true,cancelable:true,view:window}))}"
        "return 'CLICKED'})()")


def _modal(tab):
    """返回弹窗文本（积分不足/会员推销），没有则空串。"""
    try:
        return str(tab.eval(
            "(()=>{const m=document.querySelector('[class*=CommerceMiniSubscribeModal],"
            "[class*=subscribe-modal],[class*=Modal][class*=subscribe]');"
            "return m?(m.innerText||'').slice(0,200):''})()") or "")
    except Exception:  # noqa: BLE001
        return ""


def _results(tab):
    """成图集合：只要真的渲染出大尺寸的 CDN 原图。

    ⚠️ 以前认 aigc_resize_mark —— 那是**低清占位图**：
       - 只有 13KB 左右，download() 的 20000 字节阈值直接判「图片无效」；
       - 生图过程中就挂进 DOM，于是「9 秒就出图」，拿回来的是占位图。
       真正的成图是 https://pXX-dreamina-sign.byteimg.com/tos-cn-i-xxx/HASH~tplv-...
       -resize:1920:1080.image，用 naturalWidth/Height>=512 把缩略图和占位图滤掉。
    """
    try:
        raw = tab.eval(
            "JSON.stringify([...document.querySelectorAll('img')]"
            ".filter(i=>i.naturalWidth>=512&&i.naturalHeight>=512)"
            ".map(i=>i.currentSrc||i.src||'')"
            ".filter(s=>s.indexOf('byteimg.com/tos-cn-i-')>=0"
            "||s.indexOf('aigc_resize_mark')>=0"
            "||s.indexOf('blob:')===0))")
        return set(json.loads(raw or "[]"))
    except Exception:  # noqa: BLE001
        return set()


def _results_stable(tab, timeout=24, log=print):
    """等图片集合稳定后再取基线。

    ⚠️ 带参考图会新开标签页，历史图是懒加载的：立刻取基线可能得到 0 张，
       提交后历史图才渲染出来，就被当成「刚生成的新图」（同样表现为「9 秒出图」）。
    """
    last = None
    stable = 0
    t0 = time.time()
    while time.time() - t0 < timeout:
        cur = _results(tab)
        if cur == last:
            stable += 1
            if stable >= 2:
                return cur
        else:
            stable = 0
            last = cur
        time.sleep(2)
    log("  即梦：基线采样超时（%d 张）" % len(last or []))
    return last or set()


def _grab(tab, src, log=print):
    """把成图变成「Python 侧拿得到的东西」。

    ⚠️ 即梦刚生成的图是 **blob:** URL（页面本地渲染），普通 urllib 下不了
    （unknown url type: blob）。以前 _results 直接把它过滤掉，于是图明明已经
    出现在页面上（1600x2848 的 blob），驱动却永远看不到 → 死等 420s 超时，
    用户看到的就是「即梦生图老是卡住」。

    做法：页面内 fetch(blob) → base64 → 分块（1.5MB/块）拉回 Python，
    拼成 data:image/png;base64,... 交给 bridge.download() 落盘。
    拷进 window.__jmCache，多张图重复取时不用重新 fetch。
    """
    if not src.startswith("blob:"):
        return src
    meta = tab.eval(
        "(async()=>{const u=%s;"
        "if(!window.__jmCache||window.__jmCache.u!==u){"
        "const b=await (await fetch(u)).blob();"
        "const buf=new Uint8Array(await b.arrayBuffer());"
        "let s='';const CH=0x8000;"
        "for(let i=0;i<buf.length;i+=CH)s+=String.fromCharCode.apply(null,buf.subarray(i,i+CH));"
        "window.__jmCache={u:u,b64:btoa(s),t:b.type||'image/png'};}"
        "return JSON.stringify({t:window.__jmCache.t,n:window.__jmCache.b64.length});})()"
        % json.dumps(src), await_promise=True)
    d = json.loads(meta or "{}")
    total = int(d.get("n") or 0)
    mime = d.get("t") or "image/png"
    if not total:
        raise RuntimeError("blob 图取回失败（长度 0）")
    parts = []
    step = 1_500_000
    i = 0
    while i < total:
        parts.append(str(tab.eval("window.__jmCache.b64.slice(%d,%d)" % (i, i + step)) or ""))
        i += step
    log("  即梦：blob 图取回 %.1fMB（%s）" % (total * 0.75 / 1048576, mime))
    return "data:%s;base64,%s" % (mime, "".join(parts))


def _body(tab):
    try:
        return str(tab.eval("document.body.innerText.slice(-500)") or "")
    except Exception:  # noqa: BLE001
        return ""


REF_LIMIT = 6   # 页面提示「最多添加 6 个图片」


_REF_ITEMS_JS = r"""
(()=>{
  // ⚠️ 不能全局数 [class*=reference-item-]：素材面板里也有一堆同名条目，
  // 会把面板里展示的图片算进来（实测全局数出 6，实际只有 2 张）。
  // 这里限定「位于视口下方输入区」且自己带 img 的缩略图。
  const items=[...document.querySelectorAll('[class*=reference-item-]')].filter(e=>{
    const b=e.getBoundingClientRect();
    if(b.width<20||b.height<20) return false;
    if(b.top<innerHeight*0.55) return false;
    return !!e.querySelector('img');
  });
  return items.length;
})()
"""


def _ref_items(tab):
    """当前挂在输入框里的参考图张数（素材面板里的不算）。"""
    try:
        return int(tab.eval(_REF_ITEMS_JS))
    except Exception:  # noqa: BLE001
        return 0


def _clear_refs(tab, log=print):
    """把已挂的参考图清掉（新对话从零开始）。返回清掉的数量。"""
    n = _ref_items(tab)
    if not n:
        return 0
    tab.eval(r"""(()=>{
      const items=[...document.querySelectorAll('[class*=reference-item-]')];
      for(const it of items){
        const x=[...it.querySelectorAll('*')].find(e=>{
          const b=e.getBoundingClientRect();
          return b.width>0&&b.width<24&&b.height<24&&/close|delete|remove|del/i
            .test((e.className||'')+(e.getAttribute('aria-label')||''));});
        if(x)x.click();
      }
      return 'DONE';
    })()""")
    time.sleep(1.2)
    left = _ref_items(tab)
    log("  即梦：清空旧参考图 %d 张（剩 %d）" % (n, left))
    return n - left


def _refs_js(paths):
    """构造「把多个本地文件一起拖进输入框」的 JS。

    ⚠️ 即梦上传参考图的**唯一可行路径**是拖拽（2026-12-03 实测）：
    - 点素材区的 `+`（`.material-add-rks_As`）会弹「上传素材」面板，
      但面板里的上传格子点了**不触发** `Page.fileChooserOpened`；
    - 页面常驻的 `input[type=file][accept=""]` 是传文档的，`DOM.setFileInputFiles`
      塞进去 files 立刻归 0（和豆包普通对话页同一个坑）；
    - 对 `textarea` 的上两层容器（`.prompt-editor-container-*`）派发
      dragenter/dragover/drop + DataTransfer 稳定成功。
    ⚠️ **必须一次性把 N 个 File 都塞进同一个 DataTransfer**：逐张派发时
    第 2 张常被组件忽略（实测 1/2），一次拖多张则 2/2 全中。
    """
    payload = []
    for i, p in enumerate(paths):
        ext = "png" if p.lower().endswith(".png") else "jpg"
        payload.append({
            "b64": base64.b64encode(open(p, "rb").read()).decode("ascii"),
            "name": "ref%d.%s" % (i + 1, ext),
            "mime": "image/png" if ext == "png" else "image/jpeg",
        })
    return r"""
    (()=>{
      const files=__FILES__;
      const dt=new DataTransfer();
      for(const f of files){
        const bin=atob(f.b64);
        const arr=new Uint8Array(bin.length);
        for(let i=0;i<bin.length;i++)arr[i]=bin.charCodeAt(i);
        dt.items.add(new File([arr],f.name,{type:f.mime}));
      }
      const ed=document.querySelector('textarea')||document.querySelector('[contenteditable="true"]');
      if(!ed) return 'NO_EDITOR';
      let host=ed;
      for(let i=0;i<2&&host;i++) host=host.parentElement;
      if(!host) return 'NO_HOST';
      for(const type of ['dragenter','dragover','drop'])
        host.dispatchEvent(new DragEvent(type,{bubbles:true,cancelable:true,dataTransfer:dt}));
      return JSON.stringify({items:dt.items.length, host:(host.className||'').toString().slice(0,40)});
    })()
    """.replace("__FILES__", json.dumps(payload))


def _upload_refs(tab, paths, log=print):
    """把本地参考图一次性拖进输入框。返回成功张数。"""
    paths = [str(p) for p in paths if p][:REF_LIMIT]
    if not paths:
        return 0
    before = _ref_items(tab)
    try:
        r = tab.eval(_refs_js(paths))
    except Exception as e:  # noqa: BLE001
        log("  即梦：拖拽异常 %s" % e)
        return 0
    if r in ("NO_EDITOR", "NO_HOST"):
        log("  即梦：拖拽失败 %s" % r)
        return 0
    want = min(len(paths), REF_LIMIT)
    got = before
    # 大图要传几秒，最多等 ~24s
    for _ in range(24):
        time.sleep(1)
        got = _ref_items(tab)
        if got - before >= want:
            break
    ok = got - before
    log("  即梦：参考图挂上 %d/%d 张（当前共 %d）" % (ok, want, got))
    return ok


def generate(prompt, ratio="9:16", timeout=POLL_TIMEOUT, log=print, refs=None):
    """生图，返回原图 URL 列表。

    refs：本地参考图路径列表（≤6）。非空时先拖拽上传再填提示词，
          提示词里用「第N张图」指代（和别的渠道一致，由 bridge.humanize_refs 翻译）。

    ⚠️ **一律新开标签页**（不管有没有参考图）。复用老标签页的代价实测很大：
       - 输入框残留上一轮的提示词 → `_fill` 的 paste 是追加语义 → 滚到 1633 字
         → 即梦静默失败 → 驱动死等 420s（就是「老是卡住」）；
       - 结果区已堆了十几张历史图、页面滚动位置也在中间 → 新图渲染不出来。
       新开页 = 输入框空、滚动在顶、历史干净，实测 39s 出图（复用页要 380s）。
       用完真关掉（`cdp.close_tab`），不会越攒越多。
    """
    own_tab = False
    tid = None
    try:
        t = cdp.new_tab(JIMENG_URL)
        tid = t["id"]
        own_tab = True
        log("  即梦：新开标签页 %s（干净页：输入框空、滚动在顶）" % tid[:8])
        tab = cdp.Tab(t["webSocketDebuggerUrl"], timeout=25)
        for _ in range(40):
            time.sleep(1.5)
            ok = tab.eval(
                "(()=>{const ed=[...document.querySelectorAll('div[contenteditable=true]')]"
                ".find(e=>(e.className||'').includes('ProseMirror'));"
                "return String(!!ed)})()")
            if ok == "true":
                break
        time.sleep(2.0)
    except Exception as e:  # noqa: BLE001
        log("  即梦：新开标签页失败（%s），退回已有标签页" % str(e)[:60])
        tab, _ = _tab(log)
        own_tab = False
    try:
        log("  即梦：图片模式 %s" % _ensure_image_mode(tab))
        log("  即梦：生成数量 -> %s" % _set_count(tab, 1))
        if refs:
            ok = _upload_refs(tab, refs, log)
            if not ok:
                raise RuntimeError("即梦参考图上传全失败（拖拽未生效）")
        log("  即梦：设比例 %s -> %s" % (ratio, _set_ratio(tab, ratio)))
        baseline = _results_stable(tab, log=log)
        log("  即梦：基线图 %d 张" % len(baseline))
        n = _fill(tab, prompt)
        log("  即梦：提示词已填（%d 字）" % n)
        time.sleep(1)
        sent = _submit(tab)
        if sent != "CLICKED":
            raise RuntimeError("即梦提交失败：%s" % sent)
        log("  即梦：已提交")

        t0 = time.time()
        last_beat = t0
        saw_busy = False
        while time.time() - t0 < timeout:
            time.sleep(6)
            modal = _modal(tab)
            if modal and any(k in modal for k in _QUOTA_HINTS):
                raise RuntimeError("即梦额度不足: %s" % modal.replace("\n", "/")[:120])
            body = _body(tab)
            for h in _FAIL_HINTS:
                if h in body:
                    raise RuntimeError("即梦生成失败: %s" % body[-120:].replace("\n", "/"))
            if "生成中" in body:
                saw_busy = True
            new = _results(tab) - baseline
            if new:
                time.sleep(3)
                urls = []
                for src in sorted(_results(tab) - baseline):
                    urls.append(_grab(tab, src, log=log))
                log("  即梦：出图 %d 张（%.0fs）" % (len(urls), time.time() - t0))
                return urls
            # 心跳：以前超时前日志一片空白，看起来就像卡死
            if time.time() - last_beat >= 30:
                last_beat = time.time()
                log("  即梦：仍在生成 %.0fs（页面大图 %d 张）"
                    % (time.time() - t0, len(_results(tab))))
            # 提交没生效就早点报错，别让人干等 420s
            if not saw_busy and time.time() - t0 > 90:
                raise RuntimeError("即梦提交后页面没有进入生成状态（90s 无「生成中」、无新图），"
                                   "可能被风控或静默失败：%s" % body[-120:].replace("\n", "/"))
        raise RuntimeError("即梦生成超时 %ds，页面尾部: %s" % (timeout, _body(tab)[-120:]))
    finally:
        try:
            tab.close()
        except Exception:  # noqa: BLE001
            pass
        if own_tab and tid:
            cdp.close_tab(tid)


def ready():
    out = {"cdp": False, "tab": False, "logged_in": None}
    try:
        out["cdp"] = True
        t = cdp.find(_is_jimeng)
        out["tab"] = bool(t)
        if t:
            tab = cdp.Tab(t["webSocketDebuggerUrl"], timeout=12)
            d = _wait_ready(tab, timeout=8)
            body = d.get("b") or ""
            out["logged_in"] = not re.search(r"扫码登录|登录后|立即登录", body)
            tab.close()
    except Exception as e:  # noqa: BLE001
        out["error"] = str(e)
    return out


if __name__ == "__main__":
    import sys
    print(json.dumps(ready(), ensure_ascii=False))
    if len(sys.argv) > 1:
        print(json.dumps(generate(sys.argv[1]), ensure_ascii=False))
