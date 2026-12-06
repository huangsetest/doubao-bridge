# -*- coding: utf-8 -*-
"""腾讯元宝（混元 Hy Image）网页版生图驱动 —— 直连 CDP 版。

为什么不用浏览器扩展：
    夸克里加载 bsk 扩展不稳定（服务工作线程会被回收、协议版本易 mismatch），
    而夸克本身就带 `--remote-debugging-port=9333`，直接说 CDP 更稳、更轻。

对外接口：
    ready()                                   -> dict 探测结果
    generate(log, prompt, n=1, timeout=240, refs=None) -> [原图 URL, ...]

踩过的坑（务必保留注释，都是血泪）：
1. 输入框是 Quill 富文本 `.ql-editor`，必须用 **CDP Input.insertText** 真实输入；
   直接改 innerHTML / execCommand 不会触发 Quill 状态，发送键会一直灰着。
2. 「AI 生图」是工具栏开关 `button[aria-label="AI 生图"]`，点一下后该按钮**从 DOM 消失**，
   换成芯片条（Hy Image3.5 preview / 比例）。所以「按钮消失」= 已开启。
3. 结果有两种形态：
   - 直接出卡片：`div[data-origin-url]` = 原图 PNG（几 MB）；`img.src` 是 533×400 缩略 webp。
   - 折叠成过程列表 `.hyc-card-box-process-list__content__header-wrapper`（data-status=false），
     **必须先点开**才渲染图片，否则怎么等都是 0 张。
4. 偶发「网络异常，请稍后重试」，元宝会自己重试一次，所以轮询要耐心；
   但若 4 个卡片都是骨架，就是真失败，交给上层换引擎。
"""
import base64
import json
import os
import re
import time

import quark_cdp as cdp

YUANBAO_HOME = "https://yuanbao.tencent.com/"
YUANBAO_URL = "https://yuanbao.tencent.com/chat/"
CHAT_PREFIX = "https://yuanbao.tencent.com/chat"

# 命中即判失败（额度 / 风控 / 登录）
_ERR_HINTS = (
    "积分不足", "额度不足", "额度已用完", "次数已用完", "今日次数", "已达上限", "今日额度",
    "内容不合规", "违反", "违规", "无法生成", "生成失败", "请修改后重试", "换个话题",
    "操作过于频繁", "系统繁忙", "请求过于频繁", "当前人数过多",
    "请先登录", "登录后使用", "扫码登录",
)

_TICK = 2.0
_LOAD_TIMEOUT = 30

_TAB_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_hy_tab.txt")
_cached_tab_id = None


def _log_default(msg):
    print(msg, flush=True)


def _load_tab_id():
    global _cached_tab_id
    if _cached_tab_id:
        return _cached_tab_id
    try:
        tid = open(_TAB_FILE, encoding="utf-8").read().strip()
        if tid:
            _cached_tab_id = tid
    except Exception:  # noqa: BLE001
        pass
    return _cached_tab_id


def _save_tab_id(tid):
    global _cached_tab_id
    _cached_tab_id = tid
    try:
        open(_TAB_FILE, "w", encoding="utf-8").write(tid)
    except Exception:  # noqa: BLE001
        pass


def _is_chat(t):
    return t.get("type") == "page" and (t.get("url") or "").startswith(CHAT_PREFIX)


# ---------------------------------------------------------------- 探测

_PROBE_JS = ("JSON.stringify({e:!!document.querySelector('.ql-editor'),"
             "b:(document.body?document.body.innerText.slice(0,1200):''),"
             "t:(document.title||'')})")


def _probe_login(tab):
    """返回 (有输入框, 已登录)。

    2026-12-04 实测：原来只看 body 前 400 字符里有没有「用户」，新会话首页
    那段文字里没有，会误判未登录。改为多信号：出现扫码/登录提示才算未登录。
    """
    try:
        d = json.loads(tab.eval(_PROBE_JS) or "{}")
    except Exception:  # noqa: BLE001
        return False, False
    body = d.get("b") or ""
    has_editor = bool(d.get("e"))
    if not has_editor:
        return False, False
    # 明确的未登录信号
    if "扫码登录" in body or "登录后使用" in body or "请先登录" in body:
        return True, False
    # 已登录信号：侧栏用户标识 / 首页引导语 / 会话内容
    logged = ("用户" in body or "今天能帮你做什么" in body
              or "新建对话" in body or "AI 生图" in body)
    return True, logged


