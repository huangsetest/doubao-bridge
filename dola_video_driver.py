"""dola.com 视频生成驱动（走夸克代理实例，默认 CDP 端口 9444）。

链路：夸克专用实例（SOCKS5 出口 127.0.0.1:10888 → VPS，解除地域限制）
      → CDP 控制页面 → 进视频模式 → 设比例/时长 → 填词 → 发送 → 等成片 URL

⚠️ 账号额度现状（2026-12-09 实测）：
    dola 提示「近 7 天的免费额度用完了，预计 2026-12-15 01:25（GMT+08:00）恢复」，
    设置里没有会员/充值入口，额度恢复前无法出片。驱动本身链路已验证可用。

用法（CLI）：
    python dola_video_driver.py "提示词" 9:16 10
"""
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import quark_cdp as cdp  # noqa: E402

PORT = int(os.environ.get("DOLA_CDP_PORT", "9444"))
BASE = "https://www.dola.com"
OP = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # 绕系统代理

# ───────────────────────── 页面选择器（实测） ─────────────────────────
SEL_MODE_CHIP = '[data-testid="skill_input_exit_button"]'
SEL_PARAMS = '[data-creation-params-panel-id]'
SEL_INPUT = '[data-testid=chat_input_input]'
SEL_VIEWPORT = ".guidance-input-editor-viewport"
SEL_EDITOR = ".ProseMirror"

VIDEO_BTN_JS = """(()=>{const b=[...document.querySelectorAll('button')].filter(x=>{
    if(x.offsetParent===null)return false;
    const cs=getComputedStyle(x); if(cs.visibility==='hidden')return false;
    const q=x.getBoundingClientRect(); if(q.width<20)return false;
    return /^视频生成$/.test((x.textContent||'').trim());});
    if(!b.length)return 'NO';
    const e=b[b.length-1];
    const q=e.getBoundingClientRect(), cx=q.x+q.width/2, cy=q.y+q.height/2;
    const mk=(t)=>new PointerEvent(t,{bubbles:true,cancelable:true,composed:true,pointerId:1,pointerType:'mouse',isPrimary:true,button:0,buttons:1,clientX:cx,clientY:cy});
    e.dispatchEvent(mk('pointerdown'));
    e.dispatchEvent(new MouseEvent('mousedown',{bubbles:true,cancelable:true,composed:true,button:0,buttons:1,view:window,clientX:cx,clientY:cy}));
    e.dispatchEvent(mk('pointerup'));
    e.dispatchEvent(new MouseEvent('mouseup',{bubbles:true,cancelable:true,composed:true,button:0,buttons:1,view:window,clientX:cx,clientY:cy}));
    e.dispatchEvent(new MouseEvent('click',{bubbles:true,cancelable:true,composed:true,button:0,buttons:1,view:window,clientX:cx,clientY:cy}));
    return 'CLICKED';})()"""

QUOTA_WORDS = ("免费额度用完", "额度用完了", "次数已用完", "额度不足", "休息一阵子")


# ───────────────────────── 基础 ─────────────────────────
def tab_of(port=PORT, url_part="dola.com", create=True):
    """找已打开的 dola 页；没有就新开一个（新开会多等加载，但比直接失败强）。"""
    info = json.loads(OP.open("http://127.0.0.1:%d/json/list" % port, timeout=10).read().decode())
    cands = [t for t in info if t.get("type") == "page" and url_part in (t.get("url") or "")]
    if cands:
        return cdp.Tab(cands[-1]["webSocketDebuggerUrl"], timeout=30)
    if not create:
        raise RuntimeError("没有 dola 页面（端口 %d）" % port)
    req = urllib.request.Request(
        "http://127.0.0.1:%d/json/new?%s" % (port, urllib.parse.quote(BASE + "/chat/", safe="")),
        method="PUT")
    with OP.open(req, timeout=25) as r:
        t = json.loads(r.read().decode())
    tab = cdp.Tab(t["webSocketDebuggerUrl"], timeout=30)
    for _ in range(40):  # 等输入区出现（首屏要 20~40s）
        time.sleep(2)
        if tab.eval("String(document.querySelectorAll('[data-testid=chat_input_input]').length)") not in ("0", "None", ""):
            break
    return tab


