# -*- coding: utf-8 -*-
"""千问 AI Studio 视频生成驱动（裸 CDP 调夸克）。

复用 create.qianwen.com/r/ai-studio-pc/main/gen?tab=video 这个已登录页面，
把「上传参考图 → 填提示词 → 切免费模型 → 设参数 → 生成 → 下载」封装成函数。

对外接口：
    generate_video(prompt, refs, duration=5, ratio="9:16", resolution="720P",
                   log=print, timeout=600) -> (local_path, meta_dict)

⚠️ 两个必须知道的坑（2026-12-19 实测，详见 skill storyboard-automation.md）：
  1. 默认模型 HappyWan 是 VIP 专享 → 必须切到免费模型 HappyHorse 1.1；
  2. 上传参考图会把比例重置成「自适应」→ 必须在传图**之后**再设比例；
  3. 模型菜单需要**真实鼠标事件**（JS .click() 打不开）。
"""
import base64
import json
import os
import time
import urllib.request

import quark_cdp as cdp

QW_HOST = "create.qianwen.com"
FREE_MODEL = "HappyHorse"          # 免费模型关键字（非 VIP）
OUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "storyboard_out")
os.makedirs(OUT_DIR, exist_ok=True)


# ------------------------------------------------------------------ 工具

def _qw_tab():
    """找到千问 AI Studio 的 page target。"""
    for t in cdp.targets():
        u = t.get("url") or ""
        if t.get("type") == "page" and QW_HOST in u:
            return t
    return None


def ensure_tab(url="https://create.qianwen.com/r/ai-studio-pc/main/gen?tab=video"):
    """确保有千问 tab，没有就新开一个。"""
    t = _qw_tab()
    if t:
        return t
    t = cdp.new_tab(url)
    time.sleep(6)
    return t


