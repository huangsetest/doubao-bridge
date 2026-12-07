# -*- coding: utf-8 -*-
"""小云雀（xiaoyunque.com）视频生成驱动。

流程（2026-12-07 实测定版）：
  home 页输入卡片 → 挂图（input[type=file]，accept 含 .png）→ paste 提示词
  → 参数行「SD 2.5 比例 · 10秒 · 720P」按需改时长/比例 → 发送 → 等新 <video>。

实测要点：
- 编辑器是 tiptap（div.tiptap.ProseMirror[contenteditable=true]），和豆包同款，
  必须 DataTransfer paste 事件填词，insertText/execCommand 无效。
- 上传入口是页面级 file input（hiddenInput-kteC8D 等），
  CDP DOM.setFileInputFiles 直接塞文件即可，不需要先点「+」。
- 发送按钮在参数行最右端（svg 图标 button），拿不到就退化成 Enter 键。
- 结果直接在对话流里出现新的 <video>（source 子元素或 src 属性）。
- 积分：homeSubmitCredits 显示本次费用；pointsBadgeValue 是余额，
  余额不足时页面弹「积分不足」toast，驱动会把它抛成错误。
"""
import base64
import json
import time
import urllib.request

import quark_cdp as cdp

XIAOYUNQUE_URL = "https://www.xiaoyunque.com/home?tab_name=home"
GEN_TIMEOUT = 900

EDITOR_SEL = ".tiptap.ProseMirror[contenteditable=true]"


def _tab(log):
    """复用已打开的小云雀标签页；没有就新开一个。"""
    tabs = [t for t in cdp.targets() if t.get("type") == "page"
            and "xiaoyunque.com" in (t.get("url") or "")]
    if tabs:
        t = tabs[0]
    else:
        t = cdp.new_tab(XIAOYUNQUE_URL)
        log("  小云雀：新建标签页 %s" % t["id"][:8])
        time.sleep(6)
    tab = cdp.Tab(t["webSocketDebuggerUrl"], timeout=25)
    url = tab.eval("location.href") or ""
    if "/home" not in url:
        tab.goto(XIAOYUNQUE_URL)
        time.sleep(6)
    tab.send("Page.bringToFront")
    return tab


def _wait_editor(tab, log, tries=20):
    for i in range(tries):
        time.sleep(1)
        if tab.eval("(()=>!!document.querySelector(%s))()" % json.dumps(EDITOR_SEL)):
            log("  小云雀：编辑器就绪（%ds）" % i)
            return
    raise RuntimeError("小云雀编辑器未出现（页面未加载或需重新登录）")


def _login_state(tab):
    txt = tab.eval("(()=>document.body.innerText.slice(0,3000))()") or ""
    return txt


def ready():
    try:
        tab = _tab(log=lambda *a: None)
        txt = _login_state(tab)
        # 任务线程页布局没有积分 badge，只看「登录」按钮是否存在
        logged = "登录" not in txt[:400]
        return {"cdp": True, "tab": True, "logged_in": logged}
    except Exception as e:  # noqa: BLE001
        return {"cdp": False, "tab": False, "logged_in": False, "error": str(e)}


def _upload(tab, image_paths, log):
    """把参考图通过 tiptap paste 事件挂载（支持多张）。

    ⚠️ 2026-12-07 实测：CDP DOM.setFileInputFiles 对页面上全部 6 个
    file input 都无效（React 立即清空 files.length=0）。唯一通道是
    ClipboardEvent('paste') 携带 File 对象，tiptap 自己处理上传。
    同名/同内容重复素材会被页面过滤（toast「已过滤 N 个重复素材」）。
    """
    base = _thumb_count(tab)
    for i, path in enumerate(image_paths):
        b64 = base64.b64encode(open(path, "rb").read()).decode()
        js = (r"(()=>{const b64=%s;const name=%s;"
              "const bin=atob(b64);const arr=new Uint8Array(bin.length);"
              "for(let i=0;i<bin.length;i++) arr[i]=bin.charCodeAt(i);"
              "const file=new File([arr],name,{type:'image/png'});"
              "const ed=document.querySelector(%s);"
              "if(!ed) return 'NO_EDITOR';ed.focus();"
              "const dt=new DataTransfer();dt.items.add(file);dt.setData('text/plain','');"
              "ed.dispatchEvent(new ClipboardEvent('paste',{clipboardData:dt,bubbles:true,cancelable:true}));"
              "return 'PASTED'})()")
        js = js % (json.dumps(b64), json.dumps("ref%d.png" % (i + 1)),
                   json.dumps(EDITOR_SEL))
        r = tab.eval(js)
        if r != "PASTED":
            raise RuntimeError("小云雀：图片粘贴失败（%s）" % r)
        time.sleep(2.5)
        log("  小云雀：第 %d/%d 张图已粘贴" % (i + 1, len(image_paths)))
    # 等缩略图出现（上传完成表现为 img 数增长且进度消失）
    for _ in range(25):
        time.sleep(2)
        n = _thumb_count(tab)
        busy = tab.eval(
            "(()=>{const b=document.body.innerText;"
            "return /上传中|uploading|[0-9]{1,2}%/.test(b)?1:0})()")
        if n > base and not busy:
            log("  小云雀：上传完成（缩略图 %d→%d）" % (base, n))
            return
    raise RuntimeError("小云雀：上传后缩略图未出现")