def prepare(tab, log=print):
    """🔴 三条必做初始化，少一条后面全乱：
    1. Emulation.setDeviceMetricsOverride 1600x1000 —— 窗口只有 800px 时模型/参数 chip 会收进「...」
    2. Emulation.setFocusEmulationEnabled —— 后台标签页 document.hidden=true 时，
       dola 会把输入框渲染成 visibility:hidden，任何点击/insertText 全部落空（最坑的一条）
    3. Page.bringToFront
    """
    tab.send("Emulation.setDeviceMetricsOverride", width=1600, height=1000,
             deviceScaleFactor=1, mobile=False)
    try:
        tab.send("Emulation.setFocusEmulationEnabled", enabled=True)
    except Exception as ex:  # 老内核没有该命令
        log("  dola: 焦点模拟不可用 %s" % ex)
    tab.send("Page.bringToFront")
    time.sleep(0.8)


def click_at(tab, x, y):
    for t, kw in (("mouseMoved", {}),
                  ("mousePressed", {"button": "left", "buttons": 1, "clickCount": 1}),
                  ("mouseReleased", {"button": "left", "buttons": 0, "clickCount": 1})):
        tab.send("Input.dispatchMouseEvent", type=t, x=x, y=y, **kw)
        time.sleep(0.1)


def js_click(tab, sel, exact_text=None, scope_sel=None, min_w=0):
    """对目标派发完整指针事件序列。⚠️ React/Radix 只认 pointerdown，原生 click() 无效。
    但发送按钮例外——必须真实鼠标坐标点击（见 send()）。"""
    return tab.eval("""(()=>{
      const scope = %s ? document.querySelector(%s) : document;
      let e;
      if (%s) {
        e = [...scope.querySelectorAll('button,a,div[role=button]')]
          .find(x=>(x.textContent||'').trim()===%s && x.getBoundingClientRect().width>%d);
      } else {
        e = document.querySelector(%s);
      }
      if(!e) return 'NO_EL';
      const q=e.getBoundingClientRect(), cx=q.x+q.width/2, cy=q.y+q.height/2;
      const mk=(t)=>new PointerEvent(t,{bubbles:true,cancelable:true,composed:true,pointerId:1,
        pointerType:'mouse',isPrimary:true,button:0,buttons:1,clientX:cx,clientY:cy});
      e.dispatchEvent(mk('pointerdown'));
      e.dispatchEvent(new MouseEvent('mousedown',{bubbles:true,cancelable:true,composed:true,button:0,buttons:1,view:window,clientX:cx,clientY:cy}));
      e.dispatchEvent(mk('pointerup'));
      e.dispatchEvent(new MouseEvent('mouseup',{bubbles:true,cancelable:true,composed:true,button:0,buttons:1,view:window,clientX:cx,clientY:cy}));
      e.dispatchEvent(new MouseEvent('click',{bubbles:true,cancelable:true,composed:true,button:0,buttons:1,view:window,clientX:cx,clientY:cy}));
      return 'OK';})()""" % (json.dumps(scope_sel) if scope_sel else "null",
                            json.dumps(scope_sel) if scope_sel else "null",
                            "true" if exact_text else "false",
                            json.dumps(exact_text) if exact_text else "null",
                            int(min_w),
                            json.dumps(sel)))


def chip(tab):
    return str(tab.eval("""(()=>{const b=document.querySelector(%s);
      return b?(b.textContent||'').trim():'NONE';})()""" % json.dumps(SEL_MODE_CHIP)))


def params_chip(tab):
    return str(tab.eval("""(()=>{const b=document.querySelector(%s);
      return b?(b.textContent||'').replace(/\\s+/g,' ').trim():'NONE';})()""" % json.dumps(SEL_PARAMS)))


def page_text(tab):
    return str(tab.eval("""(()=>{const m=document.querySelector('main')||document.body;
      return (m.textContent||'').replace(/\\s+/g,' ');})()"""))


def quota_exhausted(tab):
    t = page_text(tab)
    return any(w in t for w in QUOTA_WORDS)


def assistant_count(tab):
    """数助手侧回复气泡。dola 的用户消息带 data-message-role="user"，其余即助手侧。
    额度用尽时消息只留红叹号、永远不出现助手气泡 —— 这是最可靠的失败判据。"""
    return int(str(tab.eval("""String([...document.querySelectorAll('[data-message-role]')]
      .filter(e=>e.getAttribute('data-message-role')!=='user').length)""")) or 0)


