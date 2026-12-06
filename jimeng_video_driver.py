# -*- coding: utf-8 -*-
"""即梦视频生成驱动（jimeng.jianying.com，type=video）。

流程：新标签 → 拖拽首帧 → 填提示词 → 设比例/时长 → 发送 → 轮询出片 → 下载 mp4。

实测要点（2026-12-03）：
- 页面 URL 是 `/ai-tool/generate/?type=video`（图片页是 `?type=image`）。
- 首帧/尾帧**只能拖拽上传**：点格子不弹 `Page.fileChooserOpened`，
  `input[type=file]`（accept=""）塞进去 files 立刻归 0，和图片页同一个坑。
  拖拽目标 `.reference-group`（首帧格子，64×84）或它的父级。
- 提示词框是**标准 textarea**（`.prompt-textarea`），不是 tiptap；
  受控组件必须用原型 setter 赋值再派发 input 事件。
- 底部参数栏（1920 视口）：`视频生成`@697 | 模型@801 | `首尾帧`@976 |
  `比例 清晰度`@1052 | `时长`@1160 | 积分@1387 | 发送按钮@1420。
"""
import base64
import json
import time
import urllib.request

import quark_cdp as cdp

VIDEO_URL = "https://jimeng.jianying.com/ai-tool/generate/?type=video"
LOAD_TIMEOUT = 50
GEN_TIMEOUT = 900          # 视频比图片慢得多
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/152.0.0.0 Safari/537.36")

# 「你没有足够的积分进行此操作，请升级会员获得更多积分」是 2026-12-03 实测的
# 真实弹层原文（点了发送才弹，且会盖一层会员套餐弹窗），务必按整句匹配。
_QUOTA_HINTS = ("积分不足", "余额不足", "次数已用完", "今日额度已用完", "额度不足",
                "没有足够的积分", "升级会员获得更多积分")
_FAIL_HINTS = ("生成失败", "内容不合规", "审核未通过", "无法生成", "生成异常")
# ⚠️ 不要把这些当错误：即梦页面顶栏常驻「开通会员 / 限时折扣」广告，
# 以及侧栏「积分超市」，按关键词判错会 100% 误伤（2026-12-03 踩过）。


def _is_jimeng(t):
    return "jimeng.jianying.com" in (t.get("url") or "")


def _tab(log=print):
    """优先复用已开的视频页；没有就新开。返回 (tab, 是否自己开的)。

    ⚠️ 复用判定**不能**要求 textarea 立刻存在：页面刚打开时还没渲染，
    那样会误判成「没有可用标签」→ 每次调用都新开一个，
    实测攒出过 12 个同 URL 标签，互相抢焦点导致点击全部失效。
    """
    cands = [t for t in cdp.targets()
             if t.get("type") == "page" and "jimeng.jianying.com" in (t.get("url") or "")
             and "type=video" in (t.get("url") or "")]
    # 多余的标签一律关掉，只留一个
    for t in cands[1:]:
        try:
            cdp._http(cdp.port(), "/json/close/" + t["id"])
        except Exception:  # noqa: BLE001
            pass
    if cands:
        tab = cdp.Tab(cands[0]["webSocketDebuggerUrl"], timeout=30)
        try:
            tab.send("Page.bringToFront")
        except Exception:  # noqa: BLE001
            pass
        # ⚠️ 复用标签必须**重新导航**：上一轮生成后的页面停在结果卡片态，
        # 参考帧缩略图要 hover 才挂出删除按钮，`_clear_frames` 清不干净，
        # 表现是「参考帧 0/1 张」——新图没挂上、旧图还在（2026-12-03 踩过）。
        try:
            tab.send("Page.navigate", url=VIDEO_URL)
        except Exception:  # noqa: BLE001
            pass
        time.sleep(3)
        for _ in range(15):
            try:
                if tab.eval("(()=>!!document.querySelector('textarea'))()") == "true":
                    time.sleep(2)
                    return tab, False
            except Exception:  # noqa: BLE001
                pass
            time.sleep(1.5)
        log("  即梦视频：复用标签但编辑器未就绪，仍继续尝试")
        return tab, False

    t = cdp.new_tab(VIDEO_URL)
    tab = cdp.Tab(t["webSocketDebuggerUrl"], timeout=30)
    log("  即梦视频：新开标签页")
    for _ in range(int(LOAD_TIMEOUT / 2)):
        time.sleep(2)
        try:
            if tab.eval("(()=>!!document.querySelector('textarea'))()") == "true":
                break
        except Exception:  # noqa: BLE001
            pass
    time.sleep(3)
    return tab, True


