# -*- coding: utf-8 -*-
"""千问视频驱动（create.qianwen.com 的「视频生成」tab）。

流程：新标签 → 填 tiptap → 设比例/时长 → 点「立即生成」→ 轮询出片 → 下载 mp4。

实测要点（2026-12-03）：
- 页面 URL：`https://create.qianwen.com/r/ai-studio-pc/main/gen?tab=video`
- 输入框是 **tiptap/ProseMirror**（`.tiptap.ProseMirror`，316×70）；
  `document.execCommand('insertText')` 可以填入（豆包那套 paste 反而多余）。
- 「立即生成」不是 `<button>`，是 `div[class*=buttonWrapper]` 里的 `div[class*=zutton]`，
  空输入时带 `disabled--PF3As`。**JS `.click()` 不触发**，必须用
  `Input.dispatchMouseEvent` 打真实坐标（mouseMoved → mousePressed → mouseReleased）。
- 参数栏是一颗 pill：`720P · 16:9 · 5s ·`，点它开面板改比例/时长/清晰度。
- 模型在左上卡片（356×58，中心约 263,142），可选
  `Wan 3.0 Prime / Wan 3.0 / HappyHorse 1.1 / Seedance 2.5 / Seedance 2.5 Flash`。
- ⚠️ 额度不足的表现：点生成后弹出**会员购买窗**（含「会员权益不能叠加生效」
  「立即购买」「非会员」字样），一次 HappyHorse 1.1 720P 5s 约扣 30 积分。
  这不是「生成失败」，要单独报成额度问题，便于上层降级到别的渠道。
- 参考图入口「上传参考内容」是 356×129 的大方块。点 trigger 弹菜单
  （本地上传 / 资产库）。**本地上传已打通**（2026-12-06 实测，中文路径也 OK）：
  Page.setInterceptFileChooserDialog → 点「本地上传」→ Page.fileChooserOpened
  拿 backendNodeId → DOM.setFileInputFiles，参考图区立刻变「图片1」。
  ⚠️ 之前判定「React 清空 files」是误判，真因是 bridge 进程没重启、跑的还是旧代码。
"""
import base64
import json
import os
import time
import urllib.request

import quark_cdp as cdp

VIDEO_URL = "https://create.qianwen.com/r/ai-studio-pc/main/gen?tab=video"
LOAD_TIMEOUT = 50
GEN_TIMEOUT = 900
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/152.0.0.0 Safari/537.36")

_QUOTA_HINTS = ("积分不足", "余额不足", "没有足够的积分", "开通会员", "会员权益不能叠加生效",
                "非会员", "额度已用完")
_FAIL_HINTS = ("生成失败", "内容不合规", "审核未通过", "无法生成", "生成异常")
_MEMBER_MODAL = ("会员权益不能叠加生效", "立即购买")

_EDITOR = ".tiptap.ProseMirror"

# 实测单价（2026-12-06，720P/5s）。按便宜到贵排序用，别乱改。
_MODEL_COST = {
    "HappyHorse 1.1": 30,
    "Wan 3.0 Prime": 45,
    "Wan 3.0": 45,
    "Seedance 2.5 Flash": 85,
    "Seedance 2.5": 125,
}


def _tab(log=print):
    """复用千问视频页标签（多余的一律关掉，避免抢焦点）。"""
    cands = [t for t in cdp.targets()
             if t.get("type") == "page" and "create.qianwen.com" in (t.get("url") or "")]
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
        # 复用前重新导航：上一轮可能停在会员弹窗/结果态，直接清空更稳
        try:
            tab.send("Page.navigate", url=VIDEO_URL)
        except Exception:  # noqa: BLE001
            pass
        time.sleep(3)
        for _ in range(15):
            try:
                if tab.eval("(()=>!!document.querySelector('%s'))()" % _EDITOR) == "true":
                    time.sleep(2)
                    return tab, False
            except Exception:  # noqa: BLE001
                pass
            time.sleep(1.5)
        log("  千问视频：复用标签但编辑器未就绪，仍继续尝试")
        return tab, False

    t = cdp.new_tab(VIDEO_URL)
    tab = cdp.Tab(t["webSocketDebuggerUrl"], timeout=30)
    log("  千问视频：新开标签页")
    for _ in range(int(LOAD_TIMEOUT / 2)):
        time.sleep(2)
        try:
            if tab.eval("(()=>!!document.querySelector('%s'))()" % _EDITOR) == "true":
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