def message_failed(tab):
    """dola 发不出去时的表现：输入框上方「发送队列」，或用户气泡旁红色感叹号。"""
    r = tab.eval("""(()=>{
      const q=[...document.querySelectorAll('[class*=queue],[class*=Queue],[data-testid*=queue]')]
        .filter(e=>{const b=e.getBoundingClientRect();return b.width>40&&b.height>18;});
      if(q.length) return 'QUEUED';
      // 红色小图标：取用户消息所在行内的小尺寸 svg，看填充色是否偏红
      const row=[...document.querySelectorAll('[data-message-role=user]')].pop();
      if(row){
        const box=row.parentElement||row;
        const reds=[...box.querySelectorAll('svg,i,span')].filter(e=>{
          const b=e.getBoundingClientRect(); if(b.width<6||b.width>34) return false;
          const cs=getComputedStyle(e);
          const c=cs.fill+cs.color+cs.stroke;
          const m=c.match(/rgb\\((\\d+),\\s*(\\d+),\\s*(\\d+)\\)/);
          if(m){const r0=+m[1],g0=+m[2],b0=+m[3]; return r0>170&&g0<110&&b0<110;}
          return /red|destructive|error/i.test(c);
        });
        if(reds.length) return 'ERROR_ICON';
      }
      return 'NONE';
    })()""")
    return r


# ───────────────────────── 步骤 ─────────────────────────
def enter_video_mode(tab, log=print):
    """底部功能条直点「视频生成」；找不到才开左侧「+」菜单。"""
    cur = chip(tab)
    if cur and cur != "NONE":
        log("  dola: 已在视频模式（%s）" % cur)
        return True
    r = tab.eval(VIDEO_BTN_JS)
    log("  dola: 视频生成 chip -> %s" % r)
    if r != "CLICKED":
        # 新会话首屏是骨架屏，功能 chips 比输入框晚 5~20s 才渲染出来，必须轮询
        for i in range(10):
            time.sleep(2)
            r = tab.eval(VIDEO_BTN_JS)
            if r == "CLICKED":
                log("  dola: 视频生成 chip 第 %d 轮出现" % i)
                break
        log("  dola: 视频生成 chip 轮询结果 %s" % r)
    if r != "CLICKED":
        plus = tab.eval("""(()=>{const b=[...document.querySelectorAll('button')].filter(x=>{
            if(x.offsetParent===null)return false;
            const cs=getComputedStyle(x); if(cs.visibility==='hidden')return false;
            const t=(x.textContent||'').trim(); const q=x.getBoundingClientRect();
            return t==='' && q.width>=28 && q.width<=48 && q.y>innerHeight-140 && q.x<innerWidth*0.5;});
            if(!b.length)return 'NO';
            const q=b[0].getBoundingClientRect();
            return JSON.stringify({cx:Math.round(q.x+q.width/2),cy:Math.round(q.y+q.height/2)});})()""")
        log("  dola: + -> %s" % plus)
        if plus != "NO":
            d = json.loads(plus)
            click_at(tab, d["cx"], d["cy"])
            time.sleep(1.5)
            r = tab.eval(VIDEO_BTN_JS)
            log("  dola: 视频生成 chip(+菜单) -> %s" % r)
    time.sleep(2.0)
    # ⚠️ 别用 skill_input_exit_button 判成败：部分布局下这个 data-testid 拿不到（返回 NONE），
    #    但视频模式其实已经进好了。以「参数 chip 存在」为准（形如 '自动 · 10s'）。
    #    参数条比模式切换晚几秒渲染，必须轮询。
    ok = False
    for i in range(8):
        p = params_chip(tab)
        if p not in ("NONE", ""):
            ok = True
            log("  dola: 参数条就绪 %s（第 %d 轮）" % (p, i))
            break
        time.sleep(1.5)
    log("  dola: 视频模式=%s（参数 chip：%s）" % (ok, params_chip(tab)))
    return ok