def _thumb_count(tab):
    """输入卡片里的附件缩略图数（只数小尺寸 img，排除页面图标）。"""
    try:
        return int(tab.eval(
            "(()=>{const e=document.querySelector(%s);"
            "if(!e) return '-1';let z=e;"
            "for(let i=0;i<10&&z;i++){if(/[0-9]+秒.?·.?[0-9]{3}P|4K/.test(z.innerText||''))break;z=z.parentElement;}"
            "if(!z) return '-1';"
            "const imgs=[...z.querySelectorAll('img')].filter(m=>{"
            "const r=m.getBoundingClientRect();return r.width>20&&r.width<=120&&r.height<=120;});"
            "return String(imgs.length)})()"
            % json.dumps(EDITOR_SEL)) or -1)
    except Exception:  # noqa: BLE001
        return -1


def _paste(tab, text):
    r = tab.eval(
        "(()=>{const e=document.querySelector(%s);"
        "if(!e) return 'NO_EDITOR';e.focus();"
        "const dt=new DataTransfer();dt.setData('text/plain',"
        % json.dumps(EDITOR_SEL) +
        json.dumps(text, ensure_ascii=False) + ");"
        "e.dispatchEvent(new ClipboardEvent('paste',{clipboardData:dt,bubbles:true,cancelable:true}));"
        "return 'PASTED'})()")
    time.sleep(0.8)
    return r == "PASTED"


def _set_param(tab, name, want, log):
    """参数行 popover 里点选（name: 时长/比例；want: 如 '5秒' '16:9'）。失败仅告警。"""
    # 打开参数行
    opened = tab.eval(
        "(()=>{const b=[...document.querySelectorAll('button')].find(x=>{"
        "const t=(x.innerText||'').replace(/\\s+/g,' ');"
        "return /[0-9]+秒.?·.?[0-9]{3}P|4K/.test(t)&&t.length<80&&x.offsetParent;});"
        "if(!b) return 'NO_BAR';b.click();return 'OK'})()")
    if opened != "OK":
        log("  小云雀：参数行未找到，%s 保持默认" % name)
        return False
    time.sleep(1.2)
    # 在 popover 里点目标项
    r = tab.eval(
        "(()=>{const want=%s;"
        "const els=[...document.querySelectorAll('[role=menu],[role=listbox],[class*=popover],[class*=Pop],[class*=dropdown],div,span,button')]"
        ".filter(e=>e.offsetParent&&(e.innerText||'').replace(/\\s+/g,' ').trim()===want);"
        "els.sort((a,b)=>a.children.length-b.children.length);"
        "if(!els.length) return 'NO_OPT';"
        "els[0].click();return 'OK'})()" % json.dumps(want, ensure_ascii=False))
    time.sleep(1)
    # 再开一次确认（有些选项在二级面板）
    cur = tab.eval(
        "(()=>{const b=[...document.querySelectorAll('button')].find(x=>{"
        "const t=(x.innerText||'').replace(/\\s+/g,' ');"
        "return /[0-9]+秒.?·.?[0-9]{3}P|4K/.test(t)&&x.offsetParent;});"
        "return b?(b.innerText||'').replace(/\\s+/g,' '):''})()")
    ok = str(want) in (cur or "")
    log("  小云雀：%s -> %s（%s）" % (name, want, "OK" if ok else "未生效，保持页面默认"))
    # 关闭 popover
    tab.eval("document.body.click()")
    time.sleep(0.5)
    return ok