def _error_counts(tab):
    """当前页面上各类报错文案的出现次数（text -> count）。

    ⚠️ 必须用「计数」而不是「是否存在」：右侧历史面板里常年躺着旧的
    「生成失败，请稍后重试」，只看存在与否会把历史误判成当前失败。
    """
    try:
        raw = tab.eval(r"""(()=>{
          const hit={};
          document.querySelectorAll('div,span,p').forEach(e=>{
            if(e.children.length>2) return;
            const t=(e.innerText||'').trim();
            if(!t||t.length>120) return;
            if(!/生成失败|生成异常|内容不合规|审核未通过|无法生成|积分不足|余额不足|额度已用完/.test(t)) return;
            hit[t]=(hit[t]||0)+1;
          });
          return JSON.stringify(hit);
        })()""")
        return json.loads(raw or "{}")
    except Exception:  # noqa: BLE001
        return {}


def _busy(tab):
    """页面是否正在生成。

    ⚠️ 不能用全页 `\\d{1,3}%`：会员弹窗里有「50%」折扣标签、首页有「5折」，
    会误判成生成进度，从而把真正的额度报错盖掉。
    只在进度条类元素里找百分比。
    """
    try:
        r = tab.eval(r"""(()=>{
          const t=document.body.innerText||'';
          if(/标准会员|立即购买/.test(t)) return 'IDLE';
          const prog=[...document.querySelectorAll(
            '[role=progressbar],[class*=progress],[class*=Progress],[class*=percent]')];
          if(prog.some(e=>/\d{1,3}%/.test(e.innerText||''))) return 'BUSY';
          if(/生成中|正在生成|排队中|合成中|等待中/.test(t)) return 'BUSY';
          return 'IDLE';
        })()""")
        return (r or "IDLE").strip()
    except Exception:  # noqa: BLE001
        return "IDLE"


def _member_modal(tab):
    """会员购买弹窗（额度不足的强信号，这个不受历史干扰）。"""
    try:
        r = tab.eval(r"""(()=>{
      const t=document.body.innerText||'';
      if(/会员权益不能叠加生效/.test(t)) return 'YES';
      const btns=[...document.querySelectorAll('div,span,button')].filter(e=>{
        const s=(e.innerText||'').trim();
        return s==='立即购买' && e.offsetParent!==null;
      });
      return btns.length? 'YES':'NO';
    })()""")
        return (r or "NO").strip() == "YES"
    except Exception:  # noqa: BLE001
        return False


def _err(tab, baseline=None):
    """相对基线的**新增**报错。baseline 为 _error_counts() 的快照。

    返回空串表示没有新错误。会员弹窗优先判定为额度不足。
    """
    if _member_modal(tab):
        return "额度不足：需要开通会员/充值积分"
    cur = _error_counts(tab)
    base = baseline or {}
    for text, cnt in cur.items():
        if cnt > base.get(text, 0):
            if any(k in text for k in _QUOTA_HINTS):
                return "额度不足：%s" % text
            return "生成失败：%s" % text
    return ""


def _click_xy(tab, x, y, wait=1.0):
    tab.send("Input.dispatchMouseEvent", type="mouseMoved", x=int(x), y=int(y), buttons=0)
    time.sleep(0.12)
    tab.send("Input.dispatchMouseEvent", type="mousePressed", x=int(x), y=int(y),
             button="left", buttons=1, clickCount=1)
    time.sleep(0.12)
    tab.send("Input.dispatchMouseEvent", type="mouseReleased", x=int(x), y=int(y),
             button="left", buttons=0, clickCount=1)
    time.sleep(wait)


def _current_model(tab):
    """当前选中的模型名（模型卡里第一行）。"""
    try:
        r = tab.eval(r"""(()=>{
          const e=document.querySelector('[class*=cardNameRow]');
          return e? (e.innerText||'').trim().split('\n')[0] : '';
        })()""")
        return (r or "").strip()
    except Exception:  # noqa: BLE001
        return ""


