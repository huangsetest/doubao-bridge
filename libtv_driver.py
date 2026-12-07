# -*- coding: utf-8 -*-
"""LibTV（www.libtv.com）生图 / 生视频驱动，走 Chrome CDP。

【生视频走「对话创作」(/agent)，不碰画布】——已端到端实测：
1. 打开 https://www.libtv.com/agent 得到干净对话页（默认是 Agent 模式）。
2. 点 button[aria-label="创作模式"] -> 「视频生成」。
3. 点模型 chip 选 H3-Highspeed（35 积分；支持文生 / 首尾帧 / 多模态参考）。
   模型列表要 scrollIntoView，H3-Highspeed 在视口下方，直接点会落空。
4. **必须先上传图片，再切「图生视频」**（顺序反了不生效）：
   - 上传：给 input[type=file]（multiple 且 accept 含 video）打 id，
     直接 DOM.setFileInputFiles，不点任何按钮、不弹系统面板。
   - 切模式：点模式 chip -> 「图生视频」，配置会变成「自适应 · 768P · 5s」。
5. 提示词写进 .ChatRichInput-editor（focus + Input.insertText），
   点 button[data-pc-send="true"] 发送。
6. 结果：对 outerHTML 正则抓 .mp4，去掉 query 就是可下载的 mp4。

【生图仍走画布】关键踩坑（已实测）：
1. 创作入口在首页：button[data-canvas-entry-key="image-generate"]。
2. 新画布可能弹「画布已在别处打开」，先点「在此编辑」并等它重载。
3. 节点要先点建议按钮（图生图）才出现提示词与上传控件。
4. 上传绝不能弹系统文件面板：先把 HTMLInputElement.prototype.click 对 file input
   改成空函数，再点「上传」→「本地上传」，最后 DOM.setFileInputFiles 到
   input[data-canvas-file-input="true"]。只 patch 当前 input 不够，React 会重建。
5. 提交按钮是节点里最后一个纯数字按钮，JS .click() 可用；坐标点击会被右侧面板挡住。
6. 生图结果在节点内的 img[src*="/sd-gen-save-img/"]，用 data-pool-key 或去掉 query 取原图。
"""
import json
import os
import re
import time
import urllib.request

import quark_cdp as cdp

HOME = "https://www.libtv.com/"
CHAT_URL = "https://www.libtv.com/agent"
VIDEO_MODEL = os.environ.get("LIBTV_VIDEO_MODEL", "Happy Horse 1.0")
# 对话创作的模型：H3-Highspeed 35 积分，支持文生 / 首尾帧 / 多模态参考
CHAT_MODEL = os.environ.get("LIBTV_CHAT_MODEL", "H3-Highspeed")
VIDEO_MODES = ("文生视频", "图生视频", "全能参考", "首尾帧")


def _targets():
    return cdp.targets()


def _home_tab():
    fallback = None
    for x in _targets():
        if x.get("type") == "page" and (x.get("url") or "").rstrip("/") == "https://www.libtv.com":
            tab = cdp.Tab(x["webSocketDebuggerUrl"], timeout=40)
            _guard(tab)
            try:
                if tab.eval("!!document.querySelector('button[data-canvas-entry-key]')"):
                    return tab
            except Exception:  # noqa: BLE001
                pass
            if fallback is None:
                fallback = tab
    if fallback is not None:
        return fallback
    t = cdp.new_tab(HOME)
    time.sleep(5)
    tab = cdp.Tab(t["webSocketDebuggerUrl"], timeout=40)
    _guard(tab)
    return tab


def _click_xy(tab, r, wait=0.6):
    if not r or "x" not in r:
        return False
    for typ, btn, bits in (("mouseMoved", "none", 0),
                           ("mousePressed", "left", 1),
                           ("mouseReleased", "left", 0)):
        tab.send("Input.dispatchMouseEvent", type=typ, x=r["x"], y=r["y"],
                 button=btn, buttons=bits, clickCount=1)
    time.sleep(wait)
    return True


def _rect(tab, expr):
    try:
        return json.loads(tab.eval(
            "(()=>{const e=%s;if(!e||!e.offsetParent)return '{}';"
            "const r=e.getBoundingClientRect();"
            "return JSON.stringify({x:r.x+r.width/2,y:r.y+r.height/2})})()" % expr))
    except Exception:  # noqa: BLE001
        return {}


def _click_text(tab, text, tags="button,div,span", wait=0.8):
    expr = ("[...document.querySelectorAll(%s)]"
            ".find(e=>e.offsetParent!==null&&(e.innerText||'').trim()===%s)"
            % (json.dumps(tags), json.dumps(text)))
    return _click_xy(tab, _rect(tab, expr), wait)