def set_ratio(tab, ratio="9:16", log=print):
    """比例按钮组在参数面板里：自动/3:4/4:3/9:16/16:9/1:1/21:9。"""
    for rnd in range(3):
        js_click(tab, SEL_PARAMS)
        time.sleep(1.3)
        r = tab.eval("""(()=>{
          const p=[...document.querySelectorAll(%s)]
            .filter(x=>x.offsetParent!==null && x.getBoundingClientRect().width>200)[0];
          if(!p) return 'NO_PANEL';
          const b=[...p.querySelectorAll('button')].find(x=>(x.textContent||'').trim()===%s);
          if(!b) return 'NO_BTN';
          const q=b.getBoundingClientRect(), cx=q.x+q.width/2, cy=q.y+q.height/2;
          const mk=(t)=>new PointerEvent(t,{bubbles:true,cancelable:true,composed:true,pointerId:1,
            pointerType:'mouse',isPrimary:true,button:0,buttons:1,clientX:cx,clientY:cy});
          b.dispatchEvent(mk('pointerdown'));
          b.dispatchEvent(new MouseEvent('mousedown',{bubbles:true,cancelable:true,composed:true,button:0,buttons:1,view:window,clientX:cx,clientY:cy}));
          b.dispatchEvent(mk('pointerup'));
          b.dispatchEvent(new MouseEvent('mouseup',{bubbles:true,cancelable:true,composed:true,button:0,buttons:1,view:window,clientX:cx,clientY:cy}));
          b.dispatchEvent(new MouseEvent('click',{bubbles:true,cancelable:true,composed:true,button:0,buttons:1,view:window,clientX:cx,clientY:cy}));
          return 'CLICKED';})()""" % (json.dumps(SEL_PARAMS), json.dumps(ratio)))
        log("  dola: 比例 %s -> %s（第 %d 轮）" % (ratio, r, rnd))
        tab.send("Input.dispatchKeyEvent", type="keyDown", key="Escape", code="Escape", windowsVirtualKeyCode=27)
        tab.send("Input.dispatchKeyEvent", type="keyUp", key="Escape", code="Escape", windowsVirtualKeyCode=27)
        time.sleep(0.7)
        if r == "CLICKED" and ratio in params_chip(tab):
            return True
    return False


def parse_seconds(tab):
    """从参数 chip（形如 '9:16 · 7s'）读当前时长；读不到返回 None。"""
    m = re.search(r"(\d+)\s*s", params_chip(tab))
    return int(m.group(1)) if m else None


def set_duration(tab, seconds=5, log=print):
    """时长是 radix slider：aria-valuemin=0 对应 4s，每格 1s，aria-valuemax=6 对应 10s。

    ⚠️ 方向键偶发丢键（实测按 5 次只生效 3 次），所以按「读现值→补差值」闭环校准，
    最多 3 轮，最终以参数 chip 上的 '· Ns' 为准。
    """
    target = max(4, min(10, int(seconds)))
    for rnd in range(3):
        cur = parse_seconds(tab)
        if cur == target:
            log("  dola: 时长 %ss（第 %d 轮校准命中）" % (cur, rnd))
            return True
        js_click(tab, SEL_PARAMS)
        time.sleep(1.2)
        info = tab.eval("""(()=>{const s=document.querySelector('[role=slider]');
          if(!s)return 'NO_SLIDER';
          return JSON.stringify({max:+s.getAttribute('aria-valuemax'),
                                 now:+s.getAttribute('aria-valuenow')});})()""")
        if info == "NO_SLIDER":
            log("  dola: 时长滑块缺失")
            return False
        d = json.loads(info)
        # 页面没给现值时，用 chip 上的秒数反推档位
        now = d["now"] if cur is None else (cur - 4)
        delta = (target - 4) - now
        if delta:
            tab.eval("(()=>{const s=document.querySelector('[role=slider]');if(s)s.focus();return 1})()")
            key, code = ("ArrowRight", 39) if delta > 0 else ("ArrowLeft", 37)
            for _ in range(abs(delta)):
                tab.send("Input.dispatchKeyEvent", type="rawKeyDown", key=key, code=key,
                         windowsVirtualKeyCode=code)
                tab.send("Input.dispatchKeyEvent", type="keyUp", key=key, code=key,
                         windowsVirtualKeyCode=code)
                time.sleep(0.3)
        tab.send("Input.dispatchKeyEvent", type="keyDown", key="Escape", code="Escape", windowsVirtualKeyCode=27)
        tab.send("Input.dispatchKeyEvent", type="keyUp", key="Escape", code="Escape", windowsVirtualKeyCode=27)
        time.sleep(0.8)
    got = parse_seconds(tab)
    log("  dola: 时长 %ss（目标 %ss，未完全命中）" % (got, target))
    return got == target