def _pick_model(tab, want, log):
    """把模型切到 want（如 "HappyHorse 1.1"）。want 为空则不动。

    模型卡在左上（356×58，中心约 263,142），点开弹下拉；
    选项是扁平列表：Wan 3.0 Prime / Wan 3.0 / HappyHorse 1.1 / Seedance 2.5 / Seedance 2.5 Flash。
    """
    if not want:
        return True
    cur = _current_model(tab)
    # 精确比较：'Wan 3.0' 不能命中 'Wan 3.0 Prime'（Prime 更贵）
    if cur and cur.strip().lower() == want.strip().lower():
        log("  千问视频：模型已是 %s" % cur)
        return True
    pos = tab.eval(r"""(()=>{
      const e=document.querySelector('[class*=cardTrigger]')||document.querySelector('[class*=selectorsCard]');
      if(!e) return 'null';
      const rc=e.getBoundingClientRect();
      return JSON.stringify({x:Math.round(rc.x+rc.width/2),y:Math.round(rc.y+rc.height/2)});
    })()""")
    if pos == "null":
        log("  千问视频：找不到模型卡")
        return False
    p = json.loads(pos)
    _click_xy(tab, p["x"], p["y"], wait=2.5)

    opt = tab.eval(r"""(()=>{
      const want=__W__;
      const cands=[...document.querySelectorAll('div,span')].filter(e=>{
        const t=(e.innerText||'').trim();
        if(!t||t.length>40) return false;
        if(!/Wan |HappyHorse|Seedance/.test(t)) return false;
        const rc=e.getBoundingClientRect();
        return rc.width>150 && rc.height>30 && rc.height<90;
      });
      // 精确匹配优先（第一行），否则 'Wan 3.0' 会命中排在前面的 'Wan 3.0 Prime'
      const first=t=>(t||'').trim().split('\\n')[0].trim().toLowerCase();
      const w=want.toLowerCase();
      const hit=cands.find(e=>first(e.innerText)===w)
             || cands.find(e=>first(e.innerText).indexOf(w)===0);
      if(!hit) return 'null';
      const rc=hit.getBoundingClientRect();
      return JSON.stringify({t:(hit.innerText||'').trim().split('\n')[0],
        x:Math.round(rc.x+rc.width/2),y:Math.round(rc.y+rc.height/2)});
    })()""".replace("__W__", json.dumps(want)))
    if opt == "null":
        log("  千问视频：下拉里没有 %s" % want)
        # 收起下拉
        _click_xy(tab, p["x"], p["y"], wait=0.6)
        return False
    o = json.loads(opt)
    _click_xy(tab, o["x"], o["y"], wait=3.0)
    now = _current_model(tab)
    ok = (now or "").strip().lower() == want.strip().lower()
    log("  千问视频：切换模型 -> %s (%s)" % (now or "?", "OK" if ok else "未生效"))
    return ok


def _ref_area_state(tab):
    """参考图区当前状态：已挂几张图、文本、是否还是空态。"""
    try:
        raw = tab.eval(r"""(()=>{
          const area=document.querySelector('[class*=uploaderArea]');
          if(!area) return 'null';
          const imgs=area.querySelectorAll('img');
          return JSON.stringify({
            n:imgs.length,
            text:(area.innerText||'').replace(/\s+/g,' ').slice(0,60),
            srcs:[...imgs].slice(0,3).map(i=>(i.src||'').slice(0,60))
          });
        })()""")
        return None if raw == "null" else json.loads(raw)
    except Exception:  # noqa: BLE001
        return None


def _open_ref_menu(tab, log):
    """点开「上传参考内容」的 trigger（aria-haspopup=menu）。

    ⚠️ 2026-12-06 实测：不先点开这个菜单，React 不进入「等待上传」态，
    无论 setFileInputFiles 还是合成 change 事件，塞进去的 files 都会被立刻清空。
    """
    pos = tab.eval(r"""(()=>{
      const el=document.querySelector('[class*=uploaderArea] [class*=trigger]');
      if(!el) return 'null';
      const rc=el.getBoundingClientRect();
      return JSON.stringify({x:Math.round(rc.x+rc.width/2),y:Math.round(rc.y+rc.height/2)});
    })()""")
    if pos == "null":
        return False
    p = json.loads(pos)
    _click_xy(tab, p["x"], p["y"], wait=2.0)
    return True