def _new_canvas(kind, log):
    """kind: image / video。返回新画布 Tab。"""
    tab = _home_tab()
    tab.send("Page.bringToFront")
    tab.send("Emulation.setFocusEmulationEnabled", enabled=True)
    before = {x.get("id") for x in _targets()
              if x.get("type") == "page" and "/canvas?" in (x.get("url") or "")}
    key = "image-generate" if kind == "image" else "video-generate"
    # 入口按钮常被底部浮层遮挡，坐标点击会落空；带 userGesture 的 JS click 可靠
    clicked = tab.eval("""(()=>{const b=document.querySelector('button[data-canvas-entry-key="%s"]');
      if(!b)return 0;b.click();return 1})()""" % key)
    if not clicked:
        raise RuntimeError("LibTV 首页找不到创作入口 %s" % key)
    home_id = next((x.get("id") for x in _targets()
                    if x.get("webSocketDebuggerUrl") == tab.ws_url), None)
    tab = None
    for _ in range(30):
        fresh = [x for x in _targets()
                 if x.get("type") == "page" and "/canvas?" in (x.get("url") or "")
                 and x.get("id") not in before]
        if fresh:
            tab = cdp.Tab(fresh[0]["webSocketDebuggerUrl"], timeout=60)
            _guard(tab)
            break
        # 有些入口不新开标签，而是在当前标签里导航到画布
        same = next((x for x in _targets() if x.get("id") == home_id
                     and "/canvas?" in (x.get("url") or "")), None)
        if same:
            tab = cdp.Tab(same["webSocketDebuggerUrl"], timeout=60)
            _guard(tab)
            break
        time.sleep(0.5)
    # 新画布不一定马上出现，也可能点到旧标签；优先选「带建议按钮」的全新节点
    want = "图片节点" if kind == "image" else "视频节点"
    cands = []
    for x in _targets():
        if x.get("type") == "page" and "/canvas?" in (x.get("url") or ""):
            cand = cdp.Tab(x["webSocketDebuggerUrl"], timeout=60)
            _guard(cand)
            cands.append(cand)
    if tab is not None and not any(c.ws_url == tab.ws_url for c in cands):
        cands.insert(0, tab)
    fallback = None
    for cand in cands:
        try:
            cand.send("Page.bringToFront")
            cand.send("Emulation.setFocusEmulationEnabled", enabled=True)
            txt = ""
            for _ in range(25):
                time.sleep(1)
                txt = cand.eval("document.body.innerText") or ""
                if "在此编辑" in txt:
                    _click_text(cand, "在此编辑", wait=3)
                    time.sleep(2)
                    txt = cand.eval("document.body.innerText") or ""
                if want in txt:
                    break
            if want not in txt:
                continue
            if fallback is None:
                fallback = cand
            if "尝试：" in txt or "预设提示词" in txt:
                log("  libtv：画布 %s" % cand.eval("location.href"))
                return cand
        except Exception:  # noqa: BLE001
            continue
    if fallback is not None:
        log("  libtv：复用画布 %s" % fallback.eval("location.href"))
        return fallback
    # 首页入口有时只建一个空画布；点左侧「添加节点」才会真正生成节点
    for cand in cands:
        try:
            cand.send("Page.bringToFront")
            txt = ""
            for _ in range(15):
                txt = cand.eval("document.body.innerText") or ""
                if "添加节点" in txt:
                    break
                time.sleep(1)
            if "添加节点" not in txt:
                continue
            cand.eval("""(()=>{const b=[...document.querySelectorAll('button,div')]
              .find(e=>e.offsetParent!==null&&(e.innerText||'').trim()==='添加节点');
              if(!b)return 0;b.click();return 1})()""")
            for _ in range(25):
                time.sleep(1)
                txt = cand.eval("document.body.innerText") or ""
                if want in txt:
                    log("  libtv：已补建%s节点 %s" % (want, cand.eval("location.href")))
                    return cand
        except Exception:  # noqa: BLE001
            continue
    raise RuntimeError("LibTV 画布里没有 %s（请先打开一个 %s 画布）" % (want, want))


def _node(tab, kind):
    prefix = "i-" if kind == "image" else "v-"
    sel = '.node-shell[data-nodeid^="%s"]' % prefix
    if not tab.eval("!!document.querySelector(%s)" % json.dumps(sel)):
        raise RuntimeError("LibTV 画布里没有%s节点" % ("图片" if kind == "image" else "视频"))
    return sel


def _open_node(tab, kind, log):
    prefix = "i-" if kind == "image" else "v-"
    sel = _node(tab, kind)

    def ready_sel():
        return tab.eval("""(()=>{const ns=[...document.querySelectorAll('.node-shell')]
          .filter(n=>(n.getAttribute('data-nodeid')||'').startsWith(%s));
          const f=ns.find(n=>/预设提示词|Lib Image|Lib Video|高级设置/.test(n.innerText||''));
          return f?'.node-shell[data-nodeid="'+f.getAttribute('data-nodeid')+'"]':''})()"""
                        % json.dumps(prefix)) or ""

    if not ready_sel():
        # 节点重载后是折叠的：点标题展开（可信鼠标事件，JS .click() 有时无效）
        title = tab.eval("""(()=>{const root=document.querySelector(%s);
          if(!root)return 'null';
          const e=[...root.querySelectorAll('*')]
            .find(x=>x.children.length===0&&/^(图片|视频)节点/.test((x.innerText||'').trim()));
          if(!e||!e.getBoundingClientRect().width)return 'null';
          const r=e.getBoundingClientRect();
          return JSON.stringify({x:r.x+r.width/2,y:r.y+r.height/2})})()""" % json.dumps(sel))
        if title and title != "null":
            r = json.loads(title)
            _click_xy(tab, r, wait=1.5)
    want = "图生图" if kind == "image" else "首帧生成视频"
    if want in (tab.eval("document.body.innerText") or ""):
        # 建议按钮是 React 受控组件：JS .click() 有效，坐标点击经常落空
        ok = tab.eval("""(()=>{const b=[...document.querySelectorAll('button,div,span')]
          .find(e=>(e.innerText||'').trim()===%s&&e.getBoundingClientRect().width>0);
          if(!b)return 0;b.click();return 1})()""" % json.dumps(want))
        if not ok:
            _click_text(tab, want, wait=2)
        else:
            time.sleep(2)
    # 上传后会多出一个图片节点，必须锁定带表单的那个，不能再用前缀选择器
    exact = ready_sel()
    if not exact:
        raise RuntimeError("LibTV %s节点表单没打开" % kind)
    log("  libtv：%s节点已就绪 [%s]" % (kind, exact.split('"')[-2]))
    return exact


