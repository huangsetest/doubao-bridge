#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
浏览器桥接生图服务 (doubao-bridge)

把「bsk 驱动已登录 Chrome 里的豆包网页」包装成 OpenAI 兼容接口，
这样 Toonflow / 其它任何支持 /v1/images/generations 的客户端都能直接用。

接口:
  POST /v1/images/generations   {"model":"doubao-image","prompt":"...","n":1}
  GET  /v1/models
  GET  /files/<name>.png
  GET  /health

仅依赖 Python 标准库 + bsk CLI + 已登录豆包的 Chrome 扩展实例。
"""

import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
import base64
import contextlib
import uuid
import tempfile
import io

# 浏览器选择：browser.cfg 写 chrome → 驱动走 Chrome 9222；否则默认夸克 9333~9336。
# 必须在 import quark_cdp 之前设置（PORTS 在模块顶层读环境变量）。
try:
    _cfg = open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "browser.cfg"), encoding="utf-8").read().strip().lower()
    if _cfg == "chrome" and not os.environ.get("CDP_PORT"):
        os.environ["CDP_PORT"] = "9222"
except Exception:  # noqa: BLE001
    pass
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import baidu_driver
import hunyuan_driver
import jimeng_driver
import jimeng_video_driver
import qianwen_video_driver
import doubao_video_driver
import yuanbao_video_driver
import xiaoyunque_video_driver
import kling_video_driver
import runow_video_driver
import rhai_video_driver
import vidu_driver
import libtv_driver
import elevenlabs_driver
import dola_video_driver
import xiangongyun_video_driver
import qwen_driver
import wan_driver
import wan27_driver
import runow_driver
import rhai_driver

BSK = os.environ.get("DOUBAO_BSK_BIN", r"C:\Users\Administrator\.local\bin\bsk.exe")
INSTANCE = os.environ.get("DOUBAO_BSK_INSTANCE", "e599e111")
CHAT_URL = "https://www.doubao.com/chat/?from_login=1"
CHAT_NEW_URL = "https://www.doubao.com/chat/"
PORT = int(os.environ.get("DOUBAO_BRIDGE_PORT", "8095"))


def _default_base_dir():
    """源码运行时 = 本文件所在目录；打包成 exe 后 = exe 所在目录。"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


BASE_DIR = Path(os.environ.get("DOUBAO_BRIDGE_DIR", _default_base_dir()))
IMAGE_DIR = BASE_DIR / "images"
LOG_FILE = BASE_DIR / "bridge.log"

GEN_TIMEOUT = int(os.environ.get("DOUBAO_GEN_TIMEOUT", "240"))
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/152.0.0.0 Safari/537.36")

# 生成并发控制。
#
# 历史：一把全局 GEN_LOCK 卡住所有引擎 —— 点「元宝生视频」再点「即梦生视频」，
# 第二个请求会被静默排队（最多等到第一个 900s 超时），看起来就是「不能同时点」。
#
# 现在改成「按站点分锁」：
#   - 同一个站点共用一个锁（元宝图 + 元宝视频、千问图 + 千问视频），否则两个任务抢同一个页面；
#   - 不同站点可以并行（元宝视频 + 即梦视频 各占一个 tab，互不干扰）。
# 另有总并发闸门 MAX_CONCURRENT，避免一次开太多重量级视频页把浏览器拖死。
# 需要退回老行为（全部串行）时设 BRIDGE_GEN_SERIAL=1。
GEN_LOCK = threading.Lock()          # 兼容：聊天/bsk 等单会话路径仍用它
SERIAL_ALL = str(os.environ.get("BRIDGE_GEN_SERIAL", "")).lower() in ("1", "true", "yes", "on")
try:
    MAX_CONCURRENT = max(1, int(os.environ.get("BRIDGE_MAX_CONCURRENT", "2")))
except ValueError:
    MAX_CONCURRENT = 2
_GEN_SEM = threading.BoundedSemaphore(MAX_CONCURRENT)
_SITE_LOCKS: dict = {}
_SITE_LOCKS_GUARD = threading.Lock()


def _log_quiet(msg):
    """日志函数可能在模块后面才定义；这里只做兜底，绝不让日志影响生成。"""
    try:
        log(msg)
    except Exception:
        pass


def _site_lock(site):
    with _SITE_LOCKS_GUARD:
        lk = _SITE_LOCKS.get(site)
        if lk is None:
            lk = _SITE_LOCKS[site] = threading.Lock()
        return lk


@contextlib.contextmanager
def gen_slot(site):
    """按站点排队：同站点串行，跨站点并行，总并发不超过 MAX_CONCURRENT。"""
    if SERIAL_ALL:
        with GEN_LOCK:
            yield
        return
    # 顺序很关键：先站点锁、后全局名额。
    # 反过来的话，同站点排队的那几个任务会先占住并发名额再干等站点锁，
    # 名额被"空转占着"，别的站点想并行也进不来（视频一跑就是几百秒，尤其致命）。
    lk = _site_lock(site)
    t_site = time.time()
    lk.acquire()
    site_wait = time.time() - t_site
    try:
        t_sem = time.time()
        _GEN_SEM.acquire()
        sem_wait = time.time() - t_sem
        if site_wait > 2:
            _log_quiet("  [%s] 同站点排队 %.0fs（该站点同一时刻只跑一个任务）"
                       % (site, site_wait))
        if sem_wait > 2:
            _log_quiet("  [%s] 总并发已满（%d），等待 %.0fs"
                       % (site, MAX_CONCURRENT, sem_wait))
        try:
            yield
        finally:
            _GEN_SEM.release()
    finally:
        lk.release()

# bsk daemon 状态缓存：(时间戳, 是否就绪, 是否正在探测)
_DAEMON_CACHE = (0.0, False, False)
_DAEMON_LOCK = threading.Lock()

PICK_IMG_JS = (
    "(()=>{const i=[...document.querySelectorAll('img')]"
    ".filter(x=>x.naturalWidth>800&&(x.src||'').indexOf('rc_gen_image')>=0)"
    ".map(x=>x.src);return JSON.stringify(i.slice(0,8))})()"
)
# 送提示词之前先记录页面上已有的成品图，之后只认新出现的
BASELINE_JS = (
    "(()=>{const i=[...document.querySelectorAll('img')]"
    ".filter(x=>(x.src||'').indexOf('rc_gen_image')>=0).map(x=>x.src.slice(0,120));"
    "return JSON.stringify(i)})()"
)
PAGE_TEXT_JS = "(()=>document.body.innerText.slice(0,3000))()"

# 坐标点击会被页面上浮的「Agent 正在控制」提示挡住，改用 JS 派发事件点发送
SEND_JS = (
    "(()=>{const b=[...document.querySelectorAll('button')]"
    ".find(x=>x.getAttribute('aria-label')==='发送');"
    "if(!b)return 'NO_SEND';"
    "for(const t of ['pointerdown','mousedown','pointerup','mouseup','click'])"
    "{b.dispatchEvent(new MouseEvent(t,{bubbles:true,cancelable:true,view:window}))}"
    "return 'SENT'})()"
)
# 兜底：在编辑器里派发 Enter
ENTER_JS = (
    "(()=>{const e=document.querySelector('[contenteditable=\"true\"]');"
    "if(!e)return 'NO_EDITOR';e.focus();"
    "e.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',code:'Enter',keyCode:13,which:13,bubbles:true,cancelable:true}));"
    "return 'ENTER'})()"
)
# 输入框是否已清空（清空 = 已提交）
BOX_EMPTY_JS = (
    "(()=>{const e=document.querySelector('[contenteditable=\"true\"]');"
    "return e?String((e.innerText||'').trim().length):'-1'})()"
)

ERR_HINTS = [
    "当前服务访问频繁",
    "系统繁忙",
    "生成失败",
    "内容不合规",
    "请稍后重试",
]

# ---- 聊天 ----
# 豆包对话消息容器的 data-testid，最后一条即 AI 回复
MSG_JS = (
    "(()=>{const n=[...document.querySelectorAll('[data-testid=\"message_text_content\"]')];"
    "return JSON.stringify({count:n.length,"
    "last:(n.length?((n[n.length-1].innerText||n[n.length-1].textContent)||''):'').trim()})})()"
)
MAX_CHAT_CHARS = int(os.environ.get("DOUBAO_MAX_CHAT_CHARS", "5000"))
SYSTEM_BUDGET = int(os.environ.get("DOUBAO_SYSTEM_BUDGET", "2200"))
CHAT_TIMEOUT = int(os.environ.get("DOUBAO_CHAT_TIMEOUT", "180"))


def log(msg):
    """写日志。stdout 可能已失效（pythonw / 管道断开 / GBK 编码），
    任何输出异常都不能影响请求处理。"""
    line = time.strftime("[%Y-%m-%d %H:%M:%S] ") + str(msg)
    try:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()
    except Exception:  # noqa: BLE001
        pass
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:  # noqa: BLE001
        pass


# 关键：bridge 是「无控制台」进程（计划任务/pythonw 拉起）。此时再调 console 程序
# (bsk.exe) 而不加 CREATE_NO_WINDOW，Windows 会给子进程**新分配一个控制台窗口**，
# 于是每调一次 bsk 就闪一次黑框。/health 里会调 bsk，所以变成每 20 秒闪一次。
NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def bsk(args, timeout=120):
    """执行一条 bsk 命令，返回 (returncode, 输出)。"""
    env = os.environ.copy()
    env["BSK_AUTO_START"] = "0"
    try:
        p = subprocess.run(
            [BSK] + args,
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=timeout, env=env,
            creationflags=NO_WINDOW,
        )
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except subprocess.TimeoutExpired:
        return -9, "bsk command timeout: " + " ".join(args)
    except Exception as e:  # noqa: BLE001
        return -1, "bsk command failed: %s" % e


def daemon_ready(cached_only=False, force=False):
    """探测 bsk daemon。cached_only=True 时只返回 20 秒内的缓存结果，绝不阻塞。

    /health 必须秒回：老版本在这里同步跑 bsk（最长 20s），看门狗 6s 超时后
    就判定「服务死了」并反复拉起新 bridge —— 既闪黑框又留下僵尸进程。
    """
    global _DAEMON_CACHE
    now = time.time()
    with _DAEMON_LOCK:
        ts, val, busy = _DAEMON_CACHE
        if not force and now - ts < 20:
            return val
        if cached_only or busy:
            return val
        _DAEMON_CACHE = (ts, val, True)
    ok = False
    try:
        code, out = bsk(["status", "--json"], timeout=20)
        ok = code == 0 and '"daemon_version"' in out
    except Exception:  # noqa: BLE001
        ok = False
    with _DAEMON_LOCK:
        _DAEMON_CACHE = (time.time(), ok, False)
    return ok