def _menu_item(tab, label):
    pos = tab.eval(r"""(()=>{
      const it=[...document.querySelectorAll('[role=menuitem]')]
        .find(e=>e.offsetParent!==null && (e.innerText||'').trim()==='__L__');
      if(!it) return 'null';
      const rc=it.getBoundingClientRect();
      return JSON.stringify({x:Math.round(rc.x+rc.width/2),y:Math.round(rc.y+rc.height/2)});
    })()""".replace("__L__", label))
    return None if pos == "null" else json.loads(pos)


def _direct_input_upload(tab, image_paths, log):
    """路径 0（2026-12-06 08:xx 新版页面）：直接给 uploaderArea 里的
    input[type=file] 调 DOM.setFileInputFiles，不点任何菜单。

    新版参考图区是个小 `+` 槽位，`<input type=file accept="image/*" multiple>`
    直接挂在 `[class*=uploaderArea]` 下，trigger 点了也不弹菜单（aria-expanded 恒 false）。
    实测 2 秒内变「图片1」，是最短路径。

    2026-12-07：input 原生 multiple=true，一次传多个本地路径即可挂多张
    （实测 2 张约 10 秒，页面依次显示「图片1 图片2」）。
    """
    try:
        tab.send("DOM.enable")
        tab.send("Page.enable")
    except Exception:  # noqa: BLE001
        pass

    # 页面刚打开时参考图区可能还没挂载，最多等 20s
    nid = None
    for _ in range(10):
        try:
            doc = tab.send("DOM.getDocument", depth=-1, pierce=True)
            root = doc["root"]["nodeId"]
            node = tab.send("DOM.querySelector", nodeId=root,
                            selector="[class*=uploaderArea] input[type=file]")
            nid = (node or {}).get("nodeId")
        except Exception:  # noqa: BLE001
            nid = None
        if nid:
            break
        time.sleep(2.0)
    if not nid:
        log("  千问视频：等不到参考图 input")
        return False
    try:
        tab.send("DOM.setFileInputFiles", files=list(image_paths), nodeId=nid)
    except Exception as e:  # noqa: BLE001
        log("  千问视频：直塞 input 失败 %s" % e)
        return False

    want = len(image_paths)
    for _ in range(12):  # 多图串行上传，实测 2 张约 10 秒
        time.sleep(2.0)
        st = _ref_area_state(tab)
        if st and st.get("n", 0) >= want:
            log("  千问视频：直塞 input 成功（%d/%d 张）" % (st["n"], want))
            return True
    return False


def _try_local_upload(tab, image_paths, log):
    """本地上传：先走「直塞 input」，不行再走「菜单 → 本地上传」。"""
    image_paths = list(image_paths)
    if _direct_input_upload(tab, image_paths, log):
        return True
    log("  千问视频：直塞 input 无效，改试菜单")

    if not _open_ref_menu(tab, log):
        return False
    item = _menu_item(tab, "本地上传")
    if not item:
        log("  千问视频：菜单里没有「本地上传」")
        return False

    try:
        tab.send("Page.enable")
        tab.send("DOM.enable")
        tab.send("Page.setInterceptFileChooserDialog", enabled=True)
    except Exception:  # noqa: BLE001
        pass

    _click_xy(tab, item["x"], item["y"], wait=0.5)
    ev = tab.wait_event("Page.fileChooserOpened", timeout=8.0)
    if not ev or not ev.get("backendNodeId"):
        log("  千问视频：本地上传未触发文件框")
        return False
    try:
        tab.send("DOM.setFileInputFiles", files=image_paths,
                 backendNodeId=ev["backendNodeId"])
    except Exception as e:  # noqa: BLE001
        log("  千问视频：setFileInputFiles 失败 %s" % e)
        return False

    want = len(image_paths)
    for _ in range(12):
        time.sleep(2.0)
        st = _ref_area_state(tab)
        if st and st.get("n", 0) >= want:
            log("  千问视频：本地上传成功（%d/%d 张）" % (st["n"], want))
            return True
    log("  千问视频：本地上传未被页面接收（React 清空了 files）")
    return False