_PROTO_PATCH = r"""(()=>{if(window.__libtvOrigClick)return 1;
  window.__libtvOrigClick=HTMLInputElement.prototype.click;
  HTMLInputElement.prototype.click=function(){
    if(this.type==='file')return;
    return window.__libtvOrigClick.apply(this,arguments)
  };return 1})()"""

_PROTO_RESTORE = r"""(()=>{if(window.__libtvOrigClick){
  HTMLInputElement.prototype.click=window.__libtvOrigClick;
  delete window.__libtvOrigClick}return 1})()"""


def _guard(tab):
    """CDP 层兜底拦截文件选择器（防止任何漏网的程序化 click）。"""
    try:
        tab.send("Page.setInterceptFileChooserDialog", enabled=True)
    except Exception:  # noqa: BLE001
        pass


def _trusted_click(tab, expr, wait=1.0):
    """expr 必须求值为元素；用真实鼠标事件点击（React 菜单只认可信事件）。"""
    return _click_xy(tab, _rect(tab, expr), wait)


def _upload(tab, sel, refs, log):
    if not refs:
        return
    _guard(tab)
    for path in refs[:3]:
        # 只临时禁用 prototype.click（file input），让「本地上传」的 React onClick
        # 正常把 accept 改成 image/*,video/*,audio/*，但不真正打开系统面板。
        # 不能用 input 实例补丁：React 会重建 input，补丁失效就会弹「打开图片」。
        # 也不能改 EventTarget.prototype.dispatchEvent：会破坏 React 状态机。
        tab.eval(_PROTO_PATCH)
        try:
            clicked = tab.eval("""(()=>{const n=document.querySelector(%s);if(!n)return 0;
              const b=[...n.querySelectorAll('button')]
                .find(x=>(x.innerText||'').trim()==='上传');
              if(!b)return 0;b.click();return 1})()""" % json.dumps(sel))
            time.sleep(1)
            tab.eval("""(()=>{const b=[...document.querySelectorAll('[role=menuitem]')]
              .find(e=>(e.innerText||'').trim()==='本地上传');
              if(!b)return 0;b.click();return 1})()""")
            time.sleep(1.2)
        finally:
            tab.eval(_PROTO_RESTORE)
        if not clicked:
            raise RuntimeError("LibTV 节点里找不到「上传」按钮")
        # React 挂臂标志：accept 会从空/图片变成 image/*,video/*,audio/*
        armed = ""
        for _ in range(12):
            armed = tab.eval("""(()=>{const i=document.querySelector(
              'input[data-canvas-file-input="true"]');return i?i.accept:''})()""") or ""
            if "video" in armed:
                break
            time.sleep(0.25)
        doc = tab.send("DOM.getDocument", depth=1)
        node = tab.send("DOM.querySelector", nodeId=doc["root"]["nodeId"],
                        selector='input[data-canvas-file-input="true"]')
        if not node.get("nodeId"):
            raise RuntimeError("LibTV 上传 input 未找到")
        tab.send("DOM.setFileInputFiles", files=[path], nodeId=node["nodeId"])
        time.sleep(3.5)
        if "video" not in armed:
            log("  libtv：警告 上传态未确认（accept=%r），可能被当成画布级上传" % armed)
    log("  libtv：参考图 %d 张已挂载（未弹文件面板）" % min(len(refs), 3))


def _fill(tab, sel, prompt, log):
    ok = tab.eval("(()=>{const e=document.querySelector(%s+' [contenteditable=true]');"
                  "if(!e)return 0;e.focus();return 1})()" % json.dumps(sel))
    if not ok:
        raise RuntimeError("LibTV 提示词框没找到")
    tab.send("Input.insertText", text=prompt[:1200])
    time.sleep(0.5)
    log("  libtv：提示词已填 %d 字" % len(prompt))