def _body(tab):
    try:
        return tab.eval("(()=>document.body.innerText||'')()")
    except Exception:  # noqa: BLE001
        return ""


def _err(tab):
    """识别页面上的额度/失败提示。"""
    txt = _body(tab)
    for h in _QUOTA_HINTS:
        if h in txt:
            return "额度不足：%s" % h
    for h in _FAIL_HINTS:
        if h in txt:
            return "生成失败：%s" % h
    return ""


def _file_js(paths):
    """把多个本地图塞进同一个 DataTransfer 并拖到参考图容器（首帧/尾帧）。"""
    payload = []
    for i, p in enumerate(paths):
        ext = "png" if str(p).lower().endswith(".png") else "jpg"
        payload.append({
            "b64": base64.b64encode(open(p, "rb").read()).decode("ascii"),
            "name": "frame%d.%s" % (i + 1, ext),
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
      const g=document.querySelector('[class*=reference-group]');
      if(!g) return 'NO_GROUP';
      const hosts=[g,g.parentElement,g.parentElement&&g.parentElement.parentElement].filter(Boolean);
      let n=0;
      for(const z of hosts){
        for(const type of ['dragenter','dragover','drop']){
          z.dispatchEvent(new DragEvent(type,{bubbles:true,cancelable:true,dataTransfer:dt}));
          n++;
        }
      }
      return 'DROPPED'+n;
    })()
    """.replace("__FILES__", json.dumps(payload))


def _frame_count(tab):
    try:
        return int(tab.eval(
            "(()=>{const g=document.querySelector('[class*=reference-group]');"
            "return String(g?g.querySelectorAll('img').length:-1)})()"))
    except Exception:  # noqa: BLE001
        return -1


def _clear_frames(tab, log=print):
    """清掉已挂的帧（每次生成前必须干净，否则会继承上一轮的图）。"""
    n = _frame_count(tab)
    if n <= 0:
        return 0
    for _ in range(n):
        removed = tab.eval(r"""(()=>{
          const g=document.querySelector('[class*=reference-group]');
          if(!g) return 'NO_GROUP';
          const btn=[...g.querySelectorAll('*')].find(e=>{
            const c=(e.className||'').toString()+' '+(e.getAttribute('aria-label')||'');
            const r=e.getBoundingClientRect();
            return r.width>0&&r.width<32&&r.height<32&&/close|remove|delete|del/i.test(c);
          });
          if(btn){ btn.click(); return 'OK'; }
          return 'NO_BTN';
        })()""")
        if removed != "OK":
            break
        time.sleep(1.2)
    left = _frame_count(tab)
    if left > 0:
        log("  即梦视频：参考图残留 %d 张" % left)
    return left


def _upload_frames(tab, paths, log=print):
    """拖拽上传首帧（paths[0]）与尾帧（paths[1]）。返回成功张数。"""
    paths = [str(p) for p in (paths or []) if p][:2]
    if not paths:
        return 0
    before = _frame_count(tab)
    tab.eval(_file_js(paths))
    want = len(paths)
    got = before
    for _ in range(20):
        time.sleep(1.5)
        got = _frame_count(tab)
        if got - before >= want:
            break
    ok = max(0, got - before)
    log("  即梦视频：参考帧 %d/%d 张（当前 %d）" % (ok, want, got))
    return ok


def _fill(tab, prompt):
    """受控 textarea 赋值。"""
    tab.eval(
        "(()=>{const t=document.querySelector('textarea.prompt-textarea')"
        "||document.querySelector('textarea');if(!t)return 'NO_TA';"
        "t.focus();const set=Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype,'value').set;"
        "set.call(t," + json.dumps(prompt, ensure_ascii=False) + ");"
        "t.dispatchEvent(new Event('input',{bubbles:true}));"
        "return 'FILLED'})()")
    time.sleep(1)


def _click_by_text(tab, text, max_y=2000):
    """按精确文案点一个可见元素，返回是否点到。"""
    r = tab.eval(r"""(()=>{
      const tgt=%s;
      const els=[...document.querySelectorAll('button,div,span,[role=button]')].filter(e=>{
        const t=(e.innerText||'').trim().replace(/\s+/g,' ');
        if(t!==tgt) return false;
        const r=e.getBoundingClientRect();
        return e.offsetParent!==null && r.width>0 && r.width<400 && r.height<60 && r.top<%d;
      });
      if(!els.length) return 'NOT_FOUND';
      els.sort((a,b)=>a.children.length-b.children.length);
      const b=els[0]; const r=b.getBoundingClientRect();
      return JSON.stringify({x:r.x+r.width/2, y:r.y+r.height/2});
    })()""" % (json.dumps(text, ensure_ascii=False), max_y))
    if r == "NOT_FOUND":
        return False
    d = json.loads(r)
    _click_xy(tab, d["x"], d["y"])
    return True


_TRIGGER_JS = r"""(()=>{
  const el=[...document.querySelectorAll('div,span,button')].find(e=>{
    const t=(e.innerText||'').trim().replace(/\s+/g,' ');
    const b=e.getBoundingClientRect();
    return e.offsetParent!==null && b.top>innerHeight*0.78
           && /^(\d+:\d+|自动匹配)\s*\d*P?$/.test(t)
           && b.width<140 && b.height<44;
  });
  if(!el) return 'NONE';
  const b=el.getBoundingClientRect();
  return JSON.stringify({t:(el.innerText||'').trim().replace(/\s+/g,' '),
    x:b.x+b.width/2, y:b.y+b.height/2});
})()"""

_DUR_TRIGGER_JS = r"""(()=>{
  const el=[...document.querySelectorAll('div,span,button')].find(e=>{
    const t=(e.innerText||'').trim().replace(/\s+/g,' ');
    const b=e.getBoundingClientRect();
    return e.offsetParent!==null && b.top>innerHeight*0.78
           && /^\d+\s*s$/.test(t) && b.width<80 && b.height<44;
  });
  if(!el) return 'NONE';
  const b=el.getBoundingClientRect();
  return JSON.stringify({t:(el.innerText||'').trim(), x:b.x+b.width/2, y:b.y+b.height/2});
})()"""


def _click_xy(tab, x, y, wait=1.2):
    for tp in ("mouseMoved", "mousePressed", "mouseReleased"):
        kw = {"type": tp, "x": x, "y": y}
        if tp != "mouseMoved":
            kw.update(button="left", clickCount=1)
        tab.send("Input.dispatchMouseEvent", **kw)
        time.sleep(0.12)
    time.sleep(wait)


def _pick_option(tab, pattern, tries=6):
    """等弹出面板里出现匹配 pattern 的选项并点击，返回选项文案或空串。"""
    for _ in range(tries):
        time.sleep(0.9)
        opts = json.loads(tab.eval(r"""(()=>{
          const re=new RegExp(%s);
          const out=[];
          for(const x of document.querySelectorAll('div,span,li,[role=option]')){
            if(x.offsetParent===null) continue;
            const t=(x.innerText||'').trim().replace(/\s+/g,' ');
            if(!t||t.length>14||!re.test(t)) continue;
            const b=x.getBoundingClientRect();
            if(b.width<14||b.width>200||b.height<12||b.height>52) continue;
            if(b.top<innerHeight*0.30) continue;
            out.push({t:t, x:Math.round(b.x+b.width/2), y:Math.round(b.y+b.height/2),
                      w:Math.round(b.width)});
          }
          return JSON.stringify(out);
        })()""" % json.dumps(pattern)))
        if opts:
            opts.sort(key=lambda o: o["w"])
            _click_xy(tab, opts[0]["x"], opts[0]["y"], wait=1.0)
            return opts[0]["t"]
    return ""


def _panel_open(tab):
    """比例/分辨率面板是否已弹出（面板标题「画面比例」）。"""
    try:
        return tab.eval(
            "(()=>{const t=document.body.innerText;"
            "return String(t.includes('画面比例')||t.includes('分辨率'))})()") == "true"
    except Exception:  # noqa: BLE001
        return False


def _set_ratio(tab, ratio):
    """设画面比例：点开「比例 分辨率」合并面板，选目标比例。

    面板结构（2026-12-03 实测）：标题「画面比例」下一排
    `2:1 / 16:9 / 4:3 / 1:1 / 3:4 / 9:16`，再下面「分辨率」`720P / 1080P+`。
    """
    if not ratio:
        return "SKIP"
    r = tab.eval(_TRIGGER_JS)
    if r == "NONE":
        return "NO_TRIGGER"
    d = json.loads(r)
    if ratio in d["t"].replace(" ", ""):
        return "ALREADY(%s)" % d["t"].replace("\n", " ")
    # 点开面板（点一次没开就再点一次）
    for attempt in range(2):
        _click_xy(tab, d["x"], d["y"], wait=1.5)
        if _panel_open(tab):
            break
    if not _panel_open(tab):
        return "NO_PANEL"
    got = _pick_option(tab, r"^%s$" % ratio.replace(":", "\\s*:\\s*"))
    if not got:
        for tp in ("keyDown", "keyUp"):
            tab.send("Input.dispatchKeyEvent", type=tp, key="Escape", code="Escape",
                     windowsVirtualKeyCode=27)
        return "NO_OPTION"
    time.sleep(0.8)
    cur = json.loads(tab.eval(_TRIGGER_JS))["t"].replace("\n", " ")
    return "OK(%s)" % cur


def _set_duration(tab, seconds):
    """设时长：点开时长下拉，选 Ns。"""
    if not seconds:
        return "SKIP"
    r = tab.eval(_DUR_TRIGGER_JS)
    if r == "NONE":
        return "NO_TRIGGER"
    d = json.loads(r)
    cur = d["t"].replace(" ", "")
    if cur == "%ds" % int(seconds):
        return "ALREADY(%s)" % cur
    _click_xy(tab, d["x"], d["y"], wait=1.5)
    got = _pick_option(tab, r"^%d\s*s$" % int(seconds))
    if not got:
        tab.send("Input.dispatchKeyEvent", type="keyDown", key="Escape", code="Escape",
                 windowsVirtualKeyCode=27)
        tab.send("Input.dispatchKeyEvent", type="keyUp", key="Escape", code="Escape",
                 windowsVirtualKeyCode=27)
        return "NO_OPTION"
    return "OK(%s)" % got


def _send(tab):
    """点发送按钮。

    ⚠️ 三条实测结论（2026-12-03，都踩过）：
    1. 发送按钮是 `button[aria-label="生成"]`（32×32，输入区右下）。按「最右边的
       无文字按钮」找会点到**客服中心**，点了没反应、积分不扣。
    2. 它的 `getBoundingClientRect()` **会随输入框高度抖动**（实测同一次会话里
       y 在 710 / 774 之间跳，差 64px），按坐标真实点击经常打空。
    3. ✅ 唯一稳定方式是 **JS click + userGesture**：`b.click()` 立刻进
       「排队中… 生成中…」状态。
    """
    r = tab.send("Runtime.evaluate", userGesture=True, expression=r"""(()=>{
      const b=document.querySelector('button[aria-label="生成"]');
      if(!b) return 'NO_BTN';
      if(b.disabled) return 'DISABLED';
      b.click();
      return 'SENT';
    })()""")
    val = (r.get("result") or {}).get("value") or ""
    time.sleep(2.5)
    return val or "NO_BTN"


def _video_srcs(tab):
    """已成片的视频地址。

    ⚠️ 必须按域名筛：首页那 3 张模板卡也是 `<video>`，src 在
    `lf3-lv-buz.vlabstatic.com`（静态站），点「生成」后 6 秒就能读到它们，
    会被误判成「出片」并下回一段模板预览片（2026-12-03 实测）。
    真正的成片在 `*.vlabvod.com`（点播域），且要等它加载出 duration。
    """
    try:
        raw = tab.eval(
            "JSON.stringify([...document.querySelectorAll('video')]"
            ".filter(v=>(v.duration||0)>0)"
            ".map(v=>v.currentSrc||v.src||'')"
            ".filter(s=>s && !s.startsWith('blob:') && s.indexOf('vlabstatic')<0))")
        return json.loads(raw or "[]")
    except Exception:  # noqa: BLE001
        return []


def _all_videos(tab):
    try:
        return int(tab.eval("(()=>String(document.querySelectorAll('video').length))()"))
    except Exception:  # noqa: BLE001
        return 0


def download(url, referer="https://jimeng.jianying.com/"):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": referer})
    with urllib.request.urlopen(req, timeout=240) as r:
        return r.read()


def generate_video(prompt, refs=None, duration=5, ratio="9:16", resolution="720P",
                   timeout=GEN_TIMEOUT, log=print):
    """生成一条视频，返回 [(数据bytes, 文件后缀)]。

    分镜场景通常是「首帧图 → 视频」，refs 传 1 张即首帧；
    传 2 张则 首帧+尾帧（页面模式会自动变成「首尾帧」）。
    """
    tab, own = _tab(log)
    try:
        if not own:
            log("  即梦视频：复用已有视频页")
        _clear_frames(tab, log)
        if refs:
            ok = _upload_frames(tab, refs, log)
            if not ok:
                raise RuntimeError("即梦视频：参考帧拖拽未生效")
        else:
            log("  即梦视频：纯文生视频")
        _fill(tab, prompt)
        if ratio:
            log("  即梦视频：比例 %s -> %s" % (ratio, _set_ratio(tab, ratio)))
        if duration:
            log("  即梦视频：时长 %ss -> %s" % (duration, _set_duration(tab, duration)))
        before_srcs = set(_video_srcs(tab))
        r = _send(tab)
        log("  即梦视频：发送 %s（提交前已有成片 %d 条）" % (r, len(before_srcs)))
        if r != "SENT":
            raise RuntimeError("即梦视频：发送按钮不可用")

        t0 = time.time()
        err_streak = 0
        while time.time() - t0 < timeout:
            time.sleep(6)
            e = _err(tab)
            if e:
                err_streak += 1
                if err_streak >= 3:
                    raise RuntimeError("即梦视频：" + e)
            # 出片判据（两道闸，缺一不可）：
            # 1) 页面**不能**还在「排队中/生成中」——这一条挡住了「首页 feed 懒加载
            #    出新的 vlabvod 预览片」被误判成成片（2026-12-03 二度踩坑：
            #    vlabstatic 只是其中一部分，feed 里的预览也在 vlabvod 域）。
            # 2) 出现提交前快照里没有的 src。
            body_now = _body(tab)
            if "生成中" in body_now or "排队中" in body_now:
                continue
            srcs = [s for s in _video_srcs(tab) if s not in before_srcs]
            if srcs:
                log("  即梦视频：出片（%.0fs）" % (time.time() - t0))
                url = srcs[-1]
                log("  即梦视频：拿到地址 %s…" % url[:60])
                data = download(url)
                log("  即梦视频：下载 %.2f MB" % (len(data) / 1048576.0))
                return [(data, "mp4")]
        raise RuntimeError("即梦视频：等待出片超时 %ds" % timeout)
    finally:
        if own:
            try:
                tab.close()
            except Exception:  # noqa: BLE001
                pass


def ready():
    try:
        tab, own = _tab()
        ok = tab.eval("(()=>!!document.querySelector('textarea'))()") == "true"
        logged = "登录" not in _body(tab)[:300]
        if own:
            tab.close()
        return {"cdp": True, "tab": True, "logged_in": bool(ok and logged)}
    except Exception as e:  # noqa: BLE001
        return {"cdp": False, "tab": False, "logged_in": False, "error": str(e)}


if __name__ == "__main__":
    print(json.dumps(ready(), ensure_ascii=False))