def _pick_from_asset_library(tab, log, prefer_src=None):
    """路径 B：从「资产库」挑一张参考图（2026-12-06 实测可用）。

    流程：trigger → 资产库 → 点第一张图 → 滚动到「确认」→ 点击。
    「确认」是 div.zutton--veGqf.okBtn--aibtA，不是 <button>，且初始在视口外。
    """
    if not _open_ref_menu(tab, log):
        return False
    item = _menu_item(tab, "资产库")
    if not item:
        log("  千问视频：菜单里没有「资产库」")
        return False
    _click_xy(tab, item["x"], item["y"], wait=3.5)

    # 选图：优先按 prefer_src 前缀匹配，否则第一张
    pick = tab.eval(r"""(()=>{
      const im=[...document.querySelectorAll('img')].filter(i=>i.offsetParent!==null
        && i.getBoundingClientRect().width>100);
      if(!im.length) return 'null';
      const want=__WANT__;
      let t=im[0];
      if(want){ const m=im.find(i=>(i.src||'').indexOf(want)>=0); if(m) t=m; }
      const rc=t.getBoundingClientRect();
      return JSON.stringify({x:Math.round(rc.x+rc.width/2),y:Math.round(rc.y+rc.height/2),
        src:(t.src||'').slice(0,60)});
    })()""".replace("__WANT__", json.dumps(prefer_src or "")))
    if pick == "null":
        log("  千问视频：资产库为空，没有可选参考图")
        return False
    p = json.loads(pick)
    _click_xy(tab, p["x"], p["y"], wait=2.5)

    # 点「确认」（需先滚进视口）
    for _ in range(4):
        ok = tab.eval(r"""(()=>{
          const all=[...document.querySelectorAll('*')].filter(e=>e.children.length===0
            && /^确认/.test((e.innerText||'').trim()));
          if(!all.length) return 'null';
          let el=all[all.length-1];
          for(let i=0;i<4&&el.parentElement;i++){
            const rc=el.getBoundingClientRect();
            if(rc.width>50&&rc.height>24) break;
            el=el.parentElement;
          }
          el.scrollIntoView({block:'center'});
          const rc=el.getBoundingClientRect();
          return JSON.stringify({x:Math.round(rc.x+rc.width/2),y:Math.round(rc.y+rc.height/2),
            inView:rc.y>=0&&rc.bottom<=innerHeight});
        })()""")
        if ok == "null":
            time.sleep(1.2)
            continue
        o = json.loads(ok)
        if o.get("inView"):
            _click_xy(tab, o["x"], o["y"], wait=4.0)
            break
        time.sleep(1.2)

    for _ in range(6):
        time.sleep(2.0)
        st = _ref_area_state(tab)
        if st and st.get("n", 0) > 0:
            log("  千问视频：资产库选图成功（%d 张，%s）" % (st["n"], st.get("text")))
            return True
    log("  千问视频：资产库选图后参考图区仍为空")
    return False


def _attach_refs(tab, refs, log):
    """挂参考图：一次挂全部（最多 2 张，首尾帧/多参考）。失败改用资产库。"""
    if not refs:
        return True
    refs = list(refs)[:2]  # 用户要 2 张；网页支持更多但先按需求限制
    if _try_local_upload(tab, refs, log):
        return True
    log("  千问视频：改用资产库路径")
    return _pick_from_asset_library(tab, log)


def _fill(tab, text):
    """往 tiptap 里塞提示词（execCommand 对 ProseMirror 有效）。"""
    js = r"""(()=>{
      const ed=document.querySelector('%s');
      if(!ed) return 'NO_EDITOR';
      ed.focus();
      const s=window.getSelection(), r=document.createRange();
      r.selectNodeContents(ed); r.collapse(false);
      s.removeAllRanges(); s.addRange(r);
      const ok=document.execCommand('insertText',false,__P__);
      return 'ok='+ok+' len='+(ed.innerText||'').length;})()""" % _EDITOR
    return tab.eval(js.replace("__P__", json.dumps(text, ensure_ascii=False)))