def _select_model(tab, sel, model, log):
    if not model:
        return
    cur = tab.eval("(()=>{const t=document.querySelector(%s)?.innerText||'';"
                   "const lines=t.split('\\n');"
                   "const i=lines.findIndex(x=>/参考|全能参考|图片参考|文生视频|图生视频/.test(x));"
                   "return i>0?lines[i-1].trim():''})()" % json.dumps(sel)) or ""
    if cur == model:
        return
    tab.eval("(()=>{const b=[...document.querySelectorAll(%s+' button')]"
              ".find(e=>(e.innerText||'').trim()===%s);if(b)b.click();return 1})()"
             % (json.dumps(sel), json.dumps(cur)))
    time.sleep(1)
    ok = tab.eval("(()=>{const e=[...document.querySelectorAll('[role=menuitem]')]"
                  ".find(x=>(x.innerText||'').includes(%s));if(!e)return 0;e.click();return 1})()"
                  % json.dumps(model))
    time.sleep(1.5)
    log("  libtv：模型 %s -> %s" % (model, "OK" if ok else "未找到"))


def _submit(tab, sel, log):
    r = tab.eval("(()=>{const bs=[...document.querySelectorAll(%s+' button')]"
                 ".filter(e=>e.offsetParent!==null&&/^\\d+$/.test((e.innerText||'').trim()));"
                 "const b=bs[bs.length-1];if(!b)return 'NO';"
                 "b.click();return (b.innerText||'').trim()})()" % json.dumps(sel))
    if r == "NO":
        raise RuntimeError("LibTV 生成按钮（积分）没找到")
    log("  libtv：已提交，消耗 %s 积分" % r)
    return r


def _balance(tab):
    m = re.search(r"2\.5Flash特惠\s*\|\s*(\d+)", tab.eval("document.body.innerText") or "")
    return int(m.group(1)) if m else None


def _wait_image(tab, sel, timeout, log):
    t0 = time.time()
    while time.time() - t0 < timeout:
        info = tab.eval("""(()=>{const n=document.querySelector(%s);if(!n)return '';
          const im=[...n.querySelectorAll('img')].find(i=>(i.getAttribute('src')||'').includes('/sd-gen-save-img/'));
          if(!im)return '';
          return im.getAttribute('data-pool-key')||(im.getAttribute('src')||'').split('?')[0]})()"""
                        % json.dumps(sel))
        if info:
            log("  libtv：出图（%.0fs）" % (time.time() - t0))
            return [info]
        txt = (tab.eval("document.body.innerText") or "")[-500:]
        if "积分不足" in txt or "生成失败" in txt:
            raise RuntimeError("LibTV 生图失败：%s" % txt[-160:])
        time.sleep(5)
    raise RuntimeError("LibTV 生图超时")


def _wait_video(tab, sel, timeout, log):
    t0 = time.time()
    while time.time() - t0 < timeout:
        src = tab.eval("""(()=>{const v=[...document.querySelectorAll('video')]
          .map(x=>x.currentSrc||x.getAttribute('src')||'').filter(Boolean);
          if(v.length)return v[v.length-1];
          const h=document.documentElement.outerHTML;
          const m=h.match(/https?:[^"'\\s]+\\.mp4[^"'\\s]*/g);
          return m&&m.length?m[m.length-1]:''})()""")
        if src:
            log("  libtv：出片（%.0fs）" % (time.time() - t0))
            return [src]
        txt = (tab.eval("document.body.innerText") or "")[-600:]
        if "积分不足" in txt or "生成失败" in txt:
            raise RuntimeError("LibTV 生视频失败：%s" % txt[-180:])
        time.sleep(8)
    raise RuntimeError("LibTV 生视频超时（页面未出现 video/mp4，需人工复核）")


# ---------------------------------------------------------------- 对话创作
_COMPOSER_JS = r"""const _sb=document.querySelector('button[data-pc-send="true"]');
  let _n=_sb&&_sb.parentElement;
  for(let i=0;i<10&&_n;i++){if(_n.querySelector('.ChatRichInput-editor'))break;_n=_n.parentElement}"""


def _composer(tab, tail):
    """在 composer 容器里跑一段 JS，_n 为容器。"""
    return tab.eval("(()=>{%s;if(!_n)return '';%s})()" % (_COMPOSER_JS, tail))


def _chat_mode(tab):
    """当前视频模式（文生视频 / 图生视频 / ...）。"""
    return _composer(tab, r"""
      const e=[..._n.querySelectorAll('button')]
        .find(x=>/^(文生视频|图生视频|全能参考|首尾帧)$/.test((x.innerText||'').trim()));
      return e?(e.innerText||'').trim():''""") or ""


def _chat_model_idx(tab):
    """模型 chip 的下标：紧跟在「创作模式」按钮后面那个（视频/图片模式都一样）。"""
    return _composer(tab, r"""
      const bs=[..._n.querySelectorAll('button')];
      const i=bs.findIndex(x=>x.getAttribute('aria-label')==='创作模式');
      return i>=0&&bs[i+1]?String(i+1):''""") or ""


def _chat_model(tab):
    idx = _chat_model_idx(tab)
    if not idx:
        return ""
    return _composer(tab, r"""
      const e=[..._n.querySelectorAll('button')][%s];
      return e?(e.innerText||'').trim():''""" % idx) or ""


