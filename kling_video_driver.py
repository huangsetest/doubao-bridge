# -*- coding: utf-8 -*-
"""可灵（klingai.com/app）视频生成驱动。

流程：找已登录标签 → 直塞参考图 → 填提示词 → 设比例/时长 → 点生成 → 轮询出片 → 下载。

实测要点（2026-12-07）：
- URL：`https://klingai.com/app/`，夸克 9333 已登录。
- 参考图入口：`input[type=file][accept*='.jpg']`（Element UI `el-upload__input`），
  `DOM.setFileInputFiles(nodeId=...)` 直塞成功，页面立刻出现「图片1」+ 缩略图。
- 提示词：`div[contenteditable=true]`，`Input.insertText` 可填。
- 参数条：点「720p · 5s · 16:9 · 1」开面板；里面有分辨率（720p 免费 / 1080p+4K VIP）、
  动态范围、时长 3~30s（3/5/10/15/20/25/30）、比例、数量（1 免费，其余 VIP）。
  ⚠️ 参数面板打开时会挡住生成按钮 —— 必须点页面空白处关掉再点生成。
- 生成按钮：`<button>` 里文字形如 `30\n生成` / `50\n生成`，数字是本次灵感值消耗。
  3s=30、5s=50（720p）。JS `.click()` 未验证；实测 `Input.dispatchMouseEvent` 真坐标有效。
- 额度不足：点生成后弹「本次生成灵感值不足，请购买会员或充值灵感值」，**不扣积分**。
  这是额度问题，单独报出去便于上层降级。
- 账户 API：`/api/account/pointAndTicket?__NS_hxfalcon=...` 带签名，
  页面内 fetch 可拿到 points/tickets（total 曾显示 1000 但 UI 显示 10，以 UI 为准）。

⚠️ 未验证：出片后的视频抓取（余额不够，没跑到出片那一步）。
   驱动按可灵创作列表的 `video[src]` / `.mp4` 链接做兜底，首次真跑要盯日志。
"""
import json
import os
import time
import urllib.request

import quark_cdp as cdp

APP_URL = "https://klingai.com/app/"
LOAD_TIMEOUT = 50
GEN_TIMEOUT = 900
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/144.0.0.0 Safari/537.36")

_QUOTA_HINTS = ("灵感值不足", "余额不足", "积分不足", "请购买会员", "请充值",
                "开通会员", "剩余次数不足")
_FAIL_HINTS = ("生成失败", "内容不合规", "审核未通过", "无法生成", "生成异常", "服务开小差")

_EDITOR = "div[contenteditable=true]"


def _tab(log=print):
    """复用已登录的可灵标签；没有就新建一个。"""
    cands = [t for t in cdp.targets()
             if t.get("type") == "page" and "klingai.com" in (t.get("url") or "")]
    # 可灵的标签页会乱跳到 /app/creations/grid、/app/user-profile 等，
    # 那些页面没有上传框。统一导航到生成页，不管原来在哪个子页。
    t = cands[0] if cands else None
    if not t:
        t = cdp.new_tab(APP_URL)
    tab = cdp.Tab(t["webSocketDebuggerUrl"], timeout=30)
    try:
        cur = tab.eval("location.href") or ""
    except Exception:  # noqa: BLE001
        cur = ""
    if not cur.rstrip("/").endswith("klingai.com/app"):
        log("  可灵：导航到生成页（原 %s）" % (cur or "空白")[:60])
        tab.send("Page.navigate", url=APP_URL)
    return tab, not bool(cands)


def _close_popups(tab, log):
    """关掉「我知道了」/会员弹窗，避免挡住输入区。"""
    try:
        r = tab.eval(r"""(()=>{
          const c=[...document.querySelectorAll('button,div,span')].filter(e=>{
            const t=(e.innerText||'').trim();
            return (t==='我知道了'||t==='关闭'||t==='×') && e.offsetParent!==null;
          });
          if(!c.length) return 0;
          c[0].click(); return 1;
        })()""")
        if r:
            log("  可灵：关掉弹窗")
            time.sleep(0.8)
    except Exception:  # noqa: BLE001
        pass


def _close_param_panel(tab):
    """点页面空白处收起参数面板（它盖住生成按钮）。"""
    try:
        tab.eval("(()=>{document.body.click();return 1;})()")
    except Exception:  # noqa: BLE001
        pass
    time.sleep(0.4)


def _attach_refs(tab, refs, log):
    """直塞参考图到 el-upload__input。成功返回张数。"""
    if not refs:
        return 0
    tab.send("DOM.enable")
    ok = 0
    for p in refs[:1]:  # 可灵免费档一次一张参考图
        try:
            doc = tab.send("DOM.getDocument", depth=-1, pierce=True)
            node = tab.send("DOM.querySelector", nodeId=doc["root"]["nodeId"],
                            selector="input[type=file][accept*='.jpg']")
            nid = (node or {}).get("nodeId")
            if not nid:
                log("  可灵：找不到图片上传 input")
                continue
            tab.send("DOM.setFileInputFiles", files=[str(p)], nodeId=nid)
            log("  可灵：参考图已塞入 %s" % os.path.basename(str(p)))
            ok += 1
            time.sleep(2.0)
        except Exception as e:  # noqa: BLE001
            log("  可灵：参考图上传失败 %s" % e)
    # 验证：页面出现「图片N」或缩略图（上传是异步的，最多等 12 秒）
    for _ in range(6):
        try:
            txt = tab.eval("document.body.innerText") or ""
            has = "图片1" in txt
            if has:
                log("  可灵：参考区 图片1（成功）")
                return ok
        except Exception:  # noqa: BLE001
            pass
        time.sleep(2)
    log("  可灵：参考区未出现「图片1」，按已塞入处理")
    return ok