def _open_tab(tid, timeout=12):
    return cdp.Tab(cdp.ws_base() + tid, timeout=timeout)


def _tab(log):
    """复用「已登录」的元宝标签页；都不可用才新建。"""
    global _cached_tab_id
    tid = _load_tab_id()
    if tid:
        try:
            tab = _open_tab(tid)
            ok, logged = _probe_login(tab)
            if ok and logged:
                return tab, False
            tab.close()
        except Exception:  # noqa: BLE001
            pass
        _cached_tab_id = None

    try:
        cands = [t for t in cdp.targets() if _is_chat(t)]
    except Exception:  # noqa: BLE001
        cands = []
    for t in cands:
        try:
            tab = _open_tab(t["id"])
            ok, logged = _probe_login(tab)
            if ok and logged:
                _save_tab_id(t["id"])
                return tab, False
            tab.close()
        except Exception:  # noqa: BLE001
            continue

    t = cdp.new_tab(YUANBAO_URL)
    log("  元宝：新建标签页 %s" % t["id"][:8])
    _save_tab_id(t["id"])
    tab = _open_tab(t["id"], timeout=30)
    t0 = time.time()
    while time.time() - t0 < _LOAD_TIMEOUT:
        ok, _ = _probe_login(tab)
        if ok:
            break
        time.sleep(1)
    return tab, True


def _fresh_tab(log):
    """开一个全新的元宝标签页并等它就绪。脏状态（消息发送失败等）时用。

    2026-12-04 实测：不能用 _probe_login 判断新 tab——它加载慢时会误报
    「未登录」，但页面其实已登录（首页正常显示、编辑器可交互）。
    以 _wait_ready 为准。
    """
    try:
        t = cdp.new_tab(YUANBAO_URL)
    except Exception as e:  # noqa: BLE001
        log("  元宝：开新标签页失败 %s" % str(e)[:80])
        return None
    log("  元宝：改用新标签页 %s" % t["id"][:8])
    _save_tab_id(t["id"])
    try:
        tab = _open_tab(t["id"], timeout=30)
    except Exception as e:  # noqa: BLE001
        log("  元宝：连接新标签页失败 %s" % str(e)[:80])
        return None
    _wait_ready(tab, log)
    return tab


def _check_login(tab):
    ok, logged = _probe_login(tab)
    if not ok:
        raise RuntimeError("元宝输入框未出现（页面卡住或网络异常）")
    if not logged:
        raise RuntimeError("元宝未登录，请先在夸克里登录 yuanbao.tencent.com")


def _new_chat(tab, log):
    """点侧栏「新建对话」回到空会话（不整页刷新，省加载与登录态风险）。"""
    try:
        r = tab.eval(
            "(()=>{const b=document.querySelector('[aria-label=\"新建对话\"]')"
            "||document.querySelector('.yb-new-chat-entry__item');"
            "if(!b)return 'NONE';b.click();return 'CLICK'})()"
        )
    except Exception:  # noqa: BLE001
        r = "ERR"
    if r != "CLICK":
        log("  元宝：没找到「新建对话」，沿用当前会话")
        return
    # 2026-12-04 实测：只等 1.2s 不够——新会话的 React 上传链路还没挂上，
    # 此时 paste 会被静默丢弃（0 个 genUploadInfo 请求）。必须等页面真就绪。
    if not _wait_ready(tab, log):
        # 页面残留「消息发送失败」等脏状态时，paste 与上传全部会被卡住。
        # 整页导航到干净的首页会话，再等就绪。
        log("  元宝：页面状态不干净，整页刷新到新会话")
        try:
            tab.send("Page.navigate", url=YUANBAO_HOME)
        except Exception as e:  # noqa: BLE001
            log("  元宝：整页刷新失败 %s" % str(e)[:80])
            return
        time.sleep(3)
        _wait_ready(tab, log)