# ---------------------------------------------------------------- 型号 / 模式
# Toonflow model id -> 页面上型号行的文字 token 序列（2026-12-07 从弹层抓取）
XYQ_MODELS = {
    "xyq-seedance-2-5-flash": ["Seedance", "2.5", "Flash"],
    "xyq-seedance-2-5": ["Seedance", "2.5"],
    "xyq-seedance-2-5-draft": ["Seedance", "2.5", "Draft"],
    "xyq-seedance-2-0-mini": ["Seedance", "2.0", "Mini", "体验版"],
    "xyq-seedance-2-0-mini-lite": ["Seedance", "2.0", "Mini", "可用1次"],
    "xyq-seedance-1-0-fast": ["Seedance", "1.0", "Fast"],
    "xyq-wan-3-0": ["Wan", "3.0"],
    "xyq-happyhorse-1-1": ["HappyHorse", "1.1"],
}

# 判断「型号名是否还有更细的变体」——用于避免 Seedance 2.5 误命中 2.5 Flash
_VARIANT_TOKENS = {"Flash", "Draft", "Fast", "Mini", "VIP", "Pro", "Turbo",
                   "体验版", "可用1次", "Preview"}

XYQ_MODES = {"reference": "参考生成", "startEnd": "首尾帧",
             "edit": "视频编辑", "extend": "视频延长"}


# 参数条文字形如「SD 2.5 比例 · 10秒 · 720P」或「影灵4.0 16:9 · 10秒 · 720P」
BAR_JS = ("(()=>{const bs=[...document.querySelectorAll('button')].filter(x=>{"
          "const t=(x.innerText||'').replace(/\\s+/g,' ');"
          "return /[0-9]+秒.?·.?[0-9]{3}P|4K/.test(t)&&t.length<80&&x.offsetParent;});"
          "return bs.length?bs[bs.length-1]:null})()")


def _bar_text(tab):
    return tab.eval(
        "(()=>{const bs=[...document.querySelectorAll('button')].filter(x=>{"
        "const t=(x.innerText||'').replace(/\\s+/g,' ');"
        "return /[0-9]+秒.?·.?[0-9]{3}P|4K/.test(t)&&x.offsetParent;});"
        "return bs.length?bs[bs.length-1].innerText.replace(/\\s+/g,' '):''})()") or ""


def _params_open(tab):
    return tab.eval(
        "(()=>{const bs=[...document.querySelectorAll('button')].filter(x=>{"
        "const t=(x.innerText||'').replace(/\\s+/g,' ');"
        "return /[0-9]+秒.?·.?[0-9]{3}P|4K/.test(t)&&t.length<80&&x.offsetParent;});"
        "if(!bs.length) return 'NO_BAR';"
        "const b=bs[bs.length-1];"
        "return b.getAttribute('aria-expanded')==='true'?'1':'0'})()")


def _open_params(tab, tries=25):
    """保证参数弹层处于展开态（用 aria-expanded 判断，避免点两次又关掉）。"""
    for _ in range(tries):
        st = _params_open(tab)
        if st == "1":
            time.sleep(0.8)
            return True
        if st == "0":
            tab.eval(
                "(()=>{const bs=[...document.querySelectorAll('button')].filter(x=>{"
                "const t=(x.innerText||'').replace(/\\s+/g,' ');"
                "return /[0-9]+秒.?·.?[0-9]{3}P|4K/.test(t)&&t.length<80&&x.offsetParent;});"
                "bs[bs.length-1].click();return 1})()")
            time.sleep(1.5)
            if _params_open(tab) == "1":
                return True
        time.sleep(1.5)
    return False


def _close_params(tab):
    for _ in range(3):
        if _params_open(tab) != "1":
            break
        tab.eval(
            "(()=>{const bs=[...document.querySelectorAll('button')].filter(x=>{"
            "const t=(x.innerText||'').replace(/\\s+/g,' ');"
            "return /[0-9]+秒.?·.?[0-9]{3}P|4K/.test(t)&&t.length<80&&x.offsetParent;});"
            "bs[bs.length-1].click();return 1})()")
        time.sleep(1.2)


def _mouse_click(tab, x, y):
    tab.send("Input.dispatchMouseEvent", type="mouseMoved", x=int(x), y=int(y), buttons=0)
    time.sleep(0.2)
    tab.send("Input.dispatchMouseEvent", type="mousePressed", x=int(x), y=int(y),
             button="left", buttons=1, clickCount=1)
    time.sleep(0.1)
    tab.send("Input.dispatchMouseEvent", type="mouseReleased", x=int(x), y=int(y),
             button="left", buttons=0, clickCount=1)
    time.sleep(0.6)