def _btn_rect(tab):
    """「立即生成」按钮的位置与可用状态。

    ⚠️ disabled 标记在**内层 `zutton`** 上（`disabled--PF3As` / aria-disabled="true"），
    外层的 `buttonWrapper` 不带这个 class —— 只查 wrapper 会误判成「可用」。
    """
    r = tab.eval(r"""(()=>{
      const z=document.querySelector('[class*=buttonWrapper]');
      if(!z) return 'null';
      const b=z.querySelector('[class*=zutton]')||z;
      const rc=z.getBoundingClientRect();
      return JSON.stringify({x:rc.x+rc.width/2, y:rc.y+rc.height/2,
                             w:rc.width, h:rc.height,
                             disabled:String(b.className).includes('disabled')
                                      || b.getAttribute('aria-disabled')==='true'});})()""")
    return None if r == "null" else json.loads(r)


def _send(tab):
    """点「立即生成」。

    ⚠️ 2026-12-06 实测：**CDP 坐标点击无效**（mouseMoved/Pressed/Released 打上去
    页面毫无反应，按钮不 disabled、不出进度、不弹窗）。必须用 JS 在内层
    `zutton` 上派发 mousedown/mouseup/click —— 一打就进生成（或弹会员窗）。
    """
    d = _btn_rect(tab)
    if not d:
        return "NO_BTN"
    if d.get("disabled"):
        return "DISABLED"

    r = tab.eval(r"""(()=>{
      const z=document.querySelector('[class*=buttonWrapper]');
      if(!z) return 'NO_BTN';
      const b=z.querySelector('[class*=zutton]');
      if(!b) return 'NO_BTN';
      const opt={bubbles:true,cancelable:true,view:window};
      b.dispatchEvent(new MouseEvent('mousedown',opt));
      b.dispatchEvent(new MouseEvent('mouseup',opt));
      b.click();
      return 'CLICKED';
    })()""")
    if r != "CLICKED":
        return r or "NO_BTN"

    # 确认真的进了生成态（或弹了会员窗）
    for _ in range(4):
        time.sleep(1.5)
        st = tab.eval(r"""(()=>{
          const t=document.body.innerText||'';
          const z=document.querySelector('[class*=buttonWrapper]');
          const b=z&&z.querySelector('[class*=zutton]');
          return JSON.stringify({
            modal:/标准会员|立即购买|非会员/.test(t),
            busy:/生成中|正在生成|排队中|合成中|等待中/.test(t),
            dis:b?(String(b.className).includes('disabled')||b.getAttribute('aria-disabled')==='true'):false
          });
        })()""")
        try:
            s = json.loads(st)
        except Exception:  # noqa: BLE001
            continue
        if s.get("modal"):
            return "QUOTA"
        if s.get("busy") or s.get("dis"):
            return "SENT"
    return "SENT"


def _pill(tab):
    """参数 pill（720P · 16:9 · 5s）的位置与当前文本。"""
    r = tab.eval(r"""(()=>{
      const e=[...document.querySelectorAll('[class*=settingsText]')][0];
      if(!e) return 'null';
      const rc=e.getBoundingClientRect();
      return JSON.stringify({x:rc.x+rc.width/2, y:rc.y+rc.height/2,
                             t:(e.innerText||'').replace(/\n/g,' ')});})()""")
    return None if r == "null" else json.loads(r)