def focus_editor(tab, tries=6, log=print):
    """真实鼠标点击输入区直到 activeElement 是 ProseMirror。
    ⚠️ 点击点用 [data-testid=chat_input_input] 左侧 40px；只点 viewport 常打空。"""
    RECT = """(()=>{const l=[document.querySelector(%s),document.querySelector(%s)].filter(Boolean);
      if(!l.length)return 'NO_RECT';
      const b=l[0].getBoundingClientRect();
      if(b.width<50||b.height<5)return 'BAD_RECT';
      return JSON.stringify({cx:Math.round(b.x+40),cy:Math.round(b.y+b.height/2)});})()""" % (
        json.dumps(SEL_INPUT), json.dumps(SEL_VIEWPORT))
    ACTIVE = """(()=>{const a=document.activeElement;
      return (a&&(a.className||'').toString().indexOf('ProseMirror')>=0)?'OK':'NO';})()"""
    for i in range(tries):
        r = tab.eval(RECT)
        if r in ("NO_RECT", "BAD_RECT"):
            log("  dola: focus[%d] %s" % (i, r))
            time.sleep(1.0)
            continue
        d = json.loads(r)
        click_at(tab, d["cx"], d["cy"])
        time.sleep(0.4)
        if tab.eval(ACTIVE) == "OK":
            return True
        tab.send("Input.dispatchMouseEvent", type="mousePressed", button="left", buttons=1,
                 clickCount=2, x=d["cx"], y=d["cy"])
        tab.send("Input.dispatchMouseEvent", type="mouseReleased", button="left", buttons=0,
                 clickCount=2, x=d["cx"], y=d["cy"])
        time.sleep(0.7)
        if tab.eval(ACTIVE) == "OK":
            return True
        log("  dola: focus[%d] 失败 pmVis=%s" % (i, tab.eval(
            "(()=>{const p=document.querySelector('%s');return p?getComputedStyle(p).visibility:'NO'})()" % SEL_EDITOR)))
        time.sleep(0.8)
    return False


def fill(tab, text, log=print):
    """真实点击 → 全选（清残留）→ Input.insertText。
    页面上的 .ProseMirror 数量恒为 1，不需要做可见性过滤；聚焦前 hidden 是正常态。"""
    if not focus_editor(tab, log=log):
        log("  dola: 填词失败（拿不到焦点）")
        return "NO_FOCUS"
    tab.eval("""(()=>{const e=document.querySelector('%s'); if(!e)return 0;
      const r=document.createRange(); r.selectNodeContents(e);
      const s=window.getSelection(); s.removeAllRanges(); s.addRange(r); e.focus(); return 1;})()""" % SEL_EDITOR)
    time.sleep(0.2)
    tab.send("Input.insertText", text=text)
    time.sleep(0.7)
    n = str(tab.eval("""(()=>{const e=document.querySelector('%s');
      return e?String((e.textContent||'').length):'NO';})()""" % SEL_EDITOR))
    log("  dola: 填入 %s 字" % n)
    return n


def send(tab, log=print):
    """发送按钮必须用真实鼠标坐标点击：合成 pointerdown 不会触发 React onClick。"""
    r = tab.eval("""(()=>{
      const b=[...document.querySelectorAll('button[aria-label="发送"]')].filter(x=>{
        const cs=getComputedStyle(x); const q=x.getBoundingClientRect();
        return cs.visibility!=='hidden' && cs.display!=='none' && q.width>10;}).pop();
      if(!b)return 'NO_BTN';
      const q=b.getBoundingClientRect();
      return JSON.stringify({cx:Math.round(q.x+q.width/2),cy:Math.round(q.y+q.height/2)});})()""")
    if r == "NO_BTN":
        log("  dola: 发送按钮缺失")
    else:
        d = json.loads(r)
        click_at(tab, d["cx"], d["cy"])
    time.sleep(1.6)
    left = str(tab.eval("""(()=>{const e=document.querySelector('%s');
      return e?String((e.textContent||'').length):'NO';})()""" % SEL_EDITOR))
    if left not in ("0", "NO"):
        log("  dola: 按钮未生效，改用 Enter")
        tab.eval("(()=>{document.querySelector('%s').focus();return 1})()" % SEL_EDITOR)
        tab.send("Input.dispatchKeyEvent", type="keyDown", key="Enter", code="Enter",
                 windowsVirtualKeyCode=13, nativeVirtualKeyCode=13, text="\r", unmodifiedText="\r")
        tab.send("Input.dispatchKeyEvent", type="keyUp", key="Enter", code="Enter",
                 windowsVirtualKeyCode=13, nativeVirtualKeyCode=13)
        time.sleep(1.5)
        left = str(tab.eval("""(()=>{const e=document.querySelector('%s');
          return e?String((e.textContent||'').length):'NO';})()""" % SEL_EDITOR))
    ok = left in ("0", "NO")
    log("  dola: 发送%s" % ("成功" if ok else "失败（输入框仍有内容）"))
    return ok