def _mouse_click(tab, x, y):
    """真实鼠标点击（三段事件），千问的 role=button 只认这个。"""
    tab.send("Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y, buttons=0)
    time.sleep(0.25)
    tab.send("Input.dispatchMouseEvent", type="mousePressed", x=x, y=y,
             button="left", buttons=1, clickCount=1)
    time.sleep(0.08)
    tab.send("Input.dispatchMouseEvent", type="mouseReleased", x=x, y=y,
             button="left", buttons=0, clickCount=1)
    time.sleep(1.0)


def _center(tab, js_find):
    """执行一段返回元素的 JS，取其中心坐标。找不到返回 None。"""
    r = tab.eval(
        "(()=>{const e=%s;if(!e)return 'NULL';"
        "const r=e.getBoundingClientRect();"
        "return JSON.stringify({x:Math.round(r.x+r.width/2),y:Math.round(r.y+r.height/2)});})()"
        % js_find)
    if not r or r == "NULL":
        return None
    return json.loads(r)


def _toast_texts(tab):
    """当前页面上的 toast 文本列表。"""
    r = tab.eval(
        "(()=>{const els=[...document.querySelectorAll('[class*=toast],[class*=message],"
        "[class*=notice],[class*=notification]')];"
        "return JSON.stringify(els.map(x=>(x.innerText||'').trim()).filter(Boolean));})()")
    try:
        return json.loads(r or "[]")
    except Exception:  # noqa: BLE001
        return []


def _close_vip_modal(tab, baseline=None):
    """关掉会员拦截弹窗（如果有）。True 表示**本次操作后新出现**了弹窗（=真被拦截）。

    ⚠️ 关键坑：会员弹窗 / toast 会**残留在 DOM 里不消失**。上一轮点生成被拦后
    留下的弹窗，会让下一轮一上来就误判「被拦截」，从而永远无法正常生成。
    因此必须传入 baseline（点生成前已经存在的弹窗数量/文本），只认**新增**的。
    baseline 为 None 时退化为「存在即算」（仅用于首次探测）。
    """
    cur = _toast_texts(tab)
    shown = int(tab.eval(
        "(()=>document.querySelectorAll('[class*=vip-benefits]').length)()") or 0)
    base_shown, base_texts = (0, []) if baseline is None else baseline

    is_new = shown > base_shown
    # toast 层面：新增的「积分不足 / 会员专享」才算本次拦截
    new_toasts = [t for t in cur if t not in base_texts]
    vip_toast = [t for t in new_toasts if ("积分不足" in t or "会员专享" in t
                                           or "订阅会员" in t or "开通会员" in t)]

    if shown:
        tab.eval(
            "(()=>{const b=document.querySelector('.vip-benefits__close-btn--Dj06I')"
            "||document.querySelector('[aria-label=\"关闭\"]');if(b)b.click();return 1;})()")
        time.sleep(1)

    if not (is_new or vip_toast):
        return False
    if is_new:
        return True
    # 只有新增 toast、没有新弹窗 → 也算拦截（弹窗可能被自动关掉）
    return True


def _vip_baseline(tab):
    """点生成**之前**取样：目前的会员弹窗数量 + 已有 toast 文本。"""
    shown = int(tab.eval(
        "(()=>document.querySelectorAll('[class*=vip-benefits]').length)()") or 0)
    return shown, _toast_texts(tab)


REF_MAX_EDGE = 1280          # 长边上限
REF_MAX_BYTES = 4 * 1024 * 1024


def _prep_refs(refs, log=print):
    """把参考图规整成千问能接受的规格：长边 ≤1280、JPEG、体积可控。

    返回**新的路径列表**（原图不动）。已经是合规小图的直接复用。
    没装 PIL 时原样返回并告警。
    """
    try:
        from PIL import Image
    except Exception:  # noqa: BLE001
        log("  千问：⚠️ 没装 PIL，参考图未压缩（可能被判素材不合格）")
        return list(refs)

    cache = os.path.join(OUT_DIR, "_refs")
    os.makedirs(cache, exist_ok=True)
    out = []
    for p in refs:
        try:
            im = Image.open(p)
        except Exception as e:  # noqa: BLE001
            log("  千问：⚠️ 读图失败 %s (%s)，原样上传" % (os.path.basename(p), e))
            out.append(p)
            continue
        w, h = im.size
        need = max(w, h) > REF_MAX_EDGE or os.path.getsize(p) > REF_MAX_BYTES
        if not need and p.lower().endswith((".jpg", ".jpeg")):
            out.append(p)
            continue
        if im.mode not in ("RGB", "L"):
            im = im.convert("RGB")
        k = REF_MAX_EDGE / float(max(w, h))
        if k < 1:
            im = im.resize((max(1, int(w * k)), max(1, int(h * k))), Image.LANCZOS)
        base = os.path.splitext(os.path.basename(p))[0]
        dst = os.path.join(cache, base + "_%d.jpg" % REF_MAX_EDGE)
        q = 88
        while True:
            im.save(dst, "JPEG", quality=q, optimize=True)
            if os.path.getsize(dst) <= REF_MAX_BYTES or q <= 60:
                break
            q -= 8
        log("  千问：参考图规整 %dx%d → %dx%d, %.1fMB → %.1fMB"
            % (w, h, im.size[0], im.size[1],
               os.path.getsize(p) / 1048576.0, os.path.getsize(dst) / 1048576.0))
        out.append(dst)
    return out


def _read_toasts(tab):
    """读取页面出现的短提示（toast），用于诊断。"""
    return _toast_texts(tab)[-5:]


# ------------------------------------------------------------------ 主流程

def generate_video(prompt, refs, duration=5, ratio="9:16", resolution="720P",
                   log=print, timeout=600):
    """千问图生视频。

    参数
    ----
    prompt : str   提示词，可用 @图片1 / @图片2 引用 refs 里的图
    refs   : list  本地参考图绝对路径（[角色图, 场景图] 之类），最多 4 张
    duration : int 时长秒数（千问支持 2/5/15/45）
    ratio  : str   比例（21:9/16:9/4:3/1:1/3:4/9:16）
    resolution : str 480P/720P/1080P

    返回
    ----
    (local_path, meta) —— meta 含 engine/model/ratio/duration/size/source_url
    """
    refs = [r for r in (refs or []) if r and os.path.exists(r)]
    if not refs:
        raise RuntimeError("千问：至少需要 1 张参考图（图生视频）")

    t = ensure_tab()
    tab = cdp.Tab(t["webSocketDebuggerUrl"], timeout=30)
    try:
        log("  千问：已连接 tab %s" % (t.get("id") or "")[:8])

        # ---------- 1. 选「视频生成」tab ----------
        vpos = _center(
            tab,
            "[...document.querySelectorAll('[class*=tabItem]')]"
            ".find(x=>(x.innerText||'').trim()==='视频生成')")
        if vpos:
            _mouse_click(tab, vpos["x"], vpos["y"])
            log("  千问：切到「视频生成」tab")
        time.sleep(1)

        # ---------- 2. 上传参考图 ----------
        # ⚠️ 千问对素材有硬限制：原图 2730×1536 / 4MB 会被判「素材均不满足上传要求，已自动丢弃」。
        #    必须先把每张图缩到长边 ≤1280 并转 JPEG，否则 refItemCard 数量对不上。
        refs = _prep_refs(refs, log=log)
        tab.send("DOM.enable")
        r = tab.send("Runtime.evaluate",
                     expression="document.querySelector('input[type=file]')",
                     returnByValue=False)
        oid = (r.get("result") or {}).get("objectId")
        if not oid:
            raise RuntimeError("千问：找不到参考图上传控件")
        d = tab.send("DOM.describeNode", objectId=oid)
        bid = (d.get("node") or {}).get("backendNodeId")
        tab.send("DOM.setFileInputFiles", files=refs, backendNodeId=bid)
        log("  千问：已挂载参考图 %d 张，等上传…" % len(refs))

        # 等参考图卡片出现（最多 40s）
        ok = False
        for _ in range(20):
            time.sleep(2)
            n = tab.eval("(()=>document.querySelectorAll('[class*=refItemCard]').length)()")
            if int(n or 0) >= len(refs):
                ok = True
                break
        if not ok:
            raise RuntimeError("千问：参考图上传未完成（refItemCard 未达 %d 个）" % len(refs))
        log("  千问：参考图上传完成")

        # ---------- 3. 切免费模型 ----------
        mpos = _center(tab, "document.querySelector('[class*=cardTrigger]')")
        if not mpos:
            raise RuntimeError("千问：找不到模型选择器")
        _mouse_click(tab, mpos["x"], mpos["y"])
        time.sleep(1.5)

        cur_model = tab.eval(
            "(()=>{const c=document.querySelector('[class*=cardName]');"
            "return c?(c.innerText||'').trim():'';})()") or ""
        if FREE_MODEL not in cur_model:
            fpos = _center(
                tab,
                "[...document.querySelectorAll('[role=menuitem],[class*=menuItem],[class*=option]')]"
                ".find(x=>/%s/.test(x.innerText||''))" % FREE_MODEL)
            if not fpos:
                raise RuntimeError("千问：模型列表里找不到免费模型 %s" % FREE_MODEL)
            _mouse_click(tab, fpos["x"], fpos["y"])
            time.sleep(1.5)
            cur_model = tab.eval(
                "(()=>{const c=document.querySelector('[class*=cardName]');"
                "return c?(c.innerText||'').trim():'';})()") or ""
        if FREE_MODEL not in cur_model:
            raise RuntimeError("千问：切换免费模型失败，当前仍是 %s" % cur_model)
        log("  千问：模型 = %s（免费）" % cur_model)

        # ---------- 4. 设参数（必须在传图之后） ----------
        spos = _center(tab, "[...document.querySelectorAll('[class*=settingsPill]')][0]")
        if spos:
            _mouse_click(tab, spos["x"], spos["y"])
            time.sleep(1)
            # 分辨率
            for target in (resolution, ratio):
                p = _center(
                    tab,
                    "(()=>{const pop=document.querySelector('.ant-popover');"
                    "if(!pop)return null;"
                    "const els=[...pop.querySelectorAll('*')]"
                    ".filter(x=>(x.innerText||'').trim()==='%s');"
                    "return els[els.length-1]||null;})()" % target)
                if p:
                    _mouse_click(tab, p["x"], p["y"])
                    time.sleep(0.8)
            # 时长
            p = _center(
                tab,
                "(()=>{const pop=document.querySelector('.ant-popover');"
                "if(!pop)return null;"
                "const els=[...pop.querySelectorAll('*')]"
                ".filter(x=>(x.innerText||'').trim()==='%ds');"
                "return els[els.length-1]||null;})()" % duration)
            if p:
                _mouse_click(tab, p["x"], p["y"])
                time.sleep(0.8)
            tab.send("Input.dispatchKeyEvent", type="keyDown", key="Escape",
                     code="Escape", windowsVirtualKeyCode=27)
            tab.send("Input.dispatchKeyEvent", type="keyUp", key="Escape",
                     code="Escape", windowsVirtualKeyCode=27)
            time.sleep(1)

        settings = tab.eval(
            "(()=>{const s=[...document.querySelectorAll('[class*=settingsPill]')][0];"
            "return s?(s.innerText||'').trim():'';})()") or ""
        log("  千问：参数 = %s" % settings)

        # ---------- 5. 填提示词 ----------
        tab.eval("(()=>{const ed=document.querySelector('.ProseMirror')"
                 "||document.querySelector('[contenteditable=\"true\"]');"
                 "if(ed){ed.focus();ed.innerText='';}return 1;})()")
        time.sleep(0.4)
        tab.send("Input.insertText", text=prompt)
        time.sleep(1)
        typed = tab.eval("(()=>{const e=document.querySelector('.ProseMirror');"
                         "return e?(e.innerText||'').slice(0,60):'';})()") or ""
        if not typed.strip():
            raise RuntimeError("千问：提示词输入失败")
        log("  千问：提示词已填（%d 字）" % len(prompt))

        # ---------- 6. 点生成 ----------
        base_videos = int(tab.eval(
            "(()=>document.querySelectorAll('video').length)()") or 0)
        vip_base = _vip_baseline(tab)   # 点之前先取样，防历史弹窗/toast 误判
        gpos = _center(
            tab,
            "(()=>{const els=[...document.querySelectorAll('div,button,span')]"
            ".filter(x=>(x.innerText||'').trim()==='立即生成');"
            "if(!els.length)return null;"
            "let e=els[els.length-1],tg=e;"
            "for(let i=0;i<4&&tg;i++){"
            "  if(/zutton|btn|button/i.test(tg.className||''))break;tg=tg.parentElement;}"
            "return tg||e;})()")
        if not gpos:
            raise RuntimeError("千问：找不到「立即生成」按钮")
        _mouse_click(tab, gpos["x"], gpos["y"])
        log("  千问：已点生成，等待出片…")
        time.sleep(4)

        # 被 VIP 拦？（只认本次新增的弹窗 / toast）
        if _close_vip_modal(tab, baseline=vip_base):
            raise RuntimeError("千问：被会员弹窗拦截（积分不足或模型 VIP 专享）toasts=%s"
                               % _read_toasts(tab))

        # ---------- 7. 轮询出片 ----------
        t0 = time.time()
        src = ""
        while time.time() - t0 < timeout:
            time.sleep(8)
            n = int(tab.eval("(()=>document.querySelectorAll('video').length)()") or 0)
            if n > base_videos:
                src = tab.eval(
                    "(()=>{const v=[...document.querySelectorAll('video')].pop();"
                    "if(!v)return '';const s=v.querySelector('source');"
                    "return (s&&s.src)||v.currentSrc||v.src||'';})()") or ""
                if src:
                    log("  千问：出片（%.0fs）" % (time.time() - t0))
                    break
            # 中途弹 VIP = 失败（同样只认基线之后新增的）
            if _close_vip_modal(tab, baseline=vip_base):
                raise RuntimeError("千问：生成过程被会员弹窗拦截 toasts=%s"
                                   % _read_toasts(tab))
        if not src:
            raise RuntimeError("千问：生成超时 %ds（未出现 video 元素）" % timeout)

        # ---------- 8. 下载（页面内 fetch 带 cookie） ----------
        local = os.path.join(OUT_DIR, "qw_%s.mp4" % time.strftime("%Y%m%d_%H%M%S"))
        data = None
        try:
            b64 = tab.eval(
                "(async()=>{const r=await fetch(%s);const b=await r.arrayBuffer();"
                "let bin='';const u8=new Uint8Array(b);const ck=0x8000;"
                "for(let i=0;i<u8.length;i+=ck){"
                "bin+=String.fromCharCode.apply(null,u8.subarray(i,i+ck));}"
                "return btoa(bin);})()" % json.dumps(src),
                await_promise=True)
            if b64:
                data = base64.b64decode(b64)
        except Exception:  # noqa: BLE001
            data = None

        if not data or len(data) < 50000:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            req = urllib.request.Request(src, headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
                "Referer": "https://create.qianwen.com/"})
            with opener.open(req, timeout=180) as r:
                data = r.read()

        if not data or len(data) < 50000:
            raise RuntimeError("千问：视频下载失败（%d bytes）" % len(data or b""))

        with open(local, "wb") as f:
            f.write(data)
        log("  千问：已下载 %s (%.2f MB)" % (os.path.basename(local),
                                            len(data) / 1048576.0))
        meta = {
            "engine": "qianwen",
            "model": cur_model,
            "ratio": ratio,
            "duration": duration,
            "resolution": resolution,
            "size_bytes": len(data),
            "source_url": src,
        }
        return local, meta
    finally:
        try:
            tab.close()
        except Exception:  # noqa: BLE001
            pass


def ready():
    """检查千问是否就绪（有 tab + 页面加载正常）。"""
    out = {"cdp": False, "tab": False, "title": None}
    try:
        out["cdp"] = True
        t = _qw_tab()
        out["tab"] = bool(t)
        if t:
            tab = cdp.Tab(t["webSocketDebuggerUrl"], timeout=12)
            out["title"] = tab.eval("document.title")
            tab.close()
    except Exception as e:  # noqa: BLE001
        out["error"] = str(e)
    return out


if __name__ == "__main__":
    print(json.dumps(ready(), ensure_ascii=False))