def _chat_has_mode_chip(tab):
    """图片生成模式没有子模式 chip；视频生成才有（文生视频/图生视频…）。"""
    return bool(_composer(tab, r"""
      const e=[..._n.querySelectorAll('button')]
        .find(x=>/^(文生视频|图生视频|全能参考|首尾帧)$/.test((x.innerText||'').trim()));
      return e?'1':''"""))


def _chat_cost(tab):
    return _composer(tab, r"""
      const bs=[..._n.querySelectorAll('button')];
      const e=bs.find(x=>/^\d+$/.test((x.innerText||'').trim()));
      return e?(e.innerText||'').trim():''""") or ""


def _chat_chips(tab):
    """附件 chip（图片1/图片2…）。同一个 chip 的文本在 DOM 里可能出现多次，必须去重。"""
    try:
        raw = json.loads(tab.eval(r"""JSON.stringify([...document.querySelectorAll('*')]
          .filter(e=>e.children.length===0&&/^图片\d+$/.test((e.innerText||'').trim()))
          .map(e=>(e.innerText||'').trim()))""") or "[]")
    except Exception:  # noqa: BLE001
        return []
    seen, out = set(), []
    for x in raw:
        if x not in seen:
            seen.add(x)
            out.append(x)
    return out


def _center(tab, expr, scroll=False):
    if scroll:
        tab.eval("(()=>{const e=%s;if(e)e.scrollIntoView({block:'center'});return 1})()" % expr)
        time.sleep(0.6)
    r = tab.eval("""(()=>{const e=%s;if(!e)return 'NO';
      const b=e.getBoundingClientRect();
      if(!b.width||b.top<0||b.bottom>innerHeight)return 'NO';
      return JSON.stringify({x:b.x+b.width/2,y:b.y+b.height/2})})()""" % expr)
    return json.loads(r) if r and r != "NO" else None


def _tap(tab, expr, wait=1.5, scroll=False):
    p = _center(tab, expr, scroll)
    if not p:
        return False
    return _click_xy(tab, p, wait)


def _chat_tab(fresh=True):
    """打开/复用 /agent 对话页；fresh=True 重新载入，得到干净会话。"""
    tab = None
    for x in _targets():
        if x.get("type") == "page" and "/agent" in (x.get("url") or ""):
            tab = cdp.Tab(x["webSocketDebuggerUrl"], timeout=60)
            break
    if tab is None:
        t = cdp.new_tab(CHAT_URL)
        time.sleep(5)
        tab = cdp.Tab(t["webSocketDebuggerUrl"], timeout=60)
    tab.send("Page.bringToFront")
    tab.send("Emulation.setFocusEmulationEnabled", enabled=True)
    _guard(tab)
    if fresh:
        tab.goto(CHAT_URL)
    for _ in range(40):
        if tab.eval("!!document.querySelector('.ChatRichInput-editor')"):
            time.sleep(1.5)
            return tab
        time.sleep(1)
    raise RuntimeError("LibTV 对话页没加载出输入框（检查登录态）")


def _wait_true(tab, expr, tries=12, interval=0.7):
    """轮询一个 JS 布尔表达式，直到为真。"""
    for _ in range(tries):
        try:
            if tab.eval(expr):
                return True
        except Exception:  # noqa: BLE001
            pass
        time.sleep(interval)
    return False


def _chat_enter_mode(tab, mode, log):
    """创作模式 -> 视频生成 / 图片生成 / Agent。菜单有动画，必须等它出来再点。"""
    cur = tab.eval("""(()=>{const b=document.querySelector('button[aria-label="创作模式"]');
      return b?(b.innerText||'').trim():''})()""") or ""
    if cur == mode:
        return
    btn = """document.querySelector('button[aria-label="创作模式"]')"""
    item = """[...document.querySelectorAll('[role=menuitem]')]
      .filter(e=>(e.innerText||'').trim()===%s)
      .filter(e=>e.getBoundingClientRect().width>0).pop()""" % json.dumps(mode)
    seen = """(()=>{const es=[...document.querySelectorAll('[role=menuitem]')]
      .filter(e=>(e.innerText||'').trim()===%s);
      return es.length>0})()""" % json.dumps(mode)
    for _ in range(3):
        _tap(tab, btn, 1.0)
        if _wait_true(tab, seen, tries=10, interval=0.6):
            break
        time.sleep(0.6)
    else:
        raise RuntimeError("LibTV 创作模式里没有「%s」（菜单没弹出）" % mode)
    if not _tap(tab, item, 2.5):
        raise RuntimeError("LibTV 创作模式「%s」点不中" % mode)
    log("  libtv：创作模式 %s -> %s" % (cur or "?", mode))


def _chat_enter_video(tab, log):
    _chat_enter_mode(tab, "视频生成", log)


def _chat_pick_model(tab, model, log):
    cur = _chat_model(tab)
    if not model or cur == model:
        return
    chip = _chat_model_idx(tab)
    if not chip:
        raise RuntimeError("LibTV 对话页找不到模型 chip")
    idx = int(chip)
    if not _tap(tab, """(()=>{%s;const bs=[..._n.querySelectorAll('button')];return bs[%d]})()"""
                % (_COMPOSER_JS, idx), 2):
        raise RuntimeError("LibTV 模型 chip 点不开")
    item = """[...document.querySelectorAll('*')]
      .filter(e=>e.children.length===0&&(e.innerText||'').trim()===%s)
      .filter(e=>e.getBoundingClientRect().width>0).pop()""" % json.dumps(model)
    if not _tap(tab, item, 3, scroll=True):
        raise RuntimeError("LibTV 模型列表里没有「%s」" % model)
    log("  libtv：模型 %s -> %s" % (cur or "默认", _chat_model(tab) or model))