def _fill(tab, prompt, log):
    """填 contenteditable 提示词。"""
    try:
        r = tab.eval(r"""(()=>{
          const e=document.querySelector(%s);
          if(!e) return 'no-editor';
          e.focus(); return 'ok';
        })()""" % json.dumps(_EDITOR))
        if r != "ok":
            return False
        time.sleep(0.3)
        tab.send("Input.insertText", text=prompt)
        time.sleep(0.6)
        got = (tab.eval("document.querySelector(%s).innerText" % json.dumps(_EDITOR)) or "").strip()
        log("  可灵：填词 %s len=%d" % ("ok" if got else "空", len(got)))
        return bool(got)
    except Exception as e:  # noqa: BLE001
        log("  可灵：填词异常 %s" % e)
        return False


def _click_text(tab, text, log):
    """按可见文字找元素并用真实鼠标点（JS click 在部分 React 控件无效）。"""
    try:
        r = tab.eval(r"""(()=>{
          const want=%s;
          const c=[...document.querySelectorAll('div,span,button')].filter(e=>{
            const t=(e.innerText||'').trim();
            return (t===want || (t.includes(want) && t.length<want.length+12))
                   && e.offsetParent!==null;
          });
          if(!c.length) return 'null';
          c.sort((a,b)=>(a.innerText||'').length-(b.innerText||'').length);
          const q=c[0].getBoundingClientRect();
          return JSON.stringify({x:Math.round(q.x+q.width/2),y:Math.round(q.y+q.height/2),
                                 w:Math.round(q.width),h:Math.round(q.height)});
        })()""" % json.dumps(text))
        if r == "null":
            return False
        d = json.loads(r)
        for typ in ("mouseMoved", "mousePressed", "mouseReleased"):
            tab.send("Input.dispatchMouseEvent", type=typ, x=d["x"], y=d["y"],
                     button="left" if typ != "mouseMoved" else "none",
                     buttons=1 if typ != "mouseMoved" else 0,
                     clickCount=1 if typ != "mouseMoved" else 0)
            time.sleep(0.12)
        return True
    except Exception as e:  # noqa: BLE001
        log("  可灵：点击「%s」失败 %s" % (text, e))
        return False


def _set_params(tab, ratio, duration, log):
    """开参数面板，设比例和时长；设完必须关面板。"""
    try:
        pill = tab.eval(r"""(()=>{
          const c=[...document.querySelectorAll('div,span,button')].filter(e=>{
            const t=(e.innerText||'').trim();
            return /\d+p\s*·\s*\d+s/.test(t) && e.offsetParent!==null && t.length<40;
          });
          if(!c.length) return 'null';
          c.sort((a,b)=>(a.innerText||'').length-(b.innerText||'').length);
          const q=c[0].getBoundingClientRect();
          return JSON.stringify({x:Math.round(q.x+q.width/2),y:Math.round(q.y+q.height/2),
                                 t:c[0].innerText.trim()});
        })()""")
        if pill == "null":
            log("  可灵：找不到参数条，跳过设置")
            return
        p = json.loads(pill)
        log("  可灵：当前参数 %s（请求 %s / %ss）" % (p["t"], ratio, duration))
        for typ in ("mousePressed", "mouseReleased"):
            tab.send("Input.dispatchMouseEvent", type=typ, x=p["x"], y=p["y"],
                     button="left", clickCount=1)
            time.sleep(0.15)
        time.sleep(1.2)

        if ratio:
            _click_text(tab, ratio, log)
            time.sleep(0.7)
        if int(duration or 5) in (3, 5, 10, 15, 20, 25, 30):
            _click_text(tab, str(int(duration)), log)
            time.sleep(0.7)
        now = tab.eval(r"""(()=>{
          const c=[...document.querySelectorAll('div,span,button')].filter(e=>{
            const t=(e.innerText||'').trim();
            return /\d+p\s*·\s*\d+s/.test(t) && t.length<40;
          });
          return c.length?c[0].innerText.trim():'?';
        })()""") or "?"
        log("  可灵：设参数后 %s" % now)
    except Exception as e:  # noqa: BLE001
        log("  可灵：设参数异常 %s" % e)
    finally:
        _close_param_panel(tab)