def _rect_of(tab, js):
    r = tab.eval(js)
    if not r or r == "null":
        return None
    try:
        d = json.loads(r)
    except Exception:  # noqa: BLE001
        return None
    if not d.get("w") or d["w"] < 2:
        return None
    return d


def _click_by_js(tab, js, log=None):
    d = _rect_of(tab, js)
    if not d:
        return False
    _mouse_click(tab, d["x"], d["y"])
    return True


# ---------------------------------------------------------------- 各项选择
def _pick_model(tab, model_id, log):
    """型号列表是可滚动 button 列表（aria-pressed 标记选中）。

    ⚠️ 实测：列表只渲染视口内的行，影灵4.0/Wan/HappyHorse 在下方要靠滚动；
    直接按 DOM 坐标点会点空。必须先 scrollIntoView 再取 rect。
    """
    sig = XYQ_MODELS.get((model_id or "").strip().lower())
    if not sig:
        log("  小云雀：未知型号 %s，保持默认" % model_id)
        return False
    if not _open_params(tab):
        log("  小云雀：参数弹层打不开，型号保持默认")
        return False
    js = r"""(()=>{
      const sig=%s, variants=%s;
      const norm=(s)=>String(s||'').replace(/\s+/g,' ').trim();
      const all=[...document.querySelectorAll('button')].filter(b=>{
        const raw=norm(b.innerText||'');
        if(!b.offsetParent||!raw||raw.length>160) return false;
        const toks=raw.split(' ').filter(Boolean);
        for(let i=0;i<sig.length;i++){ if(toks[i]!==sig[i]) return false; }
        const nxt=toks[sig.length];
        if(nxt&&variants.indexOf(nxt)>=0) return false;
        return true;});
      if(!all.length) return 'null';
      all.sort((a,b)=>norm(a.innerText).length-norm(b.innerText).length);
      const row=all[0];
      row.scrollIntoView({block:'center'});
      return 'SCROLLED '+norm(row.innerText).slice(0,32);
    })()""" % (json.dumps(sig, ensure_ascii=False),
               json.dumps(sorted(_VARIANT_TOKENS), ensure_ascii=False))
    r = tab.eval(js)
    if r == "null":
        log("  小云雀：型号列表里没找到 %s" % model_id)
        return False
    time.sleep(1)
    # 重新取滚动后的坐标并点行中心
    d = _rect_of(tab, r"""(()=>{
      const sig=%s, variants=%s;
      const norm=(s)=>String(s||'').replace(/\s+/g,' ').trim();
      const all=[...document.querySelectorAll('button')].filter(b=>{
        const raw=norm(b.innerText||'');
        if(!b.offsetParent||!raw||raw.length>160) return false;
        const toks=raw.split(' ').filter(Boolean);
        for(let i=0;i<sig.length;i++){ if(toks[i]!==sig[i]) return false; }
        const nxt=toks[sig.length];
        if(nxt&&variants.indexOf(nxt)>=0) return false;
        return true;});
      if(!all.length) return 'null';
      all.sort((a,b)=>norm(a.innerText).length-norm(b.innerText).length);
      const r=all[0].getBoundingClientRect();
      if(r.top<45||r.bottom>600) return 'null';
      return JSON.stringify({x:r.left+r.width/2, y:r.top+r.height/2, w:Math.round(r.width)});
    })()""" % (json.dumps(sig, ensure_ascii=False),
               json.dumps(sorted(_VARIANT_TOKENS), ensure_ascii=False)))
    if not d:
        log("  小云雀：型号行滚动后仍不可点（%s）" % model_id)
        return False
    _mouse_click(tab, d["x"], d["y"])
    time.sleep(1.5)
    pressed = tab.eval(r"""(()=>{
      const sig=%s, variants=%s;
      const norm=(s)=>String(s||'').replace(/\s+/g,' ').trim();
      const all=[...document.querySelectorAll('button')].filter(b=>{
        const raw=norm(b.innerText||'');
        if(!b.offsetParent||!raw||raw.length>160) return false;
        const toks=raw.split(' ').filter(Boolean);
        for(let i=0;i<sig.length;i++){ if(toks[i]!==sig[i]) return false; }
        const nxt=toks[sig.length];
        if(nxt&&variants.indexOf(nxt)>=0) return false;
        return true;});
      if(!all.length) return 'NO_ROW';
      all.sort((a,b)=>norm(a.innerText).length-norm(b.innerText).length);
      return all[0].getAttribute('aria-pressed')||'none';
    })()""" % (json.dumps(sig, ensure_ascii=False),
               json.dumps(sorted(_VARIANT_TOKENS), ensure_ascii=False)))
    ok = str(pressed) == "true"
    log("  小云雀：型号 -> %s（%s）" % (model_id, "已选中" if ok else "未选中"))
    return ok