def _chat_upload(tab, refs, log):
    """对话页直塞图片：不点按钮、不弹系统面板。返回成功挂载张数。"""
    if not refs:
        return 0
    _guard(tab)
    n = 0
    for path in refs[:3]:
        ok = tab.eval("""(()=>{const i=[...document.querySelectorAll('input[type=file]')]
          .find(x=>x.multiple&&(x.accept||'').includes('video'));
          if(!i)return 0;i.id='libtv-chat-upload';return 1})()""")
        if not ok:
            raise RuntimeError("LibTV 对话页上传 input 未找到")
        doc = tab.send("DOM.getDocument", depth=1)
        node = tab.send("DOM.querySelector", nodeId=doc["root"]["nodeId"],
                        selector="#libtv-chat-upload")
        if not node.get("nodeId"):
            raise RuntimeError("LibTV 对话页上传 input 节点取不到")
        tab.send("DOM.setFileInputFiles", files=[path], nodeId=node["nodeId"])
        for _ in range(20):
            time.sleep(0.6)
            c = len(_chat_chips(tab))
            if c > n:
                n = c
                break
        else:
            log("  libtv：第 %d 张图没挂上" % (n + 1))
    if not n:
        raise RuntimeError("LibTV 对话页参考图挂载失败")
    log("  libtv：参考图 %d 张已挂载（对话页，未弹文件面板）" % n)
    return n


def _chat_set_mode(tab, want, log):
    """切视频生成模式（必须在上传图片之后调 图生视频）。"""
    cur = _chat_mode(tab)
    if not cur:
        raise RuntimeError("LibTV 对话页没有视频模式 chip（创作模式没切到视频生成？）")
    if cur == want:
        log("  libtv：模式已是 %s" % want)
        return True
    chip = _composer(tab, r"""
      const bs=[..._n.querySelectorAll('button')];
      const i=bs.findIndex(x=>/^(文生视频|图生视频|全能参考|首尾帧)$/.test((x.innerText||'').trim()));
      return i>=0?String(i):''""")
    if not chip:
        raise RuntimeError("LibTV 找不到模式 chip")
    if not _tap(tab, """(()=>{%s;const bs=[..._n.querySelectorAll('button')];return bs[%s]})()"""
                % (_COMPOSER_JS, chip), 1.5):
        raise RuntimeError("LibTV 模式 chip 点不开")
    item = """[...document.querySelectorAll('*')]
      .filter(e=>e.children.length===0&&(e.innerText||'').trim()===%s)
      .filter(e=>e.getBoundingClientRect().width>0).pop()""" % json.dumps(want)
    _wait_true(tab, """(()=>{const es=[...document.querySelectorAll('*')]
      .filter(e=>e.children.length===0&&(e.innerText||'').trim()===%s);
      return es.length>0})()""" % json.dumps(want), tries=8, interval=0.5)
    if not _tap(tab, item, 2.5, scroll=True):
        raise RuntimeError("LibTV 视频模式里没有「%s」" % want)
    got = _chat_mode(tab)
    log("  libtv：视频模式 %s -> %s" % (cur, got or "?"))
    if got != want:
        raise RuntimeError("LibTV 视频模式切换失败（仍是 %s）" % (got or "未知"))
    return True


def _chat_text(tab):
    """编辑器文本（去掉 ProseMirror 的零宽占位符 \\u200b）。"""
    return (tab.eval("document.querySelector('.ChatRichInput-editor')?.innerText") or "")\
        .replace("\u200b", "").strip()


def _chat_clear(tab, log):
    """清空输入框。LibTV 会恢复上次草稿，草稿里可能带旧图片 chip，
    而 chip 就在编辑器内部——不清干净，后面上传的图会跟旧 chip 混在一起。"""
    ok = tab.eval("""(()=>{const e=document.querySelector('.ChatRichInput-editor');
      if(!e)return 0;e.focus();return 1})()""")
    if not ok:
        raise RuntimeError("LibTV 对话页提示词框没找到")
    txt = ""
    for attempt in range(3):
        for typ in ("keyDown", "keyUp"):
            tab.send("Input.dispatchKeyEvent", type=typ, key="a", code="KeyA",
                     windowsVirtualKeyCode=65, nativeVirtualKeyCode=65, modifiers=2)
        for typ in ("keyDown", "keyUp"):
            tab.send("Input.dispatchKeyEvent", type=typ, key="Backspace",
                     code="Backspace", windowsVirtualKeyCode=8, nativeVirtualKeyCode=8)
        time.sleep(0.7)
        txt = _chat_text(tab)
        # 空段落里 ProseMirror 会留一个 \u200b，必须先剔掉再判空
        if not txt and not _chat_chips(tab):
            log("  libtv：输入框已清空（草稿 / 旧图片 chip 已清）")
            return True
    raise RuntimeError("LibTV 输入框清不干净（text=%r chips=%s）"
                       % (txt[:40], _chat_chips(tab)))