def set_model(tab, name, log=print):
    """切换视频模型（chip：`[data-input-engine-actionbar-control-key="video-model"]`）。

    ⚠️ 未实测：额度用尽期间无法验证切换后是否真的生效，语义按 dola 模型下拉实现。
    失败只告警不中断——页面默认模型也能出片。
    """
    if not name:
        return True
    js_click(tab, '[data-input-engine-actionbar-control-key="video-model"]')
    time.sleep(1.2)
    r = tab.eval("""(()=>{
      const items=[...document.querySelectorAll('[role=menuitem],[role=option],[role=menuitemradio],button')]
        .filter(x=>{const cs=getComputedStyle(x); const q=x.getBoundingClientRect();
          return cs.visibility!=='hidden' && q.width>60 && q.height>16;});
      const e=items.find(x=>(x.textContent||'').trim().indexOf(%s)===0);
      if(!e) return 'NO_ITEM';
      const q=e.getBoundingClientRect(), cx=q.x+q.width/2, cy=q.y+q.height/2;
      const mk=(t)=>new PointerEvent(t,{bubbles:true,cancelable:true,composed:true,pointerId:1,
        pointerType:'mouse',isPrimary:true,button:0,buttons:1,clientX:cx,clientY:cy});
      e.dispatchEvent(mk('pointerdown'));
      e.dispatchEvent(new MouseEvent('mousedown',{bubbles:true,cancelable:true,composed:true,button:0,buttons:1,view:window,clientX:cx,clientY:cy}));
      e.dispatchEvent(mk('pointerup'));
      e.dispatchEvent(new MouseEvent('mouseup',{bubbles:true,cancelable:true,composed:true,button:0,buttons:1,view:window,clientX:cx,clientY:cy}));
      e.dispatchEvent(new MouseEvent('click',{bubbles:true,cancelable:true,composed:true,button:0,buttons:1,view:window,clientX:cx,clientY:cy}));
      return 'CLICKED';})()""" % json.dumps(name))
    log("  dola: 模型 %s -> %s" % (name, r))
    time.sleep(0.8)
    return r == "CLICKED"


def videos(tab):
    raw = tab.eval("""JSON.stringify([...document.querySelectorAll('video')].map(v=>({
      s:(v.currentSrc||v.src||''), poster:(v.poster||''),
      w:v.videoWidth, h:v.videoHeight, ready:v.readyState})))""")
    try:
        return json.loads(raw)
    except Exception:
        return []


def wait_video(tab, before=None, timeout=600, interval=8, log=print):
    """等新视频出现。返回 {url, poster, w, h} 或 None。
    同时每轮回检额度提示——dola 额度用尽时不会报错，只是永远不出片。"""
    before = before or []
    old = {v["s"] for v in before}
    t0 = time.time()
    while time.time() - t0 < timeout:
        time.sleep(interval)
        vs = [v for v in videos(tab) if v["s"] not in old]
        ready = [v for v in vs if v["w"] > 0]
        log("  dola: %.0fs 新视频 %d（就绪 %d）" % (time.time() - t0, len(vs), len(ready)))
        if ready:
            return ready[0]
        if vs:
            return vs[0]
        if quota_exhausted(tab):
            log("  dola: ⚠️ 额度提示出现——账号免费额度已用尽")
            return None
    return None


def download_bytes(url, timeout=180):
    """把成片拉回内存（成片 src 多为 blob:/CDN 直链，CDN 走系统代理外网，需绕开才能通）。"""
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with OP.open(req, timeout=timeout) as r:
        return r.read()