def _send(tab, log):
    """点生成；返回 (状态, 消耗数)。"""
    _close_param_panel(tab)
    try:
        r = tab.eval(r"""(()=>{
          const c=[...document.querySelectorAll('button')].filter(e=>{
            const t=(e.innerText||'').trim();
            return /生成/.test(t) && /^\s*\d+\s*生成\s*$/.test(t) && e.offsetParent!==null;
          });
          if(!c.length) return 'null';
          const e=c[0], q=e.getBoundingClientRect();
          return JSON.stringify({x:Math.round(q.x+q.width/2),y:Math.round(q.y+q.height/2),
                                 t:e.innerText.trim(),
                                 cost:parseInt((e.innerText||'').trim(),10)||0});
        })()""")
        if r == "null":
            return "NO_BTN", 0
        d = json.loads(r)
        for typ in ("mousePressed", "mouseReleased"):
            tab.send("Input.dispatchMouseEvent", type=typ, x=d["x"], y=d["y"],
                     button="left", clickCount=1)
            time.sleep(0.15)
        log("  可灵：已点生成（本次消耗 %d 灵感值）" % d["cost"])
        return "SENT", d["cost"]
    except Exception as e:  # noqa: BLE001
        log("  可灵：点生成异常 %s" % e)
        return "ERR", 0


def _err(tab):
    """页面是否出现额度/失败提示（只认当前弹窗，别读历史记录）。"""
    try:
        r = tab.eval(r"""(()=>{
          const es=[...document.querySelectorAll('[class*=modal],[class*=dialog],[class*=toast],'
                  +'[class*=message],[role=alert]')].filter(e=>e.offsetParent!==null);
          const t=es.map(e=>e.innerText||'').join(' ');
          return t.slice(0,300);
        })()""") or ""
        for h in _QUOTA_HINTS:
            if h in r:
                return "额度不足：%s" % h
        for h in _FAIL_HINTS:
            if h in r:
                return "生成失败：%s" % h
    except Exception:  # noqa: BLE001
        pass
    return ""


def _video_urls(tab):
    """抓创作列表里的视频地址（含 <video src> 和 .mp4 链接）。"""
    try:
        r = tab.eval(r"""(()=>{
          const out=[];
          for(const v of document.querySelectorAll('video')){
            const s=v.getAttribute('src')||v.querySelector('source')?.getAttribute('src')||'';
            if(s.startsWith('http')) out.push(s);
          }
          for(const a of document.querySelectorAll('a[href]')){
            const h=a.getAttribute('href')||'';
            if(/\.mp4(\?|$)/i.test(h)) out.push(new URL(h,location.href).href);
          }
          return JSON.stringify([...new Set(out)].slice(-8));
        })()""")
        return json.loads(r) if r else []
    except Exception:  # noqa: BLE001
        return []


def download(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA,
                                               "Referer": "https://klingai.com/"})
    with urllib.request.urlopen(req, timeout=180) as r:
        return r.read()


def generate_video(prompt, refs=None, duration=5, ratio="9:16", resolution="720P",
                   timeout=GEN_TIMEOUT, log=print):
    """生成一条视频，返回 [(bytes, 'mp4')]。"""
    refs = [str(p) for p in (refs or []) if p]
    tab, own = _tab(log)
    try:
        log("  可灵：等待生成页编辑器…")
        for _ in range(LOAD_TIMEOUT // 2):
            time.sleep(2)
            try:
                if tab.eval("!!document.querySelector(%s)" % json.dumps(_EDITOR)):
                    break
            except Exception:  # noqa: BLE001
                pass
        else:
            raise RuntimeError("可灵：生成页加载超时/未登录")
        _close_popups(tab, log)
        if refs:
            n = _attach_refs(tab, refs, log)
            if not n:
                raise RuntimeError("可灵：参考图挂载失败")
        if not _fill(tab, prompt, log):
            raise RuntimeError("可灵：提示词没填进去")
        _set_params(tab, ratio, duration, log)

        before = set(_video_urls(tab))
        status, cost = _send(tab, log)
        if status == "NO_BTN":
            raise RuntimeError("可灵：找不到生成按钮")
        if status != "SENT":
            raise RuntimeError("可灵：点生成失败(%s)" % status)

        t0 = time.time()
        while time.time() - t0 < timeout:
            time.sleep(6)
            e = _err(tab)
            if e:
                raise RuntimeError("可灵：" + e)
            new = [u for u in _video_urls(tab) if u not in before]
            if new:
                log("  可灵：出片（%.0fs）" % (time.time() - t0))
                data = download(new[-1])
                log("  可灵：下载 %.2f MB" % (len(data) / 1048576.0))
                return [(data, "mp4")]
        raise RuntimeError("可灵：等待出片超时 %ds" % timeout)
    finally:
        try:
            if own:
                tab.close()
        except Exception:  # noqa: BLE001
            pass


def ready():
    try:
        tab, _ = _tab()
        ok = bool(tab.eval("!!document.querySelector(%s)" % json.dumps(_EDITOR)))
        txt = tab.eval("document.body.innerText") or ""
        bal = ""
        m = txt.replace("\n", " ").split("资产 ")
        if len(m) > 1:
            bal = m[1][:12]
        return {"cdp": True, "tab": ok, "balance": bal}
    except Exception as e:  # noqa: BLE001
        return {"cdp": False, "error": str(e)}