def _wait_ready(tab, log):
    """等输入区真正可交互：编辑器存在 + 可聚焦 + 内容为空 + 连续两次快照稳定。"""
    READY = r"""(()=>{
      const ed=document.querySelector('.ql-editor');
      if(!ed) return 'NO_EDITOR';
      if(ed.getAttribute('contenteditable')!=='true') return 'NOT_EDITABLE';
      if(!ed.isConnected) return 'DETACHED';
      const r=ed.getBoundingClientRect();
      if(r.width<50||r.height<10) return 'TOO_SMALL';
      if(document.body.innerText.includes('消息发送失败')) return 'SEND_FAILED';
      return 'READY';
    })()"""
    t0 = time.time()
    last = None
    stable = 0
    while time.time() - t0 < 20:
        try:
            st = tab.eval(READY)
        except Exception:  # noqa: BLE001
            st = "ERR"
        if st == "READY":
            stable = stable + 1 if st == last else 1
            if stable >= 3:      # 连续 3 次（约 0.6s）就绪才算稳
                return True
        else:
            stable = 0
        last = st
        time.sleep(0.25)
    log("  元宝：输入区未达稳定状态（最后=%s），继续尝试" % last)
    return False


# ---------------------------------------------------------------- 开关

_TOGGLE_JS = "(()=>!!document.querySelector('button[aria-label=\"AI 生图\"]'))()"


def _enable_image_mode(tab, log):
    """确保「AI 生图」开启。开启后开关从工具栏消失，换成芯片条。"""
    if not tab.eval(_TOGGLE_JS):
        return True
    r = tab.eval(
        "(()=>{const b=document.querySelector('button[aria-label=\"AI 生图\"]');"
        "if(!b)return 'NONE';b.click();return 'CLICK'})()"
    )
    if r == "NONE":
        return True
    for _ in range(12):
        time.sleep(0.8)
        if not tab.eval(_TOGGLE_JS):
            log("  元宝：已切到 AI 生图")
            return True
    log("  元宝：开关点了但界面没变，按已开启继续")
    return False


def _ensure_chat_mode(tab, log):
    """确保处于**普通对话模式**（不是 AI 生图模式）。

    2026-12-04 实测（决定性）：元宝在 AI 生图模式下**禁用 paste 上传链路**，
    同一张压缩图对照：
      对话模式   → thumbs=1, genUploadInfo=1  ✅
      AI 生图模式 → thumbs=0, genUploadInfo=0  ❌
    判定：button[aria-label="AI 生图"] 存在 = 对话模式；消失且出现 Hy Image = 生图模式。
    """
    if tab.eval(_TOGGLE_JS):
        return True
    # 处于生图模式：点芯片条上的「移除 AI 生图」回到对话模式
    r = tab.eval(
        "(()=>{const b=document.querySelector('button[aria-label=\"移除 AI 生图\"]');"
        "if(!b)return 'NONE';b.click();return 'CLICK'})()"
    )
    log("  元宝：当前在生图模式，点「移除 AI 生图」以传参考图（%s）" % r)
    for _ in range(12):
        time.sleep(0.8)
        if tab.eval(_TOGGLE_JS):
            log("  元宝：已回到对话模式")
            return True
    log("  元宝：未能回到对话模式，参考图可能传不上")
    return False


# ---------------------------------------------------------------- 输入/发送

def _fill(tab, text):
    tab.eval("(()=>{const e=document.querySelector('.ql-editor');e.focus();return 1})()")
    time.sleep(0.2)
    tab.send("Input.insertText", text=text)
    time.sleep(0.4)
    got = tab.eval("(()=>document.querySelector('.ql-editor').innerText.trim())()") or ""
    if not got:
        raise RuntimeError("元宝输入框写入失败")
    return got