def _chat_type(tab, prompt, log):
    """追加写提示词——绝对不能 Ctrl+A，否则会把编辑器里的图片 chip 一起删掉。"""
    ok = tab.eval("""(()=>{const e=document.querySelector('.ChatRichInput-editor');
      if(!e)return 0;e.focus();
      const r=document.createRange();r.selectNodeContents(e);r.collapse(false);
      const s=getSelection();s.removeAllRanges();s.addRange(r);return 1})()""")
    if not ok:
        raise RuntimeError("LibTV 对话页提示词框没找到")
    tab.send("Input.insertText", text=prompt[:1200])
    time.sleep(0.9)
    txt = _chat_text(tab)
    if prompt[:6] not in txt:
        raise RuntimeError("LibTV 提示词没写进去")
    log("  libtv：提示词已填 %d 字" % len(prompt))
    return txt


def _chat_send(tab, log):
    # 写完提示词后发送按钮会短暂 disabled（编辑器还在提交），必须等它变可用
    ready = _wait_true(tab, """(()=>{const b=document.querySelector('button[data-pc-send="true"]');
      return !!(b&&!b.disabled)})()""", tries=16, interval=0.5)
    cost = _chat_cost(tab)
    # 发送后输入区会重置回默认模式（积分不足还会弹购买浮层），所以先记录再点
    mdl, md = _chat_model(tab), _chat_mode(tab)
    chips = _chat_chips(tab)
    log("  libtv：即将发送（对话创作，%s / %s，图片 %d 张），预计 %s 积分"
        % (mdl or "?", md or "-", len(chips), cost or "?"))
    if not ready:
        raise RuntimeError("LibTV 对话页发送按钮不可用（提示词或附件未就绪）")
    sent = tab.eval("""(()=>{const b=document.querySelector('button[data-pc-send="true"]');
      if(!b||b.disabled)return 0;b.click();return 1})()""")
    if not sent:
        raise RuntimeError("LibTV 对话页发送按钮不可用")
    return cost


def _chat_wait_video(tab, before, timeout, log):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            urls = json.loads(tab.eval(r"""JSON.stringify((document.documentElement.outerHTML
              .match(/https?:[^"'\s]+\.mp4[^"'\s]*/g)||[]))""") or "[]")
        except Exception:  # noqa: BLE001
            urls = []
        new = [u for u in urls if u not in before]
        if new:
            log("  libtv：出片（%.0fs）" % (time.time() - t0))
            return [new[-1].split("?")[0]]
        # 积分不足时 LibTV 会直接跳到会员/购买页，比抓正文关键词可靠
        try:
            here = tab.eval("location.href") or ""
        except Exception:  # noqa: BLE001
            here = ""
        if any(k in here for k in ("/pricing", "/member", "/vip", "/upgrade",
                                   "/subscribe", "purchase")):
            raise RuntimeError("LibTV 积分不足（余额不够本次生成，页面已跳购买页）")
        try:
            txt = tab.eval("document.body.innerText") or ""
        except Exception:  # noqa: BLE001
            txt = ""
        low = txt[-1200:]
        # 积分不足时 LibTV 会在 /agent 上盖一层会员/购买浮层（URL 不变），
        # 只能靠这些购买页特征词识别
        if any(k in txt for k in ("积分有效期规则", "如何获取更多积分", "积分返还规则",
                                  "会员&积分")):
            raise RuntimeError("LibTV 积分不足（余额不够本次生成，已弹出会员/购买浮层）")
        for kw in ("积分不足", "余额不足", "生成失败", "内容违规", "敏感"):
            if kw in low:
                i = low.find(kw)
                raise RuntimeError("LibTV 生视频失败：%s"
                                   % re.sub(r"\s+", " ", low[i:i + 120]))
        time.sleep(5)
    raise RuntimeError("LibTV 对话页生视频超时（%ds）" % timeout)


def generate_video_chat(prompt, refs=None, duration=5, ratio="16:9",
                        resolution="720P", timeout=1200, log=print):
    """LibTV 对话创作生视频。

    顺序是硬的（实测）：
      清空草稿 -> 上传图片 -> 追加写提示词 -> 最后切「图生视频」 -> 发送
    理由：
      1. 写文字会把模式重置回「文生视频」，所以模式必须最后切；
      2. chip 在编辑器内部，先 Ctrl+A 再写字会把图片删掉，所以提示词只能追加；
      3. LibTV 会恢复上次草稿（含旧图片 chip），不先清空会跟新图混在一起。
    """
    tab = _chat_tab(fresh=True)
    _chat_enter_video(tab, log)
    _chat_pick_model(tab, CHAT_MODEL, log)
    _chat_clear(tab, log)
    before = set()
    try:
        before = set(json.loads(tab.eval(r"""JSON.stringify((document.documentElement.outerHTML
          .match(/https?:[^"'\s]+\.mp4[^"'\s]*/g)||[]))""") or "[]"))
    except Exception:  # noqa: BLE001
        pass
    n = _chat_upload(tab, refs or [], log)
    _chat_type(tab, prompt, log)
    if n:
        _chat_set_mode(tab, "图生视频", log)
        left = len(_chat_chips(tab))
        if left < n:
            raise RuntimeError("LibTV 图片 chip 丢了（%d -> %d），图生视频不成立" % (n, left))
    else:
        _chat_set_mode(tab, "文生视频", log)
    _chat_send(tab, log)
    return _chat_wait_video(tab, before, timeout, log)