# ───────────────────────── 主流程 ─────────────────────────
def goto_new_chat(tab, log=print):
    """🔴 媒体生成（视频生成/图片生成）的底栏只在**新会话**出现；
    已有会话里底栏换成了「云电脑/项目/技能」+ 模型 chip，没有视频生成入口。
    所以每轮都先回 /chat/ 拿干净的新会话。"""
    log("  dola: 切到新会话（/chat/）")
    tab.goto(BASE + "/chat/")
    for i in range(40):
        time.sleep(2)
        if tab.eval("String(document.querySelectorAll('[data-testid=chat_input_input]').length)") not in ("0", "None", ""):
            prepare(tab, log=log)  # 导航后 emulation/焦点会被重置，必须重设
            time.sleep(1.5)
            log("  dola: 新会话就绪 @%ds" % (i * 2))
            return True
    return False


def generate_video(prompt, ratio="9:16", duration=5, model="", timeout=600, log=print):
    """返回 [(video_bytes, "mp4")]，与 bridge 里其他 *_video_driver 保持一致。"""
    tab = tab_of()
    prepare(tab, log=log)
    log("  dola: URL %s" % tab.eval("location.href"))

    if chip(tab) in ("NONE", ""):
        if not goto_new_chat(tab, log=log):
            raise RuntimeError("dola：新会话加载失败（网络或登录态问题）")

    if not enter_video_mode(tab, log=log):
        raise RuntimeError("dola：进不了视频模式（页面可能未登录或结构改版）")
    if model:
        set_model(tab, model, log=log)
    set_ratio(tab, ratio, log=log)
    set_duration(tab, int(duration), log=log)
    log("  dola: 参数 %s" % params_chip(tab))

    n = fill(tab, prompt, log=log)
    if str(n) in ("0", "NO_FOCUS", "NO"):
        raise RuntimeError("dola：提示词填不进去（输入框拿不到焦点）")

    before = videos(tab)
    if not send(tab, log=log):
        raise RuntimeError("dola：消息发不出去（发送按钮未生效，输入框仍有内容）")

    # 额度用尽时 dola 不报错，只会在回复里说一句「免费额度用完了」，必须主动回检
    v = wait_video(tab, before, timeout=timeout, interval=8, log=log)
    if not v:
        state = message_failed(tab)
        replies = assistant_count(tab)
        log("  dola: 失败复核 —— 助手回复 %d 条，失败标记 %s" % (replies, state))
        if quota_exhausted(tab):
            raise RuntimeError(
                "dola：账号近 7 天免费额度已用尽（无充值入口），额度恢复前无法出片"
                "（2026-12-09 实测提示 2026-12-15 01:25 GMT+08:00 恢复）")
        if replies == 0 or state != "NONE":
            raise RuntimeError(
                "dola：消息发出但没有回复（助手气泡 0 条 / %s）——"
                "这是账号额度用尽的典型表现，2026-12-09 实测该账号免费额度已用尽，"
                "预计 2026-12-15 01:25 恢复" % state)
        raise RuntimeError("dola：等待成片超时（%ss）" % timeout)
    url = v.get("s") or ""
    if not url or url.startswith("blob:"):
        raise RuntimeError("dola：成片地址不可直接下载（%s）" % (url[:40] or "空"))
    data = download_bytes(url)
    if not data:
        raise RuntimeError("dola：成片是空文件")
    log("  dola: 成片 %.2f MB %sx%s" % (len(data) / 1048576.0, v.get("w"), v.get("h")))
    return [(data, "mp4")]


def main():
    prompt = sys.argv[1] if len(sys.argv) > 1 else "一只橘猫坐在窗台看雨，镜头缓慢推进，电影感浅景深"
    ratio = sys.argv[2] if len(sys.argv) > 2 else "9:16"
    sec = int(sys.argv[3]) if len(sys.argv) > 3 else 5
    try:
        outs = generate_video(prompt, ratio, sec)
        out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dola_test.mp4")
        with open(out, "wb") as f:
            f.write(outs[0][0])
        print("OK:", out, len(outs[0][0]), "bytes")
        return 0
    except Exception as ex:
        print("FAIL:", ex)
        return 1


if __name__ == "__main__":
    sys.exit(main())