def _pick_simple(tab, want, log, label, scope_kw=None):
    """在弹层里按文字精确点（模式/比例/分辨率都是 role=radio 的按钮）。"""
    if not _open_params(tab):
        log("  小云雀：参数弹层打不开（%s）" % label)
        return False
    js = r"""(()=>{
      const want=%s, scope=%s;
      const cands=[];
      for(const b of document.querySelectorAll('button,[role=radio],[role=option]')){
        if(!b.offsetParent) continue;
        const raw=(b.innerText||'').replace(/\s+/g,' ').trim();
        if(raw!==want) continue;
        const r=b.getBoundingClientRect();
        if(r.width<20||r.top<40) continue;
        if(scope && r.left < 700) continue;
        cands.push({x:r.left+r.width/2, y:r.top+r.height/2, w:Math.round(r.width)});
      }
      if(!cands.length) return 'null';
      cands.sort((a,b)=>a.w-b.w);
      return JSON.stringify(cands[0]);
    })()""" % (json.dumps(want, ensure_ascii=False),
               "true" if scope_kw else "false")
    d = _rect_of(tab, js)
    if not d:
        log("  小云雀：%s 选项 %s 没找到" % (label, want))
        return False
    _mouse_click(tab, d["x"], d["y"])
    time.sleep(0.8)
    log("  小云雀：%s -> %s" % (label, want))
    return True


def _pick_mode(tab, mode, log):
    want = XYQ_MODES.get(mode or "reference", "参考生成")
    return _pick_simple(tab, want, log, "模式")


def _pick_ratio(tab, ratio, log):
    return _pick_simple(tab, ratio, log, "比例")


def _pick_resolution(tab, res, log):
    return _pick_simple(tab, res, log, "分辨率")


def _pick_duration(tab, seconds, log):
    """时长：滑杆 + 数字输入框（INPUT 在 label[class*=DurationStandaloneInput]）。"""
    if not _open_params(tab):
        log("  小云雀：参数弹层打不开（时长）")
        return False
    r = tab.eval(
        "(()=>{const lab=document.querySelector('[class*=DurationStandaloneInput]');"
        "if(!lab) return 'NO_INPUT';const i=lab.querySelector('input');if(!i) return 'NO_INPUT';"
        "const set=Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype,'value').set;"
        "i.focus();set.call(i,%s);"
        "i.dispatchEvent(new Event('input',{bubbles:true}));"
        "i.dispatchEvent(new Event('change',{bubbles:true}));"
        "i.blur();return 'SET '+(i.value||'')})()" % json.dumps(str(int(seconds))))
    time.sleep(1)
    log("  小云雀：时长 -> %d秒（%s）" % (int(seconds), r))
    return str(r).startswith("SET")


def _send(tab, log):
    """点发送按钮（参数条同行的最右按钮）；失败退化 Enter。

    ⚠️ 实测坑：编辑器右侧 1590px 处有个「优化提示词」魔法棒按钮，
    按「卡片内最右 svg 按钮」会误点它（toast「提示词已优化」）。
    发送键在参数条（SD…比例）同一行，left≈1580。
    """
    r = tab.eval(
        "(()=>{"
        "const bar=[...document.querySelectorAll('button')].find(x=>{"
        "const t=(x.innerText||'').replace(/\\s+/g,' ');"
        "return /[0-9]+秒.?·.?[0-9]{3}P|4K/.test(t)&&t.length<80&&x.offsetParent;});"
        "if(!bar) return 'NO_BAR';"
        "const bt=Math.round(bar.getBoundingClientRect().top);"
        "const bs=[...document.querySelectorAll('button')].filter(b=>{"
        "if(!b.offsetParent) return false;"
        "const r=b.getBoundingClientRect();"
        "return Math.abs(r.top-bt)<12 && r.left>1300 && b.querySelector('svg');});"
        "bs.sort((a,b)=>b.getBoundingClientRect().left-a.getBoundingClientRect().left);"
        "if(!bs.length) return 'NO_BTN';"
        "bs[0].click();return 'CLICKED '+Math.round(bs[0].getBoundingClientRect().left)})()")
    if r and r.startswith("CLICKED"):
        log("  小云雀：已点发送（%s）" % r)
        return
    # Enter 兜底
    tab.eval("(()=>{const e=document.querySelector(%s);e&&e.focus();return 1})()"
             % json.dumps(EDITOR_SEL))
    for etype in ("keyDown", "keyUp"):
        tab.send("Input.dispatchKeyEvent", type=etype, key="Enter", code="Enter",
                 windowsVirtualKeyCode=13, nativeVirtualKeyCode=13,
                 text="\r" if etype == "keyDown" else "")
    log("  小云雀：Enter 发送（%s）" % r)