def download(url):
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0", "Referer": "https://www.libtv.com/"})
    return urllib.request.urlopen(req, timeout=180).read()


def _chat_wait_image(tab, before, timeout, log):
    """等对话页出图：新出现的 img[src*="/sd-gen-save-img/"]。"""
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            imgs = json.loads(tab.eval(r"""JSON.stringify([...document.querySelectorAll('img')]
              .map(i=>i.getAttribute('src')||'')
              .filter(s=>s.includes('/sd-gen-save-img/')))""") or "[]")
        except Exception:  # noqa: BLE001
            imgs = []
        new = [u for u in imgs if u not in before]
        if new:
            log("  libtv：出图（%.0fs）" % (time.time() - t0))
            return [new[-1].split("?")[0]]
        try:
            txt = tab.eval("document.body.innerText") or ""
        except Exception:  # noqa: BLE001
            txt = ""
        if any(k in txt for k in ("积分有效期规则", "如何获取更多积分", "积分返还规则",
                                  "会员&积分")):
            raise RuntimeError("LibTV 积分不足（余额不够本次生成，已弹出会员/购买浮层）")
        low = txt[-1200:]
        for kw in ("积分不足", "余额不足", "生成失败", "内容违规", "敏感"):
            if kw in low:
                i = low.find(kw)
                raise RuntimeError("LibTV 生图失败：%s" % re.sub(r"\s+", " ", low[i:i + 120]))
        time.sleep(4)
    raise RuntimeError("LibTV 对话页生图超时（%ds）" % timeout)


def generate_image_chat(prompt, refs=None, ratio="16:9", resolution="2K",
                        timeout=600, log=print):
    """LibTV 对话创作「图片生成」。带参考图即图生图（默认 Seedream 5.5，约 5~6 积分）。

    图片生成模式没有子模式 chip，图生图由「是否附图」自动决定，
    所以顺序只需：清草稿 -> 传图 -> 追加写词 -> 发送。
    """
    tab = _chat_tab(fresh=True)
    _chat_enter_mode(tab, "图片生成", log)
    _chat_clear(tab, log)
    try:
        before = set(json.loads(tab.eval(r"""JSON.stringify([...document.querySelectorAll('img')]
          .map(i=>i.getAttribute('src')||'')
          .filter(s=>s.includes('/sd-gen-save-img/')))""") or "[]"))
    except Exception:  # noqa: BLE001
        before = set()
    n = _chat_upload(tab, refs or [], log)
    _chat_type(tab, prompt, log)
    if n:
        left = len(_chat_chips(tab))
        if left < n:
            raise RuntimeError("LibTV 图片 chip 丢了（%d -> %d），图生图不成立" % (n, left))
    _chat_send(tab, log)
    return _chat_wait_image(tab, before, timeout, log)


def generate_image(prompt, refs=None, ratio="16:9", resolution="2K",
                   timeout=600, log=print):
    """默认走「对话创作 → 图片生成」（不碰画布）；LIBTV_IMAGE_PATH=canvas 可回退。"""
    if os.environ.get("LIBTV_IMAGE_PATH", "chat").lower() == "canvas":
        tab = _new_canvas("image", log)
        sel = _open_node(tab, "image", log)
        _upload(tab, sel, refs or [], log)
        _fill(tab, sel, prompt, log)
        _submit(tab, sel, log)
        return _wait_image(tab, sel, timeout, log)
    return generate_image_chat(prompt, refs=refs, ratio=ratio,
                               resolution=resolution, timeout=timeout, log=log)


def generate_video(prompt, refs=None, duration=5, ratio="16:9",
                   resolution="720P", timeout=1200, log=print):
    """默认走「对话创作」（不碰画布）；LIBTV_VIDEO_PATH=canvas 可切回画布。"""
    if os.environ.get("LIBTV_VIDEO_PATH", "chat").lower() == "canvas":
        tab = _new_canvas("video", log)
        sel = _open_node(tab, "video", log)
        _select_model(tab, sel, VIDEO_MODEL, log)
        _upload(tab, sel, refs or [], log)
        _fill(tab, sel, prompt, log)
        _submit(tab, sel, log)
        return _wait_video(tab, sel, timeout, log)
    return generate_video_chat(prompt, refs=refs, duration=duration, ratio=ratio,
                               resolution=resolution, timeout=timeout, log=log)


def ready():
    try:
        tab = _home_tab()
        txt = tab.eval("document.body.innerText") or ""
        return {"cdp": True, "tab": True,
                "logged_in": "积分" in txt and "创作" in txt,
                "balance": _balance(tab)}
    except Exception as e:  # noqa: BLE001
        return {"cdp": False, "tab": False, "logged_in": False, "error": str(e)}