def ensure_daemon():
    if daemon_ready(force=True):
        return True
    log("daemon 未就绪，尝试启动…")
    env = os.environ.copy()
    env["BSK_AUTO_START"] = "0"
    subprocess.Popen(
        [BSK, "daemon", "start", "--foreground"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=NO_WINDOW,
    )
    for _ in range(20):
        time.sleep(1)
        if daemon_ready(force=True):
            log("daemon 已就绪")
            return True
    log("daemon 启动失败")
    return False


def start_session():
    code, out = bsk(["session", "start", "--browser", INSTANCE, "--json"], timeout=60)
    m = re.search(r'"session_id"\s*:\s*"([^"]+)"', out)
    if code != 0 or not m:
        raise RuntimeError("创建浏览器会话失败: %s" % out.strip()[:300])
    return m.group(1)


def stop_session(sid):
    bsk(["session", "stop", sid], timeout=60)


def snapshot(sid):
    code, out = bsk(["snapshot", "--session", sid], timeout=90)
    return out


def find_textbox(snap):
    m = re.search(r'(@e\d+)\s+textbox\s+"', snap)
    if m:
        return m.group(1)
    m = re.search(r'(@e\d+)\s+button\s+"发消息', snap)
    return m.group(1) if m else None


def find_send_button(snap):
    m = re.search(r'(@e\d+)\s+button\s+"(?:发送|发 送)"', snap)
    return m.group(1) if m else None


def _clean(out):
    """剥掉 bsk 的升级提示等噪声行。"""
    keep = [l for l in out.splitlines() if l.strip() and not l.startswith("A new bsk version")]
    return "\n".join(keep).strip()


def evaluate(sid, js):
    code, out = bsk(["evaluate", js, "--session", sid], timeout=60)
    clean = _clean(out)
    return clean.splitlines()[0].strip() if clean else ""


def evaluate(sid, js, first=True):
    code, out = bsk(["evaluate", js, "--session", sid], timeout=60)
    clean = _clean(out)
    if not clean:
        return ""
    return clean.splitlines()[0].strip() if first else clean


RATIO_RE = re.compile(r"[（(]\s*画面比例\s*([^）)]+)[）)]")
# 画布占位符 {{ref 1}} / {{ ref 2 }}：Toonflow 自己的引用语法，网页端完全不认识，
# 原样发过去会被当成乱码文字写进画面。这里换成「第1张图」这种自然语言。
REF_TAG_RE = re.compile(r"\{\{\s*ref\s*(\d+)\s*\}\}", re.I)


def humanize_refs(prompt):
    """把 {{ref N}} 换成网页能读懂的「第N张图」。"""
    return REF_TAG_RE.sub(lambda m: "第%s张图" % m.group(1), prompt or "")


def clean_prompt(raw, limit=400):
    """Toonflow 会把节点上的参考文档全文拼进 prompt（可能上万字），
    豆包网页处理不了，会把它当写稿任务，导致根本不出图。
    这里只保留主描述，比例提示单独带到末尾。
    limit：不同引擎容忍度不同（豆包 400，千问/混元 1200）。"""
    p = raw or ""
    ratio = ""
    m = RATIO_RE.search(p)
    if m:
        ratio = m.group(1).strip()
    # 去掉「参考 N：」以及后面的整段参考资料
    p = re.sub(r"\n\s*参考\s*\d+\s*[:：][\s\S]*$", "", p)
    p = RATIO_RE.sub("", p)
    p = re.sub(r"[─━—_=]{3,}", " ", p)
    p = re.sub(r"\s*\n\s*", " ", p).strip()
    if len(p) > limit:
        p = p[:limit].rstrip("，,、 ")
    if ratio:
        p = "%s（画面比例 %s）" % (p, ratio)
    return p or raw.strip()[:limit]


def download(url, referer=None):
    # data: URI（即梦新图是页面本地 blob，驱动已在页面内转成 base64）
    if url.startswith("data:"):
        _head, _sep, _b64 = url.partition(",")
        data = base64.b64decode(_b64)
    else:
        if not referer:
            if "qianwen" in url or "quark" in url:
                referer = "https://create.qianwen.com/"
            else:
                referer = "https://www.doubao.com/"
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": referer})
        with urllib.request.urlopen(req, timeout=180) as r:
            data = r.read()
    if not data or len(data) < 20000:
        raise RuntimeError("下载到的图片无效（%d 字节）" % len(data))
    if data[:4] == b"RIFF":
        ext = ".webp"
    elif data[:8] == b"\x89PNG\r\n\x1a\n":
        ext = ".png"
    elif data[:2] == b"\xff\xd8":
        ext = ".jpg"
    else:
        ext = ".png"
    name = uuid.uuid4().hex + ext
    IMAGE_DIR.mkdir(parents=True, exist_ok=True)
    (IMAGE_DIR / name).write_bytes(data)
    return name, len(data)


def generate_one(prompt):
    """驱动浏览器生成一张图，返回图片 URL。"""
    if not ensure_daemon():
        raise RuntimeError("bsk daemon 不可用，无法驱动浏览器")

    prompt = clean_prompt(prompt)
    sid = start_session()
    log("session=%s prompt=%s" % (sid, prompt[:60]))
    try:
        bsk(["navigate", CHAT_URL, "--session", sid], timeout=90)
        time.sleep(2)

        box = None
        snap = ""
        for _ in range(20):
            snap = snapshot(sid)
            if "登录" in snap and "发消息" not in snap:
                raise RuntimeError("豆包未登录（该浏览器实例登录态失效），请先在 Chrome 里登录 doubao.com")
            box = find_textbox(snap)
            if box:
                break
            time.sleep(1)
        if not box:
            raise RuntimeError("找不到豆包输入框，页面可能未加载完成")

        code, out = bsk(["fill", box, "--value", prompt, "--session", sid], timeout=90)
        if code != 0:
            raise RuntimeError("输入提示词失败: %s" % out.strip()[:200])

        time.sleep(1)
        snap = snapshot(sid)
        btn = find_send_button(snap)

        # 记录页面已有的成品图，避免把上一轮的旧图当成这次结果
        baseline = set()
        try:
            m0 = re.search(r"\[[\s\S]*\]", evaluate(sid, BASELINE_JS, first=False))
            if m0:
                baseline = {str(x)[:120] for x in json.loads(m0.group(0))}
        except Exception:  # noqa: BLE001
            baseline = set()
        log("基线图 %d 张" % len(baseline))

        sent = False
        # 首选 JS 派发点击（坐标点击会被「Agent 正在控制」浮层挡住）
        r1 = evaluate(sid, SEND_JS)
        time.sleep(3)
        left = evaluate(sid, BOX_EMPTY_JS)
        if "SENT" in r1 and left.strip() in ("0", "1", "2"):
            sent = True
        if not sent and btn:
            bsk(["click", btn, "--session", sid], timeout=60)
            time.sleep(3)
            left = evaluate(sid, BOX_EMPTY_JS)
            sent = left.strip() in ("0", "1", "2")
        if not sent:
            evaluate(sid, ENTER_JS)
            time.sleep(3)
            left = evaluate(sid, BOX_EMPTY_JS)
            sent = left.strip() in ("0", "1", "2")
        if not sent:
            raise RuntimeError("消息发送失败（发送按钮点击无效，输入框仍有内容）")
        log("已发送，等待生图…")

        deadline = time.time() + GEN_TIMEOUT
        last_err = ""
        tick = 0
        while time.time() < deadline:
            time.sleep(3)
            tick += 1
            raw = evaluate(sid, PICK_IMG_JS, first=False)
            try:
                m0 = re.search(r"\[[\s\S]*\]", raw)
                cands = json.loads(m0.group(0)) if m0 else []
            except Exception:  # noqa: BLE001
                cands = []
            for src in cands:
                if not isinstance(src, str):
                    continue
                if str(src)[:120] in baseline:
                    continue
                m = re.search(r'https://[^\s"\']+rc_gen_image[^\s"\']+', src)
                if m:
                    return m.group(0)
            if tick % 4 == 0:  # 每 12 秒看一次页面是否报错
                text = evaluate(sid, PAGE_TEXT_JS)
                for hint in ERR_HINTS:
                    if hint in text:
                        last_err = hint
                        break
                if last_err:
                    break
        raise RuntimeError("生成超时或失败%s" % ("（%s）" % last_err if last_err else ""))
    finally:
        stop_session(sid)


def generate(prompt, n=1, images=None):
    """豆包网页版生图 —— 裸 CDP 直连（bsk 0.6.0 在夸克上 fill/evaluate 全报
    shared page control or observation changed，只能绕开）。

    images：参考图（data URI / http 地址 / 本地路径），最多 3 张。
    豆包网页会把上传的图按顺序编号为「图片 1/2/3」，所以提示词里的
    {{ref N}} 会先换成「第N张图」，否则网页只会把它当乱码文字画进画面。
    """
    import doubao_cdp_driver
    raw = humanize_refs(prompt)
    m = RATIO_RE.search(raw or "")
    ratio = (m.group(1).strip() if m else "")
    if ratio not in ("1:1", "4:3", "3:4", "16:9", "9:16", "3:2", "2:3"):
        ratio = None
    prompt = clean_prompt(raw)
    refs = _materialize_refs(images, limit=3) if images else []
    if refs:
        log("  豆包：参考图 %d 张" % len(refs))
    urls = []
    with gen_slot('doubao'):
        for i in range(max(1, min(n, 4))):
            srcs = doubao_cdp_driver.generate(
                prompt, timeout=int(os.environ.get("DOUBAO_GEN_TIMEOUT", "300")),
                refs=refs or None, ratio=ratio)
            src = srcs[0]
            name, size = download(src, "https://www.doubao.com/")
            log("saved %s (%d bytes)" % (name, size))
            urls.append("http://127.0.0.1:%d/files/%s" % (PORT, name))
            if i + 1 < n:
                time.sleep(2)
    return urls



# ---------------------------------------------------------------- 千问

_qwen_sid = None
QWEN_LOGIN_HINT = "立即登录"


def qwen_session():
    """复用同一个千问标签页，避免每次重新导航丢设置。"""
    global _qwen_sid
    if not ensure_daemon():
        raise RuntimeError("bsk daemon 不可用，无法驱动浏览器")
    if _qwen_sid:
        try:
            if "ok" in evaluate(_qwen_sid, "(()=>'ok')()"):
                return _qwen_sid
        except Exception:  # noqa: BLE001
            pass
        log("千问会话失效，重建…")
        _qwen_sid = None
    sid = start_session()
    bsk(["navigate", qwen_driver.QWEN_URL, "--session", sid], timeout=120)
    time.sleep(4)
    txt = evaluate(sid, "(()=>document.body.innerText.slice(0,800))()") or ""
    if QWEN_LOGIN_HINT in txt and "图片生成" not in txt:
        stop_session(sid)
        raise RuntimeError("千问未登录，请先在 Chrome 里登录 create.qianwen.com")
    _qwen_sid = sid
    return sid


def _materialize_refs(images, limit=3):
    """把参考图（data URI / http 地址）落到本地临时文件，供浏览器上传。"""
    out = []
    tmp = Path(tempfile.gettempdir()) / "qwen_refs"
    tmp.mkdir(parents=True, exist_ok=True)
    for i, item in enumerate((images or [])[:limit]):
        try:
            if isinstance(item, dict):
                raw = item.get("data") or item.get("url") or ""
                mime = item.get("mime") or "image/png"
            else:
                raw, mime = str(item), "image/png"
            if not raw:
                continue
            if raw.startswith("data:"):
                head, b64 = raw.split(",", 1)
                if ";" in head:
                    mime = head[5:].split(";")[0] or mime
                data = base64.b64decode(b64)
            elif raw.startswith("http://") or raw.startswith("https://"):
                req = urllib.request.Request(raw, headers={"User-Agent": UA})
                with urllib.request.urlopen(req, timeout=60) as r:
                    data = r.read()
            else:
                fp = Path(raw)
                if not fp.exists():
                    continue
                data = fp.read_bytes()
            ext = "png" if "png" in mime else ("webp" if "webp" in mime else "jpg")
            fp = tmp / ("ref%d_%s.%s" % (i, uuid.uuid4().hex[:8], ext))
            fp.write_bytes(data)
            out.append(str(fp))
        except Exception as e:  # noqa: BLE001
            log("  参考图准备失败(%d): %s" % (i, e))
    return out


def generate_qwen_images(prompt, n=1, images=None):
    prompt = clean_prompt(prompt)
    m = RATIO_RE.search(prompt)
    ratio = (m.group(1).strip() if m else "9:16")
    if ratio not in ("1:1", "4:3", "3:4", "16:9", "9:16", "2:3", "3:2"):
        ratio = "9:16"
    refs = _materialize_refs(images)
    if refs:
        log("  参考图 %d 张" % len(refs))
    urls = []
    driver = os.environ.get("QWEN_DRIVER", "cdp").lower()
    cdp = None
    if driver == "cdp":
        # CDP 直连：绕开 bsk 在夸克上的 context/observation 冲突
        # ⚠️ 只用同目录下的 cdp_qwen.py（已随仓库分发）。
        #    历史上这里指向 C:\Users\Administrator\WorkBuddy\toonflow-storyboard-pipeline\scripts，
        #    别的机器上不存在 → 千问会静默回退 bsk，所以必须去掉外部依赖。
        try:
            _here = os.path.dirname(os.path.abspath(__file__))
            if _here not in sys.path:
                sys.path.insert(0, _here)
            import cdp_qwen as cdp
            log("  千问走 CDP 直连")
        except Exception as e:  # noqa: BLE001
            log("  CDP 不可用(%s)，回退 bsk" % e)
            cdp = None
            driver = "bsk"
    with gen_slot('qianwen'):
        for i in range(max(1, min(n, 4))):
            if driver == "cdp" and cdp is not None:
                src = cdp.generate_qwen(prompt, ratio=ratio, refs=refs, log=log,
                                        timeout=int(os.environ.get("QWEN_TIMEOUT", "900")))
            else:
                src = qwen_driver.generate_qwen(bsk, qwen_session(), evaluate, log, prompt,
                                                ratio=ratio, refs=refs)
            if not src:
                log("千问未取到图片 URL，跳过本次")
                continue
            name, size = download(src)
            log("千问 saved %s (%d bytes)" % (name, size))
            urls.append("http://127.0.0.1:%d/files/%s" % (PORT, name))
            if i + 1 < n:
                time.sleep(2)
    return urls


# ---------------------------------------------------------------- 混元（元宝）

def hunyuan_ready():
    """探测混元通道：夸克 CDP 端口 + 元宝登录态。"""
    try:
        return hunyuan_driver.ready()
    except Exception as e:  # noqa: BLE001
        return {"cdp": False, "error": str(e)}


def generate_hunyuan_images(prompt, n=1, images=None):
    """元宝网页版：生图。支持参考图（AI 生图模式，CDP 挂 input，上限 3 张）。"""
    prompt = clean_prompt(prompt, limit=1200)
    refs = _materialize_refs(images, limit=3) if images else []
    if refs:
        log("  元宝：参考图 %d 张" % len(refs))
    urls = []
    with gen_slot('yuanbao'):
        left = max(1, min(int(n or 1), 4))
        while left > 0:
            batch = hunyuan_driver.generate(
                log=log, prompt=prompt, n=left, refs=refs or None,
                timeout=int(os.environ.get("HUNYUAN_GEN_TIMEOUT", "240")))
            for src in batch:
                name, size = download(src, "https://yuanbao.tencent.com/")
                log("混元 saved %s (%d bytes)" % (name, size))
                urls.append("http://127.0.0.1:%d/files/%s" % (PORT, name))
                left -= 1
                if left <= 0:
                    break
            if not batch:
                break
    return urls


# ---------------------------------------------------------------- 即梦 / 百度

def jimeng_ready():
    try:
        return jimeng_driver.ready()
    except Exception as e:  # noqa: BLE001
        return {"cdp": False, "error": str(e)}


def generate_jimeng_images(prompt, n=1, images=None):
    """即梦网页版：图片生成。支持参考图（拖拽上传，上限 6 张）。

    ⚠️ 即梦的参考图只能靠**一次性拖多个 File** 塞进去（点 + 弹上传面板那条路点不出
    file chooser），实现见 jimeng_driver._refs_js。
    """
    raw = humanize_refs(prompt)
    # 比例优先取提示词里的「画面比例 9:16」，其次环境变量，最后默认 9:16。
    # 以前只读 JIMENG_RATIO，节点上换成 1:1 也不生效。
    _m = RATIO_RE.search(raw or "")
    ratio = (_m.group(1).strip() if _m else "")
    if ratio not in ("1:1", "4:3", "3:4", "16:9", "9:16", "3:2", "2:3"):
        ratio = os.environ.get("JIMENG_RATIO", "9:16")
    prompt = clean_prompt(raw, limit=1200)
    refs = _materialize_refs(images, limit=6) if images else []
    if refs:
        log("  即梦：参考图 %d 张" % len(refs))
    urls = []
    with gen_slot('jimeng'):
        left = max(1, min(int(n or 1), 4))
        while left > 0:
            batch = jimeng_driver.generate(
                prompt,
                ratio=ratio,
                timeout=int(os.environ.get("JIMENG_GEN_TIMEOUT", "420")),
                refs=refs or None,
                log=log)
            for src in batch:
                name, size = download(src, "https://jimeng.jianying.com/")
                log("即梦 saved %s (%d bytes)" % (name, size))
                urls.append("http://127.0.0.1:%d/files/%s" % (PORT, name))
                left -= 1
                if left <= 0:
                    break
            if not batch:
                break
    return urls


# ---------------------------------------------------------------- 视频生成
# 网页端的视频能力统一走 /v1/videos/generations，产物落在同一个静态目录，
# /files/<name> 按扩展名返回 mp4 的 content-type。
VIDEO_ENGINES = ("jimeng", "qianwen", "doubao", "hunyuan", "xiaoyunque")
VIDEO_LABEL = {"jimeng": "即梦", "qianwen": "千问", "doubao": "豆包",
               "hunyuan": "元宝", "xiaoyunque": "小云雀", "kling": "可灵",
               "runowVideo": "Runow", "rhaiVideo": "Runow国际站",
               "viduVideo": "Vidu", "libtvVideo": "LibTV",
               "xiangongyunVideo": "仙宫云H3", "dolaVideo": "dola"}
VIDEO_ORDER = ("jimeng", "qianwen", "doubao", "hunyuan", "xiaoyunque",
               "kling", "runowVideo", "rhaiVideo", "viduVideo", "libtvVideo",
               "xiangongyunVideo")


def save_video(data, ext, engine):
    """把视频字节落盘，返回文件名。"""
    ext = (ext or "mp4").lstrip(".")
    name = "%s_%s_%s.%s" % (engine, time.strftime("%Y%m%d_%H%M%S"),
                            uuid.uuid4().hex[:6], ext)
    (IMAGE_DIR / name).write_bytes(data)
    return name


def _video_urls(outs, engine):
    urls = []
    for data, ext in outs:
        name = save_video(data, ext, engine)
        log("%s 视频 saved %s (%.2f MB)"
            % (VIDEO_LABEL.get(engine, engine), name, len(data) / 1048576.0))
        urls.append("http://127.0.0.1:%d/files/%s" % (PORT, name))
    return urls


def _video_prompt(prompt, limit=800):
    """视频提示词：保留「第N张图」的说法（模型看得见图），只做长度与杂质清理。"""
    return clean_prompt(humanize_refs(prompt), limit=limit)


def generate_jimeng_video(prompt, images=None, duration=5, ratio="9:16",
                          resolution="720P"):
    """即梦视频：首帧/尾帧靠拖拽上传（见 jimeng_video_driver）。"""
    p = _video_prompt(prompt)
    refs = _materialize_refs(images, limit=2) if images else []
    if refs:
        log("  即梦视频：参考帧 %d 张" % len(refs))
    with gen_slot('jimeng'):
        outs = jimeng_video_driver.generate_video(
            p, refs=refs or None, duration=duration, ratio=ratio,
            resolution=resolution,
            timeout=int(os.environ.get("JIMENG_VIDEO_TIMEOUT", "900")),
            log=log)
    return _video_urls(outs, "jimeng")


# Toonflow model id -> 千问网页模型精确名（驱动按精确名选，'Wan 3.0' ≠ 'Wan 3.0 Prime'）
QWEN_MODEL_MAP = {
    "qianwen-wan3": "Wan 3.0",
    "qianwen-wan3-prime": "Wan 3.0 Prime",
    "qianwen-happyhorse": "HappyHorse 1.1",
    "qianwen-seedance": "Seedance 2.5",
    "qianwen-seedance-flash": "Seedance 2.5 Flash",
}


def generate_qianwen_video(prompt, images=None, duration=5, ratio="9:16",
                           resolution="720P", model=None):
    """千问视频：@图片N 引用语法（见 qianwen_video_driver）。"""
    p = _video_prompt(prompt)
    refs = _materialize_refs(images, limit=2) if images else []  # 首尾帧 2 张
    if refs:
        log("  千问视频：参考图 %d 张" % len(refs))
    want_model = QWEN_MODEL_MAP.get((model or "").strip().lower(), "")
    with gen_slot('qianwen'):
        outs = qianwen_video_driver.generate_video(
            p, refs=refs or None, duration=duration, ratio=ratio,
            resolution=resolution, model=want_model,
            timeout=int(os.environ.get("QWEN_VIDEO_TIMEOUT", "900")),
            log=log)
    return _video_urls(outs, "qianwen")


# Toonflow model id -> 豆包网页模型精确名（页面下拉首行精确匹配，
# 'Seedance 2.0' 是 'Seedance 2.0 Fast'/'Seedance 2.0 Mini' 的前缀，不能前缀匹配）
DOUBAO_MODEL_MAP = {
    "doubao-seedance-2-0-mini": "Seedance 2.0 Mini",
    "doubao-seedance-2-0-fast": "Seedance 2.0 Fast",
    "doubao-seedance-2-0": "Seedance 2.0",
    "doubao-seedance-2-5-flash": "Seedance 2.5 Flash",
    "doubao-seedance-2-5": "Seedance 2.5",
}


def generate_doubao_video(prompt, images=None, duration=5, ratio="9:16",
                          resolution="720P", model=None):
    """豆包视频：图生视频（对话式，需要二次确认脚本）。"""
    p = _video_prompt(prompt)
    refs = _materialize_refs(images, limit=4) if images else []  # 多图参考（上限4）
    want_model = DOUBAO_MODEL_MAP.get((model or "").strip().lower(), "")
    with gen_slot('doubao'):
        outs = doubao_video_driver.generate_video(
            prompt=p, refs=refs or None, duration=duration, ratio=ratio,
            model=want_model,
            timeout=int(os.environ.get("DOUBAO_VIDEO_TIMEOUT", "900")),
            log=log)
    return _video_urls(outs, "doubao")


def generate_hunyuan_video(prompt, images=None, duration=5, ratio="9:16",
                           resolution="720P"):
    """元宝视频：AI 创作（图生视频）。"""
    p = _video_prompt(prompt)
    refs = _materialize_refs(images, limit=1) if images else []
    with gen_slot('yuanbao'):
        outs = yuanbao_video_driver.generate_video(
            prompt=p, refs=refs or None, duration=duration, ratio=ratio,
            timeout=int(os.environ.get("YUANBAO_VIDEO_TIMEOUT", "900")),
            log=log)
    return _video_urls(outs, "hunyuan")


def generate_xiaoyunque_video(prompt, images=None, duration=5, ratio="9:16",
                              resolution="720P", model=None, mode=None):
    """小云雀视频：Agent 对话式（CLI 需会员，走网页）。"""
    p = _video_prompt(prompt)
    refs = _materialize_refs(images, limit=4) if images else []
    with gen_slot('xiaoyunque'):
        outs = xiaoyunque_video_driver.generate_video(
            p, refs=refs or None, duration=duration, ratio=ratio,
            resolution=resolution, model=(model or "").strip(),
            mode=(mode or "").strip() or "reference",
            timeout=int(os.environ.get("XYQ_VIDEO_TIMEOUT", "900")),
            log=log)
    return _video_urls(outs, "xiaoyunque")


def generate_kling_video(prompt, images=None, duration=5, ratio="9:16",
                         resolution="720P"):
    """可灵视频：klingai.com/app，参考图直塞 el-upload input。"""
    p = _video_prompt(prompt)
    refs = _materialize_refs(images, limit=1) if images else []
    if refs:
        log("  可灵视频：参考图 %d 张" % len(refs))
    with gen_slot('kling'):
        outs = kling_video_driver.generate_video(
            p, refs=refs or None, duration=int(duration or 5), ratio=ratio,
            resolution=resolution,
            timeout=int(os.environ.get("KLING_VIDEO_TIMEOUT", "900")),
            log=log)
    return _video_urls(outs, "kling")


def generate_runow_video(prompt, images=None, duration=10, ratio="9:16",
                         resolution="768P"):
    """Runow 视频：runninghub.cn 免费 Minimax H3-RH增强版。"""
    p = _video_prompt(prompt)
    refs = _materialize_refs(images, limit=3) if images else []
    with gen_slot('runow'):
        outs = runow_video_driver.generate_video(
            p, refs=refs or None, duration=int(duration or 10), ratio=ratio,
            resolution=resolution,
            timeout=int(os.environ.get("RUNOW_VIDEO_TIMEOUT", "1200")),
            log=log)
    return _video_urls(outs, "runowVideo")


def generate_rhai_video(prompt, images=None, duration=10, ratio="9:16",
                        resolution="768P"):
    """Runow 国际站视频：runninghub.ai 免费 Minimax H3-RH Enhanced。"""
    p = _video_prompt(prompt)
    refs = _materialize_refs(images, limit=3) if images else []
    with gen_slot('rhai'):
        outs = rhai_video_driver.generate_video(
            p, refs=refs or None, duration=int(duration or 10), ratio=ratio,
            resolution=resolution,
            timeout=int(os.environ.get("RHAI_VIDEO_TIMEOUT", "1200")),
            log=log)
    return _video_urls(outs, "rhaiVideo")


def generate_vidu_video(prompt, images=None, duration=4, ratio="16:9",
                        resolution="1080P"):
    """Vidu 视频：vidu.cn 图生/文生视频，生成前检查每日积分。"""
    p = _video_prompt(prompt)
    refs = _materialize_refs(images, limit=3) if images else []
    with gen_slot('vidu'):
        urls = vidu_driver.generate_video(
            p, refs=refs or None, duration=int(duration or 4), ratio=ratio,
            resolution=resolution,
            timeout=int(os.environ.get("VIDU_VIDEO_TIMEOUT", "1200")),
            log=log)
    out = []
    for url in urls:
        data = vidu_driver.download(url)
        out.append((data, "mp4"))
    return _video_urls(out, "viduVideo")


def generate_libtv_video(prompt, images=None, duration=5, ratio="16:9",
                         resolution="720P"):
    """LibTV 视频：走 libtv.com「对话创作」(/agent)，有参考图即图生视频。
    顺序固定：先上传图片，再切「图生视频」——反了不生效。不碰画布。"""
    p = _video_prompt(prompt)
    refs = _materialize_refs(images, limit=3) if images else []
    with gen_slot('libtv'):
        urls = libtv_driver.generate_video(
            p, refs=refs or None, duration=int(duration or 5), ratio=ratio,
            resolution=resolution,
            timeout=int(os.environ.get("LIBTV_VIDEO_TIMEOUT", "1200")),
            log=log)
    out = []
    for url in urls:
        out.append((libtv_driver.download(url), "mp4"))
    return _video_urls(out, "libtvVideo")


def generate_xiangongyun_video(prompt, images=None, duration=5, ratio="9:16",
                               resolution="480P"):
    """仙宫云 MiniMax H3：经 8189 云桥到云端 RTX 4090，音画同生（mp4 带音轨）。
    空闲 5 分钟自动释放实例（由云桥 config.yaml 的 idle_timeout 控制）。"""
    p = _video_prompt(prompt)
    refs = _materialize_refs(images, limit=1) if images else []
    with gen_slot('xiangongyun'):
        # 云桥 8189 同一时刻只能跑一个云端任务，GEN_LOCK 串行化避免抢卡冲突
        outs = xiangongyun_video_driver.generate_video(
            p, refs=refs or None, duration=duration, ratio=ratio,
            resolution=resolution,
            timeout=int(os.environ.get("XIANGONGYUN_VIDEO_TIMEOUT", "1200")),
            log=log)
    return _video_urls(outs, "xiangongyunVideo")


# Toonflow model id -> dola 网页模型精确名（页面模型 chip 上显示的名字）
DOLA_MODEL_MAP = {
    "dola-seedance-2-0-fast": "Dreamina Seedance 2.0 Fast",
    "dola-seedance-1-0": "Dreamina Seedance 1.0",
}


def generate_dola_video(prompt, images=None, duration=5, ratio="9:16",
                        resolution="720P", model=None):
    """dola 视频（字节海外版 Dola AI，夸克代理实例 9444，见 dola_video_driver）。

    ⚠️ 2026-12-09 实测：账号近 7 天免费额度已用尽（dola 提示 2026-12-15 01:25 恢复），
    额度恢复前调用会返回「额度已用尽」。链路本身已验证可用（填词/参数/发送/成片解析）。
    ⚠️ 不放进 VIDEO_ORDER：额度不稳，绝不能被 auto 链路自动选中。
    """
    p = _video_prompt(prompt)
    if images:
        # 网页端目前只做纯文生视频，参考图先明确拒绝，不做静默忽略
        raise RuntimeError("dola 视频暂不支持参考图/首尾帧，请改为纯文生视频")
    want_model = DOLA_MODEL_MAP.get((model or "").strip().lower(), "")
    with gen_slot('dola'):
        outs = dola_video_driver.generate_video(
            p, ratio=ratio, duration=duration, model=want_model,
            timeout=int(os.environ.get("DOLA_VIDEO_TIMEOUT", "900")),
            log=log)
    return _video_urls(outs, "dolaVideo")


VIDEO_FUNCS = {
    "xiangongyunVideo": generate_xiangongyun_video,
    "jimeng": generate_jimeng_video,
    "qianwen": generate_qianwen_video,
    "doubao": generate_doubao_video,
    "hunyuan": generate_hunyuan_video,
    "xiaoyunque": generate_xiaoyunque_video,
    "kling": generate_kling_video,
    "runowVideo": generate_runow_video,
    "rhaiVideo": generate_rhai_video,
    "viduVideo": generate_vidu_video,
    "libtvVideo": generate_libtv_video,
    "dolaVideo": generate_dola_video,
}


def video_engine_of(model):
    """把 model 名映射成视频引擎；认不出返回空串。"""
    m = (model or "").lower()
    # 厂商前缀优先：'qianwen-seedance' 必须走千问、'doubao-seedance' 必须走豆包，
    # 不能被下面的 seedance→即梦 抢走
    if m.startswith("qianwen-"):
        return "qianwen"
    if m.startswith("doubao-"):
        return "doubao"
    if "xiangongyun" in m or "仙宫云" in m or "xg-h3" in m:
        return "xiangongyunVideo"
    if "libtv" in m:
        return "libtvVideo"
    if "vidu" in m:
        return "viduVideo"
    if "rhai" in m or "runninghub.ai" in m or "runninghub-ai" in m:
        return "rhaiVideo"
    if "dola" in m:
        # ⚠️ 必须在 dreamina/seedance → jimeng 之前判，否则 'dola-seedance-2-0-fast'
        #    会被即梦抢走（dola 的模型名里就带 Seedance）
        return "dolaVideo"
    if "runow" in m:
        return "runowVideo"
    if "kling" in m or "可灵" in m:
        return "kling"
    if "xiaoyunque" in m or "xyq" in m or "pippit" in m:
        return "xiaoyunque"
    if "jimeng" in m or "dreamina" in m or "seedance" in m:
        return "jimeng"
    if "qianwen" in m or "qwen" in m or "wan" in m or "happyhorse" in m or "happy_horse" in m:
        return "qianwen"
    if "doubao" in m:
        return "doubao"
    if "hunyuan" in m or "yuanbao" in m:
        return "hunyuan"
    return ""


def generate_video_with_fallback(prompt, engine="", images=None, duration=5,
                                 ratio="9:16", resolution="720P", model="", mode=""):
    """视频生成：指定引擎就只跑它，auto 时按 VIDEO_ORDER 逐个试。

    视频很贵也很慢，**不做静默换引擎**：最后一个失败就把真实原因抛出去，
    否则老板会以为「豆包出的片」其实是别的渠道出的。
    """
    order = [engine] if engine in VIDEO_FUNCS else list(VIDEO_ORDER)
    errors = []
    for e in order:
        if engine and e != engine:
            continue
        try:
            log("视频引擎 -> %s" % VIDEO_LABEL.get(e, e))
            kwargs = dict(images=images, duration=duration, ratio=ratio, resolution=resolution)
            if e == "qianwen" and model:
                kwargs["model"] = model  # 只有千问支持显式子模型
            elif e == "doubao" and model:
                kwargs["model"] = model  # 豆包支持 Seedance 子模型
            elif e == "xiaoyunque":
                if model:
                    kwargs["model"] = model  # 小云雀 xyq-* 型号
                if mode:
                    kwargs["mode"] = mode  # reference / startEnd
            elif e == "dolaVideo":
                if model:
                    kwargs["model"] = model  # dola-seedance-2-0-fast / -1-0
            urls = VIDEO_FUNCS[e](prompt, **kwargs)
            if urls:
                return urls, e, len(errors) + 1
            errors.append("%s: 没拿到视频" % e)
        except Exception as ex:  # noqa: BLE001
            log("  %s 失败：%s" % (VIDEO_LABEL.get(e, e), ex))
            errors.append("%s: %s" % (e, ex))
            if engine:
                break
    raise RuntimeError("；".join(errors) or "没有可用的视频引擎")


def video_ready():
    st = {}
    for name, mod in (("jimeng", jimeng_video_driver),
                      ("qianwen", qianwen_video_driver),
                      ("doubao", doubao_video_driver),
                      ("hunyuan", yuanbao_video_driver),
                      ("xiaoyunque", xiaoyunque_video_driver)):
        try:
            st[name] = mod.ready()
        except Exception as e:  # noqa: BLE001
            st[name] = {"cdp": False, "error": str(e)}
    return st


# ---------------------------------------------------------------- 语音合成

# ElevenLabs 输出格式（ElevenLabs 原生命名 → 扩展名）
AUDIO_FORMATS = {
    "mp3_44100_128": ("mp3", "audio/mpeg"),
    "mp3_44100_192": ("mp3", "audio/mpeg"),
    "mp3_22050_32": ("mp3", "audio/mpeg"),
    "pcm_44100": ("pcm", "audio/pcm"),
    "ulaw_8000": ("ulaw", "audio/basic"),
    # ElevenLabs 原生不产 wav；桥接用 pcm_44100 取裸流再本地封装成标准 wav
    "wav": ("wav", "audio/wav"),
    "wav_8000": ("wav", "audio/wav"),
}
AUDIO_DEFAULT_FORMAT = os.environ.get("ELEVENLABS_FORMAT", "mp3_44100_128")


FFMPEG_BIN = os.environ.get("DOUBAO_FFMPEG", r"C:\Users\Administrator\Downloads\ffmpeg\bin\ffmpeg.exe")


def pcm_to_wav(raw, rate=44100, width=2, channels=1):
    """把裸 PCM（16-bit LE / 44.1kHz / mono）封装成 WAV。"""
    if len(raw) % (width * channels):
        raw = raw[:len(raw) - (len(raw) % (width * channels))]
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(width)
        wf.setframerate(rate)
        wf.writeframes(raw)
    return buf.getvalue()


def mp3_to_wav(mp3_bytes, rate=None):
    """用本机 ffmpeg 把 mp3 转成标准 WAV；rate 可指定采样率（如 8000）。"""
    exe = FFMPEG_BIN if Path(FFMPEG_BIN).exists() else "ffmpeg"
    cmd = [exe, "-hide_banner", "-loglevel", "error", "-y",
           "-i", "pipe:0", "-f", "wav", "-acodec", "pcm_s16le"]
    if rate:
        cmd += ["-ar", str(rate)]
    cmd += ["pipe:1"]
    p = subprocess.run(cmd, input=mp3_bytes, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, timeout=120)
    if p.returncode != 0 or not p.stdout.startswith(b"RIFF"):
        raise RuntimeError("mp3→wav 转换失败：%s" % p.stderr.decode("utf-8", "replace")[:300])
    return p.stdout


def save_audio(data, ext, engine="elevenlabs"):
    """把音频字节落盘到静态目录，返回文件名。"""
    ext = (ext or "mp3").lstrip(".")
    name = "%s_%s_%s.%s" % (engine, time.strftime("%Y%m%d_%H%M%S"),
                            uuid.uuid4().hex[:6], ext)
    (IMAGE_DIR / name).write_bytes(data)
    return name


def generate_elevenlabs_speech(text, voice=None, model=None, output_format=None,
                               stability=None, similarity=None):
    """ElevenLabs 语音合成，返回 (文件名, 字节数, mime)。"""
    fmt = (output_format or AUDIO_DEFAULT_FORMAT).strip()
    if fmt not in AUDIO_FORMATS:
        raise RuntimeError("ElevenLabs 不支持输出格式 %s，可选：%s"
                           % (fmt, "、".join(AUDIO_FORMATS)))
    ext, mime = AUDIO_FORMATS[fmt]
    # ElevenLabs 原生不产 wav，且 pcm_44100 需 Pro 订阅；
    # 因此统一取 mp3_44100_128，再用本机 ffmpeg 解码成标准 wav。
    native_fmt = "mp3_44100_128" if fmt.startswith("wav") else fmt
    data = elevenlabs_driver.generate_speech(
        text, voice=voice, model=model, stability=stability, similarity=similarity,
        output_format=native_fmt, timeout=180, log=log)
    if fmt.startswith("wav"):
        rate = 8000 if fmt == "wav_8000" else None
        data = mp3_to_wav(data, rate=rate)
        log("ElevenLabs mp3 已转为 WAV%s（%d 字节）"
            % (" 8kHz" if rate else "", len(data)))
    name = save_audio(data, ext)
    log("ElevenLabs 语音 saved %s (%.2f MB)" % (name, len(data) / 1048576.0))
    return name, len(data), mime


def elevenlabs_ready():
    """检查 ElevenLabs 是否可用：能否拿到 token + 音色列表。"""
    try:
        token = elevenlabs_driver.access_token()
        voices = elevenlabs_driver.list_voices(token=token)
        return {"cdp": True, "token": len(token), "voices": len(voices)}
    except Exception as e:  # noqa: BLE001
        return {"cdp": False, "error": str(e)}


def baidu_ready():
    try:
        return baidu_driver.ready()
    except Exception as e:  # noqa: BLE001
        return {"cdp": False, "error": str(e)}
def generate_baidu_images(prompt, n=1, images=None):
    """百度文心助手：图片生成（720×1280 / 1280×720，带「百度AI」水印）。

    ⚠️ 2026-12-03 百度改版：首页只有 textarea，必须先点「图片生成」才会挂载
    #ci-editor；出图比例默认 16:9，不设就是横图，所以这里默认 9:16。

    参考图（2026-12-09 打通）：`图片生成` 模式没有上传入口，只能在**对话模式**
    点「+ → 上传文件或图片」挂图，再提交。代价是对话模式出图固定 1:1（600×600），
    要严比例的分镜请用豆包/即梦/元宝。
    """
    prompt = clean_prompt(prompt, limit=1200)
    m = RATIO_RE.search(prompt)
    ratio = (m.group(1).strip() if m else os.environ.get("BAIDU_RATIO", "9:16"))
    if ratio not in ("1:1", "16:9", "9:16", "4:3", "3:4"):
        ratio = "9:16"
    refs = _materialize_refs(images, limit=3) if images else []
    if images and not refs:
        log("  百度：参考图准备失败，按无参考图处理")
    urls = []
    with gen_slot('baidu'):
        left = max(1, min(int(n or 1), 4))
        while left > 0:
            batch = baidu_driver.generate(
                prompt,
                ratio=ratio,
                timeout=int(os.environ.get("BAIDU_GEN_TIMEOUT", "300")),
                log=log,
                refs=refs or None)
            for src in batch:
                name, size = download(src, "https://wenxin.baidu.com/")
                log("百度 saved %s (%d bytes)" % (name, size))
                urls.append("http://127.0.0.1:%d/files/%s" % (PORT, name))
                left -= 1
                if left <= 0:
                    break
            if not batch:
                break
    return urls


# ---------------------------------------------------------------- 万相（create.wan.video）

def wan_ready():
    try:
        return wan_driver.ready()
    except Exception as e:  # noqa: BLE001
        return {"cdp": False, "error": str(e)}


def generate_wan_images(prompt, n=1, images=None):
    """通义万相网页版：文生图。一次提交固定出 4 张（2 积分），按 n 截取。

    参考图暂不上传（走的是纯文生图 tab），需要人物一致性请用千问。
    """
    prompt = clean_prompt(prompt, limit=1200)
    if images:
        log("  万相：暂不支持参考图，本次忽略 %d 张" % len(images))
    m = RATIO_RE.search(prompt)
    ratio = (m.group(1).strip() if m else os.environ.get("WAN_RATIO", "9:16"))
    if ratio not in ("1:1", "16:9", "9:16", "4:3", "3:4"):
        ratio = "9:16"
    model = os.environ.get("WAN_MODEL", "wan2.7-pro")
    res = os.environ.get("WAN_RES", "2K")
    urls = []
    with gen_slot('wan'):
        batch = wan_driver.generate(
            prompt, ratio=ratio, res=res, model=model,
            timeout=int(os.environ.get("WAN_GEN_TIMEOUT", "600")), log=log)
        for src in batch:
            name, size = download(src, "https://create.wan.video/")
            log("万相 saved %s (%d bytes)" % (name, size))
            urls.append("http://127.0.0.1:%d/files/%s" % (PORT, name))
            if len(urls) >= max(1, min(int(n or 1), 4)):
                break
    return urls


# ---------------------------------------------------------------- wan27ai.org（第三方，需充值）

def wan27_ready():
    try:
        return wan27_driver.ready()
    except Exception as e:  # noqa: BLE001
        return {"cdp": False, "error": str(e)}


def generate_wan27_images(prompt, n=1, images=None):
    """wan27ai.org 第三方 Wan 2.7：文生图 / 图生图（最多 9 张参考图）。

    ⚠️ 计费：1K=20 / 2K=30 / 4K=40 credits，匿名访客每天只给 10 个 →
    免费额度连一张都出不了，必须充值（$1/100 credits）。额度不够会立刻报错。
    """
    prompt = clean_prompt(prompt, limit=1900)
    refs = _materialize_refs(images, limit=9)
    if refs:
        log("  wan27ai：参考图 %d 张" % len(refs))
    res = os.environ.get("WAN27_RES", "2K")
    urls = []
    with gen_slot('wan27'):
        left = max(1, min(int(n or 1), 4))
        while left > 0:
            batch = wan27_driver.generate(
                prompt, res=res, refs=refs or None,
                timeout=int(os.environ.get("WAN27_GEN_TIMEOUT", "420")), log=log)
            for src in batch:
                name, size = download(src, "https://wan27ai.org/")
                log("wan27ai saved %s (%d bytes)" % (name, size))
                urls.append("http://127.0.0.1:%d/files/%s" % (PORT, name))
                left -= 1
                if left <= 0:
                    break
            if not batch:
                break
    return urls


# ---------------------------------------------------------------- RunningHub Runow（免费）

def runow_ready():
    try:
        return runow_driver.ready()
    except Exception as e:  # noqa: BLE001
        return {"cdp": False, "error": str(e)}


def generate_runow_images(prompt, n=1, images=None):
    """RunningHub「Runow」网页版：文生图 / 参考图生图（最多 6 张）。

    默认走模型「全能图片2.0-低价版」。⚠️ 该模型只在**新额度没用完时免费**：
    实测前 3~4 张计费 `free:true`，用完后 1K/2K 每张 19 积分、4K 30 积分，
    所以**不进 auto 链路**，只有节点里显式选它才调用。
    参考图上传后站点按「图片 1/图片 2…」编号，提示词写 {{ref 1}} 可精确引用。
    """
    prompt = clean_prompt(prompt, limit=1200)
    refs = _materialize_refs(images, limit=6)
    if refs:
        log("  runow：参考图 %d 张" % len(refs))
    m = RATIO_RE.search(prompt)
    ratio = (m.group(1).strip() if m else os.environ.get("RUNOW_RATIO", "9:16"))
    if ratio not in ("1:1", "16:9", "9:16", "4:3", "3:4", "3:2", "2:3", "21:9"):
        ratio = "9:16"
    model = os.environ.get("RUNOW_MODEL", runow_driver.FREE_MODEL)
    res = os.environ.get("RUNOW_RES", "2K")
    urls = []
    with gen_slot('runow'):
        left = max(1, min(int(n or 1), 4))
        while left > 0:
            batch = runow_driver.generate(
                prompt, ratio=ratio, res=res, model=model, refs=refs or None,
                timeout=int(os.environ.get("RUNOW_GEN_TIMEOUT", "600")), log=log)
            for src in batch:
                name, size = download(src, "https://www.runninghub.cn/")
                log("runow saved %s (%d bytes)" % (name, size))
                urls.append("http://127.0.0.1:%d/files/%s" % (PORT, name))
                left -= 1
                if left <= 0:
                    break
            if not batch:
                break
    return urls


# ---------------------------------------------------------------- RunningHub 国际站 Runow

def rhai_ready():
    try:
        return rhai_driver.ready()
    except Exception as e:  # noqa: BLE001
        return {"cdp": False, "error": str(e)}


def generate_rhai_images(prompt, n=1, images=None):
    """RunningHub 国际站（runninghub.ai）「Runow」文生图 / 参考图生图。

    默认模型 `Nano Banana2-Low-Cost`（2026-12-03 全量扫描里与
    `GPT Image2.0-Low-Cost` 并列最便宜的「免费」档；次便宜是
    `Nano Banana2-Lite-Low-Cost` 6.8 积分）。
    一次提交 1 张，按 n 循环；参考图最多 6 张。
    """
    prompt = clean_prompt(prompt, limit=1200)
    refs = _materialize_refs(images, limit=6)
    if refs:
        log("  runow.ai：参考图 %d 张" % len(refs))
    m = RATIO_RE.search(prompt)
    ratio = (m.group(1).strip() if m else os.environ.get("RHAI_RATIO", "9:16"))
    if ratio not in ("1:1", "16:9", "9:16", "4:3", "3:4", "3:2", "2:3", "21:9"):
        ratio = "9:16"
    model = os.environ.get("RHAI_MODEL", rhai_driver.FREE_MODEL)
    res = os.environ.get("RHAI_RES", "2K")
    urls = []
    with gen_slot('rhai'):
        left = max(1, min(int(n or 1), 4))
        while left > 0:
            batch = rhai_driver.generate(
                prompt, ratio=ratio, res=res, model=model, refs=refs or None,
                timeout=int(os.environ.get("RHAI_GEN_TIMEOUT", "600")), log=log)
            for src in batch:
                name, size = download(src, "https://www.runninghub.ai/")
                log("runow.ai saved %s (%d bytes)" % (name, size))
                urls.append("http://127.0.0.1:%d/files/%s" % (PORT, name))
                left -= 1
                if left <= 0:
                    break
            if not batch:
                break
    return urls


# ---------------------------------------------------------------- Vidu（vidu.cn）

def vidu_ready():
    try:
        return vidu_driver.ready()
    except Exception as e:  # noqa: BLE001
        return {"cdp": False, "error": str(e)}


def generate_vidu_images(prompt, n=1, images=None):
    """Vidu 文生图 / 参考生图：生成前自动检查每日积分。"""
    prompt = clean_prompt(prompt, limit=1200)
    refs = _materialize_refs(images, limit=3)
    m = RATIO_RE.search(prompt)
    ratio = (m.group(1).strip() if m else os.environ.get("VIDU_RATIO", "16:9"))
    if ratio not in ("1:1", "16:9", "9:16", "4:3", "3:4"):
        ratio = "16:9"
    res = os.environ.get("VIDU_RES", "1080p")
    urls = []
    with gen_slot('vidu'):
        left = max(1, min(int(n or 1), 4))
        while left > 0:
            batch = vidu_driver.generate_image(
                prompt, refs=refs or None, ratio=ratio, resolution=res,
                timeout=int(os.environ.get("VIDU_GEN_TIMEOUT", "600")), log=log)
            for src in batch:
                name, size = download(src, "https://www.vidu.cn/")
                log("vidu saved %s (%d bytes)" % (name, size))
                urls.append("http://127.0.0.1:%d/files/%s" % (PORT, name))
                left -= 1
                if left <= 0:
                    break
            if not batch:
                break
    return urls


# ---------------------------------------------------------------- LibTV（libtv.com）

def libtv_ready():
    try:
        return libtv_driver.ready()
    except Exception as e:  # noqa: BLE001
        return {"cdp": False, "error": str(e)}


def generate_libtv_images(prompt, n=1, images=None):
    """LibTV 参考生图：走 libtv.com「对话创作 → 图片生成」（Seedream 5.5，约 5~6 积分）。
    附图即图生图；图片直塞隐藏 input，不弹文件面板，也不碰画布。"""
    prompt = clean_prompt(prompt, limit=1200)
    refs = _materialize_refs(images, limit=3)
    m = RATIO_RE.search(prompt)
    ratio = (m.group(1).strip() if m else os.environ.get("LIBTV_RATIO", "16:9"))
    if ratio not in ("1:1", "16:9", "9:16", "4:3", "3:4"):
        ratio = "16:9"
    urls = []
    with gen_slot('libtv'):
        left = max(1, min(int(n or 1), 4))
        while left > 0:
            batch = libtv_driver.generate_image(
                prompt, refs=refs or None, ratio=ratio,
                resolution="2K",
                timeout=int(os.environ.get("LIBTV_GEN_TIMEOUT", "600")), log=log)
            for src in batch:
                name, size = download(src, "https://www.libtv.com/")
                log("libtv saved %s (%d bytes)" % (name, size))
                urls.append("http://127.0.0.1:%d/files/%s" % (PORT, name))
                left -= 1
                if left <= 0:
                    break
            if not batch:
                break
    return urls


# ---------------------------------------------------------------- 引擎调度 / 降级

# 全部可选通道（供 /v1/models、/v1/engines、model 关键字路由使用）
ENGINES = ("doubao", "qianwen", "wan", "runow", "rhai", "hunyuan", "jimeng",
           "baidu", "wan27", "vidu", "libtv")
# 自动降级顺序：wan27ai 是第三方付费站、两个 runow 会按积分计费，
# 三者都不进默认链路，只有显式指定 model 时才用（避免静默扣费）
AUTO_ORDER = ("doubao", "qianwen", "wan", "hunyuan", "jimeng", "baidu")
ENGINE_LABEL = {"doubao": "豆包", "qianwen": "千问", "wan": "通义万相",
                "runow": "RunningHub", "rhai": "RunningHub国际站",
                "hunyuan": "混元", "jimeng": "即梦",
                "baidu": "百度文心", "wan27": "wan27ai", "vidu": "Vidu", "libtv": "LibTV"}
# 哪些引擎真的会把参考图传给网页（其余 3 个收到 images 只会静默忽略）。
# 各渠道参考图上限见 references/engines.md：wan27=9、runow/rhai/jimeng=6、doubao/qianwen/hunyuan=3。
# ⚠️ baidu 故意不在列表里：它只能在「对话模式」挂图，而出图固定 1:1（实测 600×600），
#    拿去做 9:16 分镜会静默变方图。显式 model=baidu-image 时仍会走上传（见 baidu_driver）。
REF_CAPABLE = ("doubao", "qianwen", "runow", "rhai", "wan27", "jimeng", "hunyuan", "vidu", "libtv")

# 额度/风控类失败：允许一次「合规重试」，再不行直接换引擎
QUOTA_HINTS = ("额度", "积分", "次数", "上限", "会员", "充值", "购买", "余额",
               "不足", "用完", "免费")
RISK_HINTS = ("风控", "风险", "违规", "不合规", "敏感", "频繁", "拒绝", "无法生成")


def _classify_error(msg):
    text = msg or ""
    if any(k in text for k in QUOTA_HINTS):
        return "quota"
    if any(k in text for k in RISK_HINTS):
        return "risk"
    return "other"


def _compliant(prompt):
    """合规化重试用的提示词：去掉容易触发风控的表述，保留画面主体。"""
    p = prompt
    # 【参考图使用规则】整段对生图引擎没有额外价值，还会拉长触发限制
    p = re.sub(r"【参考图使用规则】[\s\S]*?(?=【|$)", "", p)
    p = re.sub(r"参考图只用于[^\n]*", "", p)
    # 敏感词做中性替换
    for bad, good in (("血", "红色"), ("尸", "古物"), ("墓", "古迹"), ("杀", "制服"),
                      ("监狱", "高大建筑"), ("断腿", "腿部固定")):
        p = p.replace(bad, good)
    p = re.sub(r"\s*\n\s*", "\n", p).strip()
    return p[:1200]


def _run_engine(engine, prompt, n, images):
    if engine == "doubao":
        return generate(prompt, n, images)
    if engine == "qianwen":
        return generate_qwen_images(prompt, n, images)
    if engine == "wan":
        return generate_wan_images(prompt, n, images)
    if engine == "runow":
        return generate_runow_images(prompt, n, images)
    if engine == "rhai":
        return generate_rhai_images(prompt, n, images)
    if engine == "hunyuan":
        return generate_hunyuan_images(prompt, n, images)
    if engine == "jimeng":
        return generate_jimeng_images(prompt, n, images)
    if engine == "baidu":
        return generate_baidu_images(prompt, n, images)
    if engine == "wan27":
        return generate_wan27_images(prompt, n, images)
    if engine == "vidu":
        return generate_vidu_images(prompt, n, images)
    if engine == "libtv":
        return generate_libtv_images(prompt, n, images)
    raise RuntimeError("未知引擎: %s" % engine)


def generate_with_fallback(prompt, n=1, images=None, prefer=None, allow_fallback=True):
    """按优先级逐个引擎尝试；额度/风控失败先合规重试一次，再换下一个引擎。

    返回 (urls, engine, attempts)

    ⚠️ 带参考图时绝不能落到不支持参考图的引擎上：那些引擎（百度/混元/万相）
    会把 images 静默忽略，出图成功但没带参考图，Toonflow 那边以为用上了，
    结果人物全变 —— 属于最难查的一类问题。所以 images 非空时只在 REF_CAPABLE 里轮询。
    """
    order = [e for e in AUTO_ORDER]
    if prefer in ENGINES:
        if prefer in order:
            order.remove(prefer)
        order.insert(0, prefer)
    if not allow_fallback:
        order = order[:1]

    if images:
        if prefer in ENGINES and prefer not in REF_CAPABLE:
            extra = "（百度只能对话模式挂图，出图固定 1:1）" if prefer == "baidu" else ""
            log("⚠️ 渠道 %s 不在推荐参考图列表%s，仍按你显式指定执行"
                % (ENGINE_LABEL.get(prefer, prefer), extra))
        else:
            dropped = [e for e in order if e not in REF_CAPABLE]
            order = [e for e in order if e in REF_CAPABLE]
            if dropped:
                log("带参考图 → 跳过不支持参考图的引擎：%s"
                    % "、".join(ENGINE_LABEL.get(e, e) for e in dropped))

    if not order:
        raise RuntimeError(
            "带参考图时没有可用引擎。支持参考图的渠道：豆包/千问/即梦/RunningHub/wan27；"
            "当前请求的渠道不在其中，请改 model 或去掉参考图。")

    failures = []
    for engine in order:
        for attempt in (1, 2):
            use_prompt = prompt if attempt == 1 else _compliant(prompt)
            t0 = time.time()
            log("→ 引擎 %s 第 %d 次（%.0fs 起）" % (ENGINE_LABEL[engine], attempt, t0 % 10000))
            try:
                urls = _run_engine(engine, use_prompt, n, images)
                log("✓ %s 成功，用时 %.0fs" % (ENGINE_LABEL[engine], time.time() - t0))
                return urls, engine, attempt
            except Exception as e:  # noqa: BLE001
                msg = str(e)
                kind = _classify_error(msg)
                log("✗ %s 失败[%s]: %s" % (ENGINE_LABEL[engine], kind, msg[:160]))
                failures.append("%s: %s" % (ENGINE_LABEL[engine], msg[:80]))
                # 额度/风控 → 允许一次合规重试；其它错误直接换引擎
                if kind in ("quota", "risk") and attempt == 1:
                    continue
                break
    raise RuntimeError("所有引擎都失败 → " + " | ".join(failures))


# ---------------------------------------------------------------- 聊天

def _msg_text(message):
    """OpenAI 消息的 content 可能是字符串，也可能是 [{type:text,text:...}]。"""
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out = []
        for part in content:
            if isinstance(part, dict) and part.get("type") in ("text", "input_text"):
                out.append(part.get("text") or "")
        return "".join(out)
    return ""


def _shrink(text, limit):
    """超长文本保留头尾，中间省略，避免豆包输入框吃掉整段后跑题。"""
    if len(text) <= limit:
        return text
    head = int(limit * 0.72)
    tail = limit - head - 40
    return text[:head] + "\n\n……（中间内容过长，已省略）……\n\n" + text[-tail:]


def _shrink_system(text):
    """Toonflow 的 system 里大半是工具与节点说明，豆包网页版用不上，
    太长反而会让它卡住不回复。保留角色设定（头）和当前任务要求（尾）。"""
    text = text.strip()
    if len(text) <= SYSTEM_BUDGET:
        return text
    head = int(SYSTEM_BUDGET * 0.68)
    tail = SYSTEM_BUDGET - head - 24
    return text[:head] + "\n……（中间说明已省略）……\n" + text[-tail:]


def build_chat_prompt(messages):
    """豆包网页一次只能发一条消息，这里把 OpenAI 多轮消息拼成单条提示。"""
    system_parts, turns = [], []
    for m in messages:
        if not isinstance(m, dict):
            continue
        text = _msg_text(m).strip()
        if not text:
            continue
        role = m.get("role")
        if role == "system":
            system_parts.append(text)
        elif role == "assistant":
            turns.append("助手：" + text)
        elif role == "user":
            turns.append("用户：" + text)

    system_text = _shrink_system("\n\n".join(system_parts))
    if len(turns) <= 1:
        prompt = "\n\n".join(["【背景设定】\n" + system_text, turns[0]]) if system_text and turns else (system_text or (turns[0] if turns else ""))
    else:
        body = "\n\n".join(turns[:-1])
        prompt = "\n\n".join(
            p for p in [
                ("【背景设定】\n" + system_text) if system_text else "",
                "【对话历史】\n" + body,
                turns[-1],
            ] if p
        )
    return _shrink(prompt.strip(), MAX_CHAT_CHARS)


def generate_chat(prompt, on_delta=None):
    """驱动豆包网页对话，返回完整回复文本。on_delta 用于流式增量推送。

    走裸 CDP（和生图同一条路）：bsk 0.6.0 在夸克上对 doubao.com/chat 取 snapshot
    会报 "Chrome blocked CDP access to another extension's content in this tab"，
    拿不到输入框 → 「找不到豆包输入框」。裸 CDP 直连夸克的 9333 调试端口没问题。
    """
    import doubao_cdp_driver
    log("chat prompt(%d字)=%s" % (len(prompt), prompt[:300].replace("\n", " ⏎ ")))
    # 注意：调用方（_handle_chat）已经持有 GEN_LOCK，这里绝不能再拿一次，
    # 否则非重入的 threading.Lock 会自死锁。
    return doubao_cdp_driver.chat(
        prompt,
        timeout=int(os.environ.get("DOUBAO_CHAT_TIMEOUT", "180")),
        log=log,
        on_delta=on_delta,
    )


def _generate_chat_bsk(prompt, on_delta=None):
    """旧版 bsk 驱动（保留作参考，当前 bsk 对豆包页取不到 snapshot）。"""
    if not ensure_daemon():
        raise RuntimeError("bsk daemon 不可用，无法驱动浏览器")

    sid = start_session()
    log("chat session=%s prompt=%s" % (sid, prompt[:60]))
    try:
        bsk(["navigate", CHAT_NEW_URL, "--session", sid], timeout=90)
        time.sleep(2)

        box = None
        for _ in range(20):
            snap = snapshot(sid)
            if "登录" in snap and "发消息" not in snap:
                raise RuntimeError("豆包未登录（该浏览器实例登录态失效），请先在 Chrome 里登录 doubao.com")
            box = find_textbox(snap)
            if box:
                break
            time.sleep(1)
        if not box:
            raise RuntimeError("找不到豆包输入框，页面可能未加载完成")

        code, out = bsk(["fill", box, "--value", prompt, "--session", sid], timeout=120)
        if code != 0:
            raise RuntimeError("输入提示词失败: %s" % out.strip()[:200])

        time.sleep(1)
        r1 = evaluate(sid, SEND_JS)
        time.sleep(3)
        left = evaluate(sid, BOX_EMPTY_JS)
        if not ("SENT" in r1 and left.strip() in ("0", "1", "2")):
            snap = snapshot(sid)
            btn = find_send_button(snap)
            if btn:
                bsk(["click", btn, "--session", sid], timeout=60)
                time.sleep(3)
                left = evaluate(sid, BOX_EMPTY_JS)
            if left.strip() not in ("0", "1", "2"):
                raise RuntimeError("消息发送失败（发送按钮点击无效，输入框仍有内容）")
        log("chat 已发送，等待回复…")

        deadline = time.time() + CHAT_TIMEOUT
        last_text = ""
        stable = 0
        while time.time() < deadline:
            time.sleep(2)
            raw = evaluate(sid, MSG_JS, first=False)
            try:
                m = re.search(r"\{[\s\S]*\}", raw)
                payload = json.loads(m.group(0)) if m else {}
            except Exception:  # noqa: BLE001
                payload = {}
            count = int(payload.get("count") or 0)
            text = (payload.get("last") or "").strip()
            if count < 2 or not text:
                continue
            if text != last_text:
                if on_delta and text.startswith(last_text) and len(text) > len(last_text):
                    on_delta(text[len(last_text):])
                last_text = text
                stable = 0
            else:
                stable += 1
                if stable >= 2:  # 连续 4 秒无变化，认为生成结束
                    log("chat 完成 %d 字" % len(last_text))
                    return last_text
        if last_text:
            log("chat 超时返回已有 %d 字" % len(last_text))
            return last_text
        raise RuntimeError("豆包回复超时（%d 秒无内容）" % CHAT_TIMEOUT)
    finally:
        stop_session(sid)



class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # 静音默认日志
        pass

    def _send(self, code, payload, ctype="application/json; charset=utf-8"):
        body = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        if self.path in ("/health", "/"):
            return self._send(200, {"ok": True, "instance": INSTANCE,
                                    "daemon": daemon_ready(cached_only=True)})
        if self.path == "/v1/models":
            return self._send(200, {
                "object": "list",
                "data": [
                    {"id": "auto-image", "object": "model", "owned_by": "auto",
                     "description": "按优先级 豆包→千问→万相→混元→即梦→百度 自动降级"},
                    {"id": "doubao-image", "object": "model", "owned_by": "doubao-web"},
                    {"id": "qianwen-image", "object": "model", "owned_by": "qianwen-web"},
                    {"id": "wan-image", "object": "model", "owned_by": "wan-web"},
                    {"id": "runow-image", "object": "model", "owned_by": "runninghub.cn",
                     "description": "RunningHub Runow 全能图片2.0-低价版（免费，2K 无水印原图仅左上角淡标）"},
                    {"id": "rhai-image", "object": "model", "owned_by": "runninghub.ai",
                     "description": "RunningHub 国际站 Nano Banana2-Low-Cost（免费档，2K 9:16 出 1440×2580，生成前检查每日积分）"},
                    {"id": "vidu-image", "object": "model", "owned_by": "vidu.cn",
                     "description": "Vidu 文生图 / 参考生图（生成前检查免费积分）"},
                    {"id": "libtv-image", "object": "model", "owned_by": "libtv.com",
                     "description": "LibTV 画布图生图（参考图直挂，15 积分，2K）"},
                    {"id": "hunyuan-image", "object": "model", "owned_by": "yuanbao-web"},
                    {"id": "jimeng-image", "object": "model", "owned_by": "jimeng-web"},
                    {"id": "baidu-image", "object": "model", "owned_by": "wenxin-web"},
                    {"id": "wan27-image", "object": "model", "owned_by": "wan27ai",
                     "description": "第三方 wan27ai.org（支持 9 张参考图，但有偿，免费额度不足）"},
                    {"id": "kling-video", "object": "model", "owned_by": "kling-web",
                     "description": "可灵 Kling 4.0 视频（网页版，支持参考图）"},
                    {"id": "runow-video", "object": "model", "owned_by": "runninghub.cn",
                     "description": "Runow 视频（Minimax H3-RH增强版，免费，支持参考图）"},
                    {"id": "rhai-video", "object": "model", "owned_by": "runninghub.ai",
                     "description": "Runow 国际站视频（Minimax H3-RH Enhanced，免费，生成前检查每日积分）"},
                    {"id": "vidu-video", "object": "model", "owned_by": "vidu.cn",
                     "description": "Vidu 图生/文生视频（生成前检查免费积分）"},
                    {"id": "libtv-video", "object": "model", "owned_by": "libtv.com",
                     "description": "LibTV 画布首帧生成视频（默认 Happy Horse 1.0，按页面显示积分计费）"},
                    {"id": "elevenlabs-tts", "object": "model", "owned_by": "elevenlabs.io",
                     "description": "ElevenLabs 语音合成（网页登录态取凭据，29 个内置音色，mp3）"},
                    {"id": "xiangongyun-video", "object": "model", "owned_by": "xiangongyun.com",
                     "description": "仙宫云 MiniMax H3 视频（8189 云桥→云端 RTX 4090，音画同生 mp4，空闲5分钟释放）"},
                    {"id": "doubao-web", "object": "model", "owned_by": "doubao-web"},
                ],
            })
        if self.path == "/v1/audio/voices":
            try:
                token = elevenlabs_driver.access_token()
                voices = elevenlabs_driver.list_voices(token=token)
            except Exception as e:  # noqa: BLE001
                log("ElevenLabs 音色列表失败: %s" % e)
                return self._send(502, {"error": {"message": str(e)}})
            return self._send(200, {
                "object": "list",
                "count": len(voices),
                "data": [{"voice_id": v["voice_id"],
                          "name": v["name"],
                          "short_name": elevenlabs_driver._short(v["name"]),
                          "language": v["language"],
                          "gender": v["gender"],
                          "accent": v["accent"],
                          "category": v["category"]} for v in voices],
            })
        if self.path == "/v1/engines":
            st = {"order": list(AUTO_ORDER), "wan": wan_ready(), "runow": runow_ready(),
                  "rhai": rhai_ready(), "vidu": vidu_ready(), "libtv": libtv_ready(),
                  "hunyuan": hunyuan_ready(),
                  "jimeng": jimeng_ready(), "baidu": baidu_ready(), "wan27": wan27_ready(),
                  "elevenlabs": elevenlabs_ready(),
                  "xiangongyun": xiangongyun_video_driver.ready()}
            try:
                st["daemon"] = daemon_ready(cached_only=True)
            except Exception:  # noqa: BLE001
                st["daemon"] = False
            return self._send(200, st)
        if self.path.startswith("/files/"):
            name = os.path.basename(self.path[len("/files/"):])
            path = IMAGE_DIR / name
            if not path.is_file():
                return self._send(404, {"error": "not found"})
            ext = path.suffix.lower()
            ctype = {".mp4": "video/mp4", ".webm": "video/webm",
                     ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                     ".webp": "image/webp", ".mp3": "audio/mpeg",
                     ".pcm": "audio/pcm", ".ulaw": "audio/basic",
                     ".wav": "audio/wav"}.get(ext, "image/png")
            return self._send(200, path.read_bytes(), ctype)
        return self._send(404, {"error": "not found"})

    def do_POST(self):  # noqa: N802
        if self.path in ("/v1/chat/completions", "/chat/completions"):
            return self._handle_chat()
        if self.path in ("/v1/videos/generations", "/videos/generations"):
            return self._handle_video()
        if self.path in ("/v1/audio/speech", "/audio/speech",
                         "/v1/audio/generations", "/audio/generations"):
            return self._handle_audio()
        if self.path not in ("/v1/images/generations", "/images/generations"):
            return self._send(404, {"error": "not found"})
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
        except Exception as e:  # noqa: BLE001
            return self._send(400, {"error": {"message": "invalid json: %s" % e}})

        prompt = (body.get("prompt") or "").strip()
        if not prompt:
            return self._send(400, {"error": {"message": "prompt 不能为空"}})

        model = (body.get("model") or "auto").strip().lower()
        if "libtv" in model:
            prefer = "libtv"
        elif "vidu" in model:
            prefer = "vidu"
        elif "hunyuan" in model or "yuanbao" in model:
            prefer = "hunyuan"
        elif "qianwen" in model or "qwen" in model:
            prefer = "qianwen"
        elif "wan27" in model or "wan-27ai" in model:
            prefer = "wan27"
        elif "rhai" in model or "runninghub.ai" in model or "runninghub-ai" in model:
            prefer = "rhai"
        elif "runow" in model or "runninghub" in model or "rh-image" in model:
            prefer = "runow"
        elif "wan" in model or "wanx" in model or "wanxiang" in model:
            prefer = "wan"
        elif "jimeng" in model or "dreamina" in model:
            prefer = "jimeng"
        elif "baidu" in model or "wenxin" in model or "yiyan" in model:
            prefer = "baidu"
        elif "doubao" in model:
            prefer = "doubao"
        else:
            prefer = None            # auto：完全按 豆包→千问→混元→即梦→百度 优先级
        allow_fb = body.get("fallback")
        if allow_fb is None:
            # 显式指定 model 时不静默换引擎；只有 auto 才允许降级。
            allow_fb = (model == "auto"
                        and os.environ.get("BRIDGE_FALLBACK", "1") not in ("0", "false", "no"))
        try:
            urls, engine, attempt = generate_with_fallback(
                prompt, int(body.get("n") or 1), body.get("images"),
                prefer=prefer, allow_fallback=bool(allow_fb))
        except Exception as e:  # noqa: BLE001
            log("生成失败: %s" % e)
            return self._send(502, {"error": {"message": str(e)}})

        return self._send(200, {
            "created": int(time.time()),
            "model": "%s-image" % engine,
            "engine": engine,
            "engine_label": ENGINE_LABEL.get(engine, engine),
            "attempt": attempt,
            "data": [{"url": u, "revised_prompt": prompt} for u in urls],
        })

    def _handle_audio(self):
        """语音合成。

        POST /v1/audio/speech        —— OpenAI 风格，直接返回音频字节
          {"model":"elevenlabs-tts","input":"要读的文字","voice":"George",
           "response_format":"mp3","speed":1.0}
          → 200 audio/mpeg（原始字节）

        POST /v1/audio/generations   —— 返回 JSON，带可下载 URL
          {"model":"elevenlabs-tts","prompt":"要读的文字","voice":"George"}
          → {"data":[{"url":"http://127.0.0.1:8095/files/elevenlabs_xxx.mp3"}]}
        """
        raw = self.path in ("/v1/audio/speech", "/audio/speech")
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
        except Exception as e:  # noqa: BLE001
            return self._send(400, {"error": {"message": "invalid json: %s" % e}})

        text = (body.get("input") or body.get("text") or body.get("prompt") or "").strip()
        if not text:
            return self._send(400, {"error": {"message": "input 不能为空"}})

        voice = (body.get("voice") or "").strip() or None
        model = (body.get("model") or "").strip()
        if model and "elevenlabs" not in model.lower() and model.lower() != "auto":
            return self._send(400, {"error": {
                "message": "桥接目前只支持 elevenlabs-tts，收到 %s" % model}})

        # ElevenLabs 经典 TTS 没有语速/音量/音调参数，明确拒绝而不是静默丢掉
        for key, base in (("speed", 1.0), ("volume", 0), ("pitch", 0)):
            v = body.get(key)
            if v is None:
                continue
            try:
                fv = float(v)
            except (TypeError, ValueError):
                return self._send(400, {"error": {
                    "message": "%s 必须是数字" % key}})
            if abs(fv - base) > 1e-6:
                return self._send(400, {"error": {
                    "message": "ElevenLabs 暂不支持 %s=%s（只支持语速 1、音量 0、音调 0）"
                               % (key, v)}})

        fmt = (body.get("response_format") or body.get("format")
               or AUDIO_DEFAULT_FORMAT).strip()
        # OpenAI 风格的 response_format 映射到 ElevenLabs 原生 output_format
        # ElevenLabs 原生不产 wav：桥接取 mp3_44100_128 后用本机 ffmpeg 转 wav
        fmt = {"mp3": "mp3_44100_128", "pcm": "pcm_44100",
               "ulaw": "ulaw_8000", "wav": "wav", "wav_8000": "wav_8000"}.get(fmt.lower(), fmt)

        stability = body.get("stability")
        similarity = body.get("similarity")

        try:
            name, size, mime = generate_elevenlabs_speech(
                text, voice=voice, model=None, output_format=fmt,
                stability=stability, similarity=similarity)
        except Exception as e:  # noqa: BLE001
            log("语音合成失败: %s" % e)
            return self._send(502, {"error": {"message": str(e)}})

        url = "http://127.0.0.1:%d/files/%s" % (PORT, name)
        if raw:
            return self._send(200, (IMAGE_DIR / name).read_bytes(), mime)
        return self._send(200, {
            "created": int(time.time()),
            "model": "elevenlabs-tts",
            "engine": "elevenlabs",
            "engine_label": "ElevenLabs",
            "format": fmt,
            "size": size,
            "data": [{"url": url}],
        })

    def _handle_video(self):
        """POST /v1/videos/generations —— 网页端视频生成。

        请求（OpenAI 风格 + 分镜扩展字段）：
          {"model":"jimeng-video","prompt":"...","duration":5,"ratio":"9:16",
           "resolution":"720P","images":["data:image/png;base64,..."],
           "first_frame":"...","last_frame":"..."}
        响应：{"engine":"jimeng","data":[{"url":"http://127.0.0.1:8095/files/x.mp4"}]}
        """
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
        except Exception as e:  # noqa: BLE001
            return self._send(400, {"error": {"message": "invalid json: %s" % e}})

        prompt = (body.get("prompt") or "").strip()
        if not prompt:
            return self._send(400, {"error": {"message": "prompt 不能为空"}})

        model = (body.get("model") or "").strip().lower()
        engine = video_engine_of(model)

        # 首帧/尾帧优先，再拼接参考图
        images = []
        for key in ("first_frame", "last_frame"):
            v = body.get(key)
            if v:
                images.append(v)
        for v in (body.get("images") or []):
            if v:
                images.append(v)

        try:
            duration = int(body.get("duration") or 5)
        except Exception:  # noqa: BLE001
            duration = 5
        ratio = (body.get("ratio") or "").strip() or os.environ.get("VIDEO_RATIO", "9:16")
        resolution = (body.get("resolution") or "720P").strip()
        mode = (body.get("mode") or "").strip()

        try:
            urls, engine, attempt = generate_video_with_fallback(
                prompt, engine=engine, images=images, duration=duration,
                ratio=ratio, resolution=resolution, model=model, mode=mode)
        except Exception as e:  # noqa: BLE001
            log("视频生成失败: %s" % e)
            return self._send(502, {"error": {"message": str(e)}})

        return self._send(200, {
            "created": int(time.time()),
            "model": "%s-video" % engine,
            "engine": engine,
            "engine_label": VIDEO_LABEL.get(engine, engine),
            "attempt": attempt,
            "duration": duration,
            "ratio": ratio,
            "data": [{"url": u} for u in urls],
        })

    def _handle_chat(self):  # noqa: C901
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
        except Exception as e:  # noqa: BLE001
            return self._send(400, {"error": {"message": "invalid json: %s" % e}})

        messages = body.get("messages") or []
        if not messages:
            return self._send(400, {"error": {"message": "messages 不能为空"}})
        prompt = build_chat_prompt(messages)
        if not prompt:
            return self._send(400, {"error": {"message": "prompt 为空"}})

        model = body.get("model") or "doubao-web"
        stream = bool(body.get("stream"))
        cid = "chatcmpl-" + uuid.uuid4().hex[:24]
        created = int(time.time())

        if not stream:
            try:
                with GEN_LOCK:
                    text = generate_chat(prompt)
            except Exception as e:  # noqa: BLE001
                log("chat 失败: %s" % e)
                return self._send(502, {"error": {"message": str(e)}})
            return self._send(200, {
                "id": cid, "object": "chat.completion", "created": created, "model": model,
                "choices": [{
                    "index": 0,
                    "message": {"role": "assistant", "content": text},
                    "finish_reason": "stop",
                }],
                "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            })

        # 流式：SSE 无 Content-Length，靠关闭连接界定结束
        self.close_connection = True
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()
        except Exception:  # noqa: BLE001
            return

        def emit(delta=None, finish=False):
            chunk = {
                "id": cid, "object": "chat.completion.chunk", "created": created, "model": model,
                "choices": [{
                    "index": 0,
                    "delta": {"content": delta} if delta else ({} if finish else {"role": "assistant"}),
                    "finish_reason": "stop" if finish else None,
                }],
            }
            try:
                self.wfile.write(b"data: " + json.dumps(chunk, ensure_ascii=False).encode("utf-8") + b"\n\n")
                self.wfile.flush()
            except Exception:  # noqa: BLE001
                pass

        emit()
        try:
            with GEN_LOCK:
                generate_chat(prompt, on_delta=lambda d: emit(d))
        except Exception as e:  # noqa: BLE001
            log("chat 失败: %s" % e)
            emit("（豆包网页出错：%s）" % e, finish=True)
        else:
            emit(finish=True)
        try:
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        except Exception:  # noqa: BLE001
            pass


def main():
    try:  # pythonw / 管道环境下 stdout 可能不可用，中文还可能撞 GBK 编码
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    BASE_DIR.mkdir(parents=True, exist_ok=True)
    IMAGE_DIR.mkdir(parents=True, exist_ok=True)
    log("浏览器桥接生图服务 启动 http://127.0.0.1:%d  实例=%s" % (PORT, INSTANCE))
    if ensure_daemon():
        code, out = bsk(["browsers"], timeout=30)
        log("浏览器: %s" % " | ".join(l.strip() for l in out.splitlines()[1:] if l.strip())[:300])
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    srv.serve_forever()


if __name__ == "__main__":
    main()