# ---------------------------------------------------------------- 参考图上传
# 2026-12-04 实测结论（踩坑记录，勿回退）：
# 元宝的参考图上传是 React 受控组件，下面这些办法全部**无效**：
#   × DOM.setFileInputFiles 塞进 input.files —— files.length=1 但页面无反应
#   × 手动 dispatch input/change 事件 —— React 不认
#   × 真鼠标点「上传图片」按钮 —— 弹原生文件对话框，把 CDP 连接占死
#   × Page.setInterceptFileChooserDialog —— 收不到 fileChooserOpened 事件
#   × Input.dispatchDragEvent 带 files —— drop 不触发上传
# 唯一可行：向 .ql-editor **合成 paste 事件**（DataTransfer + 真实 File）。
# 实测会走完整真实链路：genUploadInfo → PUT userassets-up(COS) → download → asyncFileParse，
# 缩略图先出 blob: 再换成 hunyuan-prod COS 地址。注意：**只能 dispatch 一次**，
# 往多个 target 连发会把输入区状态搞乱、缩略图被清掉。
_PASTE_JS = r"""((b64,name,mime)=>{
  const bin=atob(b64); const arr=new Uint8Array(bin.length);
  for(let i=0;i<bin.length;i++) arr[i]=bin.charCodeAt(i);
  const file=new File([arr],name,{type:mime});
  const dt=new DataTransfer(); dt.items.add(file);
  const ed=document.querySelector('.ql-editor');
  if(!ed) return 'NO_EDITOR';
  ed.focus();
  const ev=new ClipboardEvent('paste',{clipboardData:dt,bubbles:true,cancelable:true});
  ed.dispatchEvent(ev);
  return 'PASTED';
})"""

# 认图判定：blob:/data: 缩略图 + 上传完成后换成的 COS 真实地址
_THUMBS_JS = r"""(()=>{
  const out=[];
  document.querySelectorAll('img').forEach(i=>{
    const s=i.src||'';
    if(i.naturalWidth<60) return;
    if(s.startsWith('blob:')||s.startsWith('data:')
       ||/hunyuan-prod|userassets|multimedia/i.test(s))
      out.push(s);
  });
  return JSON.stringify(out);
})()"""

_MIME = {".jpg": "image/jpeg", ".jpeg": "image/jpeg",
         ".png": "image/png", ".webp": "image/webp", ".gif": "image/gif"}

# paste 前的压缩阈值：超过就缩长边 + 转 JPEG（实测 4MB base64 元宝不认）
_PASTE_MAX_BYTES = 400 * 1024
_PASTE_MAX_EDGE = 1280
# 挂图后等 COS 上传 + asyncFileParse 收尾再发送，否则元宝会「消息发送失败」
_POST_UPLOAD_WAIT = 6


def _thumbs(tab):
    try:
        v = tab.eval(_THUMBS_JS)
        if isinstance(v, str):
            v = json.loads(v)
        return list(v or [])
    except Exception:  # noqa: BLE001
        return []