def _set_ratio(tab, ratio, log):
    """设画面比例：点 pill 开面板 → 点目标比例 → 点空白处收起。

    面板结构（2026-12-06 实测）：分辨率 720P/1080P 一行、比例 9:16~16:9 一行、
    时长滑块。比例项是 51×52 的方块，中心 y≈597。
    """
    if not ratio:
        return False

    for attempt in range(3):
        pill = _pill(tab)
        if not pill:
            log("  千问视频：找不到参数条")
            return False
        if ratio in (pill.get("t") or ""):
            if attempt:
                log("  千问视频：比例已是 %s" % ratio)
            return True

        _click_xy(tab, pill["x"], pill["y"], wait=2.5)
        pos = tab.eval(r"""(()=>{
          const want=__R__;
          const c=[...document.querySelectorAll('div,span')].filter(e=>{
            const t=(e.innerText||'').trim();
            if(t!==want) return false;
            const rc=e.getBoundingClientRect();
            return rc.width>=40 && rc.height>=40 && rc.height<=70 && e.offsetParent!==null;
          });
          if(!c.length) return 'null';
          const rc=c[0].getBoundingClientRect();
          return JSON.stringify({x:Math.round(rc.x+rc.width/2),y:Math.round(rc.y+rc.height/2)});
        })()""".replace("__R__", json.dumps(ratio)))
        if pos == "null":
            log("  千问视频：面板里没有比例 %s（第 %d 次）" % (ratio, attempt + 1))
            _click_xy(tab, 600, 400, wait=0.8)   # 收起面板
            continue

        p = json.loads(pos)
        _click_xy(tab, p["x"], p["y"], wait=1.8)
        _click_xy(tab, 600, 400, wait=0.8)       # 点空白收起

        now = _pill(tab) or {}
        if ratio in (now.get("t") or ""):
            log("  千问视频：设比例 %s -> %s (OK)" % (ratio, now.get("t", "?")))
            return True
        log("  千问视频：设比例 %s 第 %d 次未生效（当前 %s）"
            % (ratio, attempt + 1, now.get("t", "?")))

    log("  千问视频：设比例 %s 最终失败，按页面当前比例出片" % ratio)
    return False


def _video_srcs(tab):
    """结果区已成片的地址（<video> 或 <source>）。"""
    try:
        raw = tab.eval(
            "JSON.stringify([...document.querySelectorAll('video')].map(v=>{"
            "const s=v.querySelector('source');"
            "return (s&&s.src)||v.currentSrc||v.src||'';})"
            ".filter(s=>s && s.indexOf('blob:')!==0))")
        return [x for x in json.loads(raw or "[]") if x]
    except Exception:  # noqa: BLE001
        return []


def download(url, referer="https://create.qianwen.com/"):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": referer})
    with urllib.request.urlopen(req, timeout=240) as r:
        return r.read()


def _balance(tab):
    """读剩余积分。读不到返回 None。

    ⚠️ 不能对元素 innerText 直接 `replace(/\\D/g,'')`：侧栏是「双12预热 / 10 / 基础会员」，
    会把「12」也拼进去变成 1210。正确做法是只取**纯数字行**再拼
    （数字本身还可能被拆成「4」「0」两行 = 40）。
    """
    try:
        r = tab.eval(r"""(()=>{
      const t=document.body.innerText||'';
      let m=t.match(/剩余积分\s*[✦\s]*(\d+)/);
      if(m) return m[1];
      const el=document.querySelector('[class*=ai-studio-points-entry],[class*=points-entry],[class*=pointsEntry]');
      if(!el) return '';
      const digits=(el.innerText||'').split('\n')
        .map(s=>s.trim()).filter(s=>/^\d+$/.test(s)).join('');
      return digits;
    })()""")
        r = (r or "").strip()
        return int(r) if r.isdigit() else None
    except Exception:  # noqa: BLE001
        return None


def _pick_cheapest(tab, log):
    """按「最便宜且买得起」自动选模型。返回选中的模型名或 None。"""
    bal = _balance(tab)
    log("  千问视频：当前积分 %s" % ("?" if bal is None else bal))
    ranked = sorted(_MODEL_COST.items(), key=lambda kv: kv[1])
    for name, cost in ranked:
        if bal is None or cost <= bal:
            log("  千问视频：自动选最便宜可用模型 %s（%d 积分）" % (name, cost))
            if _pick_model(tab, name, log):
                return name
    log("  千问视频：没有买得起的模型（余额 %s，最便宜 %s=%d）"
        % (bal, ranked[0][0], ranked[0][1]))
    return None