def _accept_consent(tab, log, tries=6):
    """首次发送会弹「安全确认」对话框，自动点「同意并继续」。

    2026-12-07 实测：挂图后发视频必弹此框（合规授权声明），
    不点就一直卡着。点一次后该账号后续不再弹。
    """
    for i in range(tries):
        time.sleep(2)
        r = tab.eval(
            "(()=>{const b=[...document.querySelectorAll('button')]"
            ".find(x=>(x.innerText||'').includes('同意并继续')&&x.offsetParent);"
            "if(!b) return 'NONE';b.click();return 'CLICKED'})()")
        if r == "CLICKED":
            log("  小云雀：已点「同意并继续」（安全确认）")
            return True
    return False


def _all_video_srcs(tab):
    """页面上全部 video 的地址（src/currentSrc/source 子元素都收）。"""
    try:
        r = tab.eval(
            "(()=>{const out=[];"
            "for(const v of document.querySelectorAll('video')){"
            "const s=v.querySelector('source');"
            "const u=(s&&s.src)||v.currentSrc||v.src||'';"
            "if(u) out.push(u);}"
            "return JSON.stringify(out)})()")
        return json.loads(r or "[]")
    except Exception:  # noqa: BLE001
        return []


def _check_error(tab):
    txt = tab.eval("(()=>document.body.innerText.slice(-600))()") or ""
    for bad in ("积分不足", "余额不足", "生成失败", "内容违规", "审核未通过"):
        if bad in txt:
            return bad
    return ""


def generate_video(prompt, refs=None, duration=10, ratio="16:9", resolution="720P",
                   timeout=GEN_TIMEOUT, log=print, model="", mode="reference"):
    """桥接统一接口，返回 [(bytes, "mp4")]。

    model: xyq-* 型号 id（见 XYQ_MODELS），空则用页面默认；
    mode : reference(参考生成) / startEnd(首尾帧) / edit / extend。
    """
    tab = _tab(log)
    # 刷新到 home，保证输入卡片是干净的（上一轮可能残留附件/文字）
    tab.goto(XIAOYUNQUE_URL)
    time.sleep(5)
    _wait_editor(tab, log)
    base_srcs = set(_all_video_srcs(tab))

    # 先定型号 / 模式（弹层里点选），再挂图，最后定比例/分辨率/时长
    if model:
        _pick_model(tab, model, log)
    if mode:
        _pick_mode(tab, mode, log)

    if refs:
        _upload(tab, refs, log)

    if ratio:
        _pick_ratio(tab, ratio, log)
    if resolution:
        _pick_resolution(tab, resolution, log)
    if duration:
        _pick_duration(tab, duration, log)
    _close_params(tab)

    if not _paste(tab, prompt):
        raise RuntimeError("小云雀：编辑器粘贴失败")

    _send(tab, log)
    _accept_consent(tab, log)
    log("  小云雀：等待生成（基线 src=%d）…" % len(base_srcs))

    src = ""
    t0 = time.time()
    while time.time() - t0 < timeout:
        time.sleep(8)
        bad = _check_error(tab)
        if bad:
            raise RuntimeError("小云雀：%s" % bad)
        new = [s for s in _all_video_srcs(tab) if s not in base_srcs]
        if new:
            src = new[-1]
            log("  小云雀：检测到新视频（%.0fs）" % (time.time() - t0))
            break
    else:
        raise RuntimeError("小云雀：视频生成超时 %ds" % timeout)
    if not src:
        raise RuntimeError("小云雀：video 标签未加载，拿不到地址")
    log("  小云雀：视频地址已取得（%d chars）" % len(src))

    if src.startswith("data:"):
        data = base64.b64decode(src.split(",", 1)[1])
    else:
        req = urllib.request.Request(src, headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
            "Referer": "https://www.xiaoyunque.com/"})
        data = urllib.request.urlopen(req, timeout=180).read()
    log("  小云雀：下载 %.2f MB" % (len(data) / 1048576.0))
    return [(data, "mp4")]