def _shrink_for_paste(path, log):
    """把参考图压到元宝 paste 能吃下的尺寸。

    2026-12-04 实测：3MB PNG（base64 后约 4MB）内联进 JS 表达式，paste 事件
    能 dispatch 成功但元宝页面不生成缩略图；80KB 的 jpg 则完全正常。
    所以超过阈值就缩长边 + 转 JPEG 再 paste。返回 (bytes, mime, name)。
    """
    raw = open(path, "rb").read()
    name = os.path.basename(path) or "ref.jpg"
    ext = os.path.splitext(path)[1].lower()
    if len(raw) <= _PASTE_MAX_BYTES:
        return raw, _MIME.get(ext, "image/jpeg"), name
    try:
        import io
        from PIL import Image
        im = Image.open(io.BytesIO(raw))
        im = im.convert("RGB")
        im.thumbnail((_PASTE_MAX_EDGE, _PASTE_MAX_EDGE))
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=85, optimize=True)
        out = buf.getvalue()
        log("  元宝：参考图 %s 压缩 %dKB → %dKB（%dx%d）" % (
            name, len(raw) // 1024, len(out) // 1024, im.width, im.height))
        base = os.path.splitext(name)[0] or "ref"
        return out, "image/jpeg", base + ".jpg"
    except Exception as e:  # noqa: BLE001
        log("  元宝：参考图 %s 压缩失败（%s），按原图尝试" % (name, str(e)[:60]))
        return raw, _MIME.get(ext, "image/jpeg"), name


def _upload_refs(tab, paths, log):
    """把本地参考图挂到元宝输入区。返回实际挂上的张数。失败抛错（不假装成功）。

    ⚠️ 2026-12-04 实测：**每张图只能 paste 一次，不要重试**。
    单次 paste 成功率很高（对照实验 3/3、连试 4/4），但失败后重发 paste 会把
    元宝输入区状态搞乱——之后无论怎么试都是 0 个 genUploadInfo 请求，
    表现为「参考图没看到缩略图」反复失败。所以宁可报错让上层 fallback。
    """
    paths = [str(p) for p in (paths or []) if p]
    if not paths:
        return 0

    base = set(_thumbs(tab))
    ok = 0
    for p in paths:
        try:
            raw, mime, name = _shrink_for_paste(p, log)
        except Exception as e:  # noqa: BLE001
            log("  元宝：读参考图失败 %s (%s)" % (os.path.basename(p), e))
            continue
        b64 = base64.b64encode(raw).decode()
        try:
            r = tab.eval("(%s)(%s,%s,%s)" % (
                _PASTE_JS, json.dumps(b64), json.dumps(name), json.dumps(mime)))
        except Exception as e:  # noqa: BLE001
            log("  元宝：paste 参考图异常 %s" % str(e)[:120])
            continue
        if r != "PASTED":
            log("  元宝：paste 未生效（%s）" % r)
            continue
        # 等这张图上传完成：新缩略图数量 > 已挂张数
        got = 0
        for _ in range(25):
            time.sleep(1)
            got = len([u for u in _thumbs(tab) if u not in base])
            if got > ok:
                break
        if got > ok:
            ok += 1
            log("  元宝：参考图 %d/%d 已挂上（%s）" % (ok, len(paths), name))
            time.sleep(1.5)  # 让 asyncFileParse 收尾，再挂下一张
        else:
            log("  元宝：参考图 %s 没看到缩略图（不重试，避免输入区状态错乱）" % name)

    if ok < len(paths):
        raise RuntimeError(
            "元宝生图：参考图只挂上 %d/%d 张，已中止以免出假图。"
            "可改用豆包/即梦/千问等支持参考图的引擎，或改用纯文生图。" % (ok, len(paths)))
    return ok


def _send(tab, log):
    ok = tab.eval(
        "(()=>{const b=document.querySelector('[aria-label=\"发送\"]');"
        "if(!b)return 'NONE';b.click();return 'CLICK'})()"
    )
    if ok != "NONE":
        log("  元宝：已点发送")
        return
    tab.eval("(()=>{document.querySelector('.ql-editor').focus();return 1})()")
    for t in ("keyDown", "keyUp"):
        tab.send("Input.dispatchKeyEvent", type=t, key="Enter", code="Enter",
                 windowsVirtualKeyCode=13, nativeVirtualKeyCode=13)
    log("  元宝：发送键没找到，改用回车")


# ---------------------------------------------------------------- 取图

# 1) 卡片上的原图地址；2) 兜底：资源记录里带 text2img 且不是缩略图的
_IMGS_JS = r"""(()=>{
  const out=[];
  document.querySelectorAll('[data-origin-url]').forEach(e=>{
    const u=e.getAttribute('data-origin-url');
    if(u&&/^https?:/.test(u)) out.push(u);
  });
  if(!out.length){
    try{
      performance.getEntriesByType('resource').forEach(r=>{
        const u=r.name||'';
        if(/hunyuan-prod.*text2img/.test(u) && !/thumbnail|imageMogr2/.test(u) && !/\.(webp)/i.test(u)){
          out.push(u);
        }
      });
    }catch(e){}
  }
  return JSON.stringify([...new Set(out)]);
})()"""

_EXPAND_JS = r"""(()=>{
  let n=0;
  document.querySelectorAll('.hyc-card-box-process-list__content__header-wrapper').forEach(s=>{
    if(s.getAttribute('data-status')==='false'){ s.click(); n++; }
  });
  return n;
})()"""


def _imgs(tab):
    try:
        return json.loads(tab.eval(_IMGS_JS) or "[]")
    except Exception:  # noqa: BLE001
        return []


def _tail(tab):
    try:
        return tab.eval("(()=>document.body.innerText.replace(/\\r/g,'').slice(-900))()") or ""
    except Exception:  # noqa: BLE001
        return ""


def _busy(tab):
    t = _tail(tab)
    return bool(re.search(r"正在生成|生成中|绘制中|排队|%", t))


# ---------------------------------------------------------------- 生成

def generate(log=None, prompt=None, n=1, timeout=240, refs=None):
    """生成 n 张原图，返回 URL 列表。refs = 本地参考图路径列表。"""
    log = log or _log_default
    n = max(1, min(int(n or 1), 4))
    tab, _created = _tab(log)
    try:
        _check_login(tab)
        if refs:
            # ⚠️ 2026-12-04 实测（决定性）：
            # 1) 元宝「AI 生图」模式下**禁用 paste 上传链路**（同一压缩图对照：
            #    对话模式 thumbs=1/genUploadInfo=1 ✅；生图模式 0/0 ❌）。
            # 2) 失败过的 paste 会污染该 tab，之后怎么试都是 0 个上传请求。
            # 所以带参考图时强制开**全新 tab**（天然是对话模式、状态干净），
            # 传完图再切生图模式发送。
            try:
                tab.close()
            except Exception:  # noqa: BLE001
                pass
            nt = _fresh_tab(log)
            if nt is not None:
                tab = nt
            _ensure_chat_mode(tab, log)
            _upload_refs(tab, refs, log)
            # 等 COS 上传 + asyncFileParse 收尾，否则发送会「消息发送失败」
            time.sleep(_POST_UPLOAD_WAIT)
        else:
            _new_chat(tab, log)
        _enable_image_mode(tab, log)

        base = set(_imgs(tab))
        _fill(tab, prompt)
        _send(tab, log)

        t0 = time.time()
        expanded = False
        err_hit = ""
        while time.time() - t0 < timeout:
            time.sleep(_TICK)
            cur = _imgs(tab)
            fresh = [u for u in cur if u not in base]
            if not fresh and not expanded:
                try:
                    if tab.eval(_EXPAND_JS):
                        expanded = True
                        log("  元宝：展开了折叠的结果列表")
                        time.sleep(1.5)
                        continue
                except Exception:  # noqa: BLE001
                    pass
            if fresh:
                # 等数量稳定，避免只拿到 1/4
                stable = 0
                while stable < 2 and time.time() - t0 < timeout + 40:
                    time.sleep(1.5)
                    now = [u for u in _imgs(tab) if u not in base]
                    if len(now) > len(fresh):
                        fresh, stable = now, 0
                    else:
                        stable += 1
                log("  元宝：出图 %d 张（%.0fs）" % (len(fresh), time.time() - t0))
                return fresh[:n]
            txt = _tail(tab)
            for hint in _ERR_HINTS:
                if hint in txt:
                    err_hit = hint
                    break
            if err_hit:
                break
        raise RuntimeError("元宝生成超时/失败%s" % ("（%s）" % err_hit if err_hit else ""))
    finally:
        try:
            tab.close()
        except Exception:  # noqa: BLE001
            pass


def ready():
    """探测：端口是否在听、元宝是否开着、是否登录。"""
    out = {"cdp": False, "tab": False, "logged_in": False, "chrome": None}
    try:
        out["chrome"] = cdp.version().get("Browser")
        out["cdp"] = True
    except Exception as e:  # noqa: BLE001
        out["error"] = str(e)
        return out
    try:
        cands = [t for t in cdp.targets() if _is_chat(t)]
    except Exception as e:  # noqa: BLE001
        out["error"] = str(e)
        return out
    out["tab"] = bool(cands)
    for t in cands:
        try:
            tab = _open_tab(t["id"])
            ok, logged = _probe_login(tab)
            tab.close()
            if ok and logged:
                out["logged_in"] = True
                _save_tab_id(t["id"])
                break
        except Exception as e:  # noqa: BLE001
            out["error"] = str(e)
    return out


if __name__ == "__main__":
    print(json.dumps(ready(), ensure_ascii=False, indent=1))