def generate_video(prompt, refs=None, duration=5, ratio="9:16", resolution="720P",
                   timeout=GEN_TIMEOUT, log=print, model=None):
    """生成一条视频，返回 [(数据bytes, 后缀)]。

    refs 非空时走图生视频：先试「本地上传」，失败则从「资产库」挑图。
    模型选择：显式 model 参数 > QWEN_VIDEO_MODEL 环境变量 > 最便宜且积分够。
    """
    refs = [str(p) for p in (refs or []) if p]
    tab, own = _tab(log)
    try:
        if not own:
            log("  千问视频：复用已有视频页")
        want_model = (model or "").strip() or os.environ.get("QWEN_VIDEO_MODEL", "").strip()
        if want_model:
            _pick_model(tab, want_model, log)
        else:
            if not _pick_cheapest(tab, log):
                raise RuntimeError(
                    "千问视频：积分不够 —— 余额 %s，最便宜模型 %s 需 %d 积分"
                    % (_balance(tab), sorted(_MODEL_COST.items(), key=lambda kv: kv[1])[0][0],
                       sorted(_MODEL_COST.values())[0]))
        if refs:
            if not _attach_refs(tab, refs, log):
                raise RuntimeError("千问视频：参考图挂载失败（本地上传与资产库都不通）")
        else:
            log("  千问视频：未传参考图，按文生视频")
        # 参数条：图生模式下页面默认「自适应」（比例跟参考图走）。
        # 如果调用方明确要了某个比例，且页面不是自适应，就按请求设。
        pill = _pill(tab)
        log("  千问视频：参数条 %s（请求 ratio=%s resolution=%s duration=%s）"
            % ((pill or {}).get("t", "?"), ratio, resolution, duration))
        if pill and refs and "自适应" in pill.get("t", ""):
            log("  千问视频：图生模式比例=自适应，按参考图原比例出片")
        elif ratio:
            _set_ratio(tab, ratio, log)
        log("  千问视频：填词 -> %s" % _fill(tab, prompt))
        before = set(_video_srcs(tab))
        # 发送前记下页面已有的报错计数（历史面板里常有旧的「生成失败」）
        base_err = _error_counts(tab)
        log("  千问视频：报错基线 %s" % json.dumps(base_err, ensure_ascii=False))
        r = _send(tab)
        log("  千问视频：发送 %s" % r)
        if r == "QUOTA":
            raise RuntimeError(
                "千问视频：额度不足 —— 点生成后弹出会员购买窗。"
                "换更便宜的模型（HappyHorse 1.1=30 积分）或充值后再试")
        if r != "SENT":
            raise RuntimeError("千问视频：生成按钮不可用(%s)" % r)

        t0 = time.time()
        err_streak = 0
        last_state = ""
        while time.time() - t0 < timeout:
            time.sleep(6)
            # 生成中（有进度%）一律不算错，避免把历史报错当当前失败
            if _busy(tab) == "BUSY":
                err_streak = 0
                if last_state != "BUSY":
                    log("  千问视频：生成中…")
                    last_state = "BUSY"
            else:
                e = _err(tab, base_err)
                if e:
                    err_streak += 1
                    log("  千问视频：疑似报错(%d/3) %s" % (err_streak, e))
                    if err_streak >= 3:
                        raise RuntimeError("千问视频：" + e)
                else:
                    err_streak = 0
            srcs = [s for s in _video_srcs(tab) if s not in before]
            if srcs:
                log("  千问视频：出片（%.0fs）" % (time.time() - t0))
                url = srcs[-1]
                data = download(url)
                log("  千问视频：下载 %.2f MB" % (len(data) / 1048576.0))
                return [(data, "mp4")]
        raise RuntimeError("千问视频：等待出片超时 %ds" % timeout)
    finally:
        if own:
            try:
                tab.close()
            except Exception:  # noqa: BLE001
                pass


def ready():
    try:
        tab, own = _tab(lambda *a: None)
        ok = tab.eval("(()=>!!document.querySelector('%s'))()" % _EDITOR) == "true"
        txt = _body(tab)[:400]
        if own:
            tab.close()
        return {"cdp": True, "tab": True,
                "logged_in": bool(ok) and "扫码登录" not in txt}
    except Exception as e:  # noqa: BLE001
        return {"cdp": False, "tab": False, "logged_in": False, "error": str(e)}


if __name__ == "__main__":
    print(json.dumps(ready(), ensure_ascii=False))
