# -*- coding: utf-8 -*-
"""浏览器桥接生图服务 · 桌面控制面板（按需模式）

本程序是桥接的「仪表盘 + 遥控器」：
  - 桥接本体 bridge.py 只在你想用的时候手动启动，不设开机自启、不设看门狗；
  - 关掉这个窗口不会停掉桥接，只是看不到状态；
  - 想彻底停掉，点「停止」。
"""
import ctypes
import json
import os
import queue
import subprocess
import sys
import threading
import time
import urllib.request

import tkinter as tk
from tkinter import font as tkfont

def _app_dir():
    """源码运行时 = 本文件所在目录；打包成 exe 后 = exe 所在目录。"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


DIR = _app_dir()
BRIDGE = os.path.join(DIR, "bridge.py")
PIDFILE = os.path.join(DIR, "watchdog.pid")
BRIDGE_LOG = os.path.join(DIR, "bridge.log")
ICO = os.path.join(DIR, "bridge.ico")

# 解释器：打包后用的是 exe 自身；源码运行时用当前解释器。
PY = sys.executable
PYW = PY.replace("python.exe", "pythonw.exe") if not getattr(sys, "frozen", False) else PY

HEALTH = "http://127.0.0.1:8095/health"
CDP = "http://127.0.0.1:9333/json"

FLAGS = 0x00000008 | 0x00000200 | 0x08000000  # DETACHED|NEW_GROUP|NO_WINDOW
NOWIN = 0x08000000

C_BG = "#F4F5F7"
C_CARD = "#FFFFFF"
C_TEXT = "#111827"
C_MUTED = "#6B7280"
C_OK = "#16A34A"
C_BAD = "#DC2626"
C_WARN = "#D97706"
C_LINE = "#E5E7EB"
C_ACCENT = "#2563EB"

Q = queue.Queue()

QUARK_PORTS = ("9333", "9335", "9334", "9336")


# ---------------------------------------------------------------- 探测

def _get(url, timeout=3):
    try:
        op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with op.open(url, timeout=timeout) as r:
            return r.read()
    except Exception:  # noqa: BLE001
        return None


def check_bridge():
    b = _get(HEALTH, 3)
    if not b:
        return False, "无响应"
    try:
        d = json.loads(b.decode("utf-8"))
    except Exception:  # noqa: BLE001
        return False, "返回异常"
    return bool(d.get("ok")), (d.get("instance") or "")[:8]


def check_watchdog():
    try:
        with open(PIDFILE, encoding="utf-8") as f:
            pid = int((f.read() or "0").strip())
    except Exception:  # noqa: BLE001
        return False, "未运行"
    if pid <= 0:
        return False, "未运行"
    try:
        import psutil
        if psutil.pid_exists(pid) and psutil.Process(pid).is_running():
            return True, "pid %d" % pid
    except Exception:  # noqa: BLE001
        pass
    return False, "未运行"


def check_cdp():
    """当前所选浏览器的调试端口是否在线（Chrome 9222 / 夸克 9333~9336）。"""
    if get_browser() == "chrome":
        b = _get("http://127.0.0.1:9222/json/version", 2)
        if not b:
            return False, "未监听"
        try:
            d = json.loads(b.decode("utf-8"))
            return True, (d.get("Browser") or "").split("/")[0] or "在线"
        except Exception:  # noqa: BLE001
            return True, "在线"
    for p in QUARK_PORTS:
        b = _get("http://127.0.0.1:%s/json/version" % p, 2)
        if not b:
            continue
        try:
            d = json.loads(b.decode("utf-8"))
            return True, (d.get("Browser") or "").split("/")[0] or "在线"
        except Exception:  # noqa: BLE001
            return True, "在线"
    return False, "未监听"


def browser_list_url():
    """当前所选浏览器 CDP /json/list 的地址（拿不到返回 None）。"""
    if get_browser() == "chrome":
        if _get("http://127.0.0.1:9222/json/version", 1):
            return "http://127.0.0.1:9222/json/list"
        return None
    for p in QUARK_PORTS:
        if _get("http://127.0.0.1:%s/json/version" % p, 1):
            return "http://127.0.0.1:%s/json/list" % p
    return None


def doubao_tab_count():
    u = browser_list_url()
    b = _get(u, 2) if u else None
    if not b:
        return 0
    try:
        ts = json.loads(b.decode("utf-8"))
    except Exception:  # noqa: BLE001
        return 0
    return sum(1 for t in ts
               if t.get("type") == "page" and "doubao.com/chat" in (t.get("url") or ""))


def deep_login():
    """真实探一次豆包登录态（较慢，只在启动/手动刷新时调）。"""
    py = PY if os.path.exists(PY) else (PYW if os.path.exists(PYW) else None)
    if not py:
        return None, "找不到 python"
    code = "import doubao_cdp_driver as d;print(d.ready())"
    try:
        r = subprocess.run([py, "-c", code], cwd=DIR, capture_output=True,
                           text=True, timeout=30, creationflags=NOWIN)
        out = (r.stdout or "").strip().splitlines()
        if not out:
            return None, "探测失败"
        d = eval(out[-1], {"__builtins__": {}}, {})  # noqa: S307 - 自家脚本输出
        if d.get("logged_in"):
            return True, "已登录"
        if d.get("tab"):
            return False, "标签页在但未登录"
        return False, "无豆包标签页"
    except Exception as e:  # noqa: BLE001
        return None, "探测超时/异常"


# ---------------------------------------------------------------- 动作

def _popen(args):
    return subprocess.Popen(args, cwd=DIR, creationflags=FLAGS,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            close_fds=True)


def start_bridge():
    """启动桥接服务。

    源码运行：pythonw.exe bridge.py
    打包成 exe：同一个 exe 带 --bridge 参数，内部直接跑 bridge.main()
    """
    if getattr(sys, "frozen", False):
        exe = sys.executable
        _popen([exe, "--bridge"])
        return
    exe = PYW if os.path.exists(PYW) else PY
    _popen([exe, BRIDGE])


def quark_debug_ok():
    """夸克调试端口 9333/9334/9335/9336 任意一个在线即算可用。"""
    for p in QUARK_PORTS:
        if _get("http://127.0.0.1:%s/json/version" % p, 1):
            return True
    return False


def start_quark():
    """带调试端口启动夸克。

    注意不能直接 Popen：本进程若在 Job Object 里（自动化会话/部分启动方式），
    子进程会一起被回收。cmd start 会让新进程挂在 explorer 名下，逃出 Job。
    """
    exe = r"C:\Program Files\Quark\quark.exe"
    if not os.path.exists(exe):
        return False, "找不到夸克（C:\\Program Files\\Quark\\quark.exe）"
    args = '--remote-debugging-port=9336'
    # 可选 PAC：优先环境变量 BRIDGE_PAC，其次本机 gh-proxy.pac。
    # 不存在就不加，否则夸克会因为 file:/// 无效路径启动异常。
    pac = os.environ.get("BRIDGE_PAC", "")
    if not pac:
        cand = os.path.join(os.path.expanduser("~"), ".workbuddy", "gh-proxy.pac")
        pac = cand if os.path.exists(cand) else ""
    if pac:
        args += ' --proxy-pac-url="file:///%s"' % pac.replace("\\", "/")
    subprocess.Popen('cmd /c start "" "%s" %s' % (exe, args),
                     shell=True, cwd=DIR,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return True, "已发出启动命令"


def _find_chrome():
    """跨机器探测 Chrome，避免写死个人路径。"""
    cands = [
        os.environ.get("CHROME_EXE", ""),
        os.path.join(os.environ.get("LOCALAPPDATA", ""), r"Google\Chrome\Bin\chrome.exe"),
        os.path.join(os.environ.get("LOCALAPPDATA", ""), r"Google\Chrome\Application\chrome.exe"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ]
    for c in cands:
        if c and os.path.exists(c):
            return c
    return ""


CHROME_EXE = _find_chrome()


def start_chrome():
    """带调试端口启动 Chrome（9222，固定独立 user-data-dir）。"""
    if not os.path.exists(CHROME_EXE):
        return False, "找不到 Chrome（%s）" % CHROME_EXE
    args = ('--remote-debugging-port=9222 '
            '--user-data-dir="C:\\ChromeDebugTmp"')
    subprocess.Popen('cmd /c start "" "%s" %s' % (CHROME_EXE, args),
                     shell=True, cwd=DIR,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return True, "已发出启动命令"


BROWSER_CFG = os.path.join(DIR, "browser.cfg")


def get_browser():
    """读 browser.cfg：'chrome' 用 Chrome(9222)，其它/缺省用夸克(9333~9336)。"""
    try:
        v = open(BROWSER_CFG, encoding="utf-8").read().strip().lower()
    except Exception:  # noqa: BLE001
        return "quark"
    return "chrome" if v == "chrome" else "quark"


def set_browser(name):
    with open(BROWSER_CFG, "w", encoding="utf-8") as f:
        f.write("chrome" if name == "chrome" else "quark")


def browser_debug_ok(name):
    if name == "chrome":
        return bool(_get("http://127.0.0.1:9222/json/version", 1))
    return quark_debug_ok()


def start_browser(name):
    return start_chrome() if name == "chrome" else start_quark()


def wait_browser(name, timeout=25):
    for _ in range(int(timeout / 1.5)):
        time.sleep(1.5)
        if browser_debug_ok(name):
            return True
    return False


def kill_port(port=8095):
    try:
        import psutil
        me = os.getpid()
        for c in psutil.net_connections(kind="inet"):
            if c.laddr and c.laddr.port == port and c.status == psutil.CONN_LISTEN and c.pid:
                if c.pid != me:
                    psutil.Process(c.pid).kill()
                    return True
    except Exception:  # noqa: BLE001
        pass
    return False


# ---------------------------------------------------------------- 界面

class Panel:
    def __init__(self, root):
        self.root = root
        self.busy = False
        self.rows = {}
        root.title("浏览器桥接生图服务")
        root.configure(bg=C_BG)
        root.geometry("486x452")
        root.resizable(False, False)
        try:
            if os.path.exists(ICO):
                root.iconbitmap(ICO)
        except Exception:  # noqa: BLE001
            pass

        self.f_ui = tkfont.Font(family="Microsoft YaHei UI", size=9)
        self.f_bold = tkfont.Font(family="Microsoft YaHei UI", size=9, weight="bold")
        self.f_h1 = tkfont.Font(family="Microsoft YaHei UI", size=14, weight="bold")
        self.f_small = tkfont.Font(family="Microsoft YaHei UI", size=8)

        self._build()
        self.root.after(80, self._pump)
        self._preview(BRIDGE_LOG)
        threading.Thread(target=self._loop, daemon=True).start()
        threading.Thread(target=self._deep_once, daemon=True).start()
        threading.Thread(target=self._autostart, daemon=True).start()

    def _autostart(self):
        """打开面板 = 表达「我要用」；桥接没跑拉桥接，夸克没带调试端口拉夸克。"""
        time.sleep(1.5)
        if not check_bridge()[0]:
            Q.put(("msg", "桥接没在跑，正在启动…"))
            start_bridge()
            for _ in range(10):
                time.sleep(1.5)
                if check_bridge()[0]:
                    break
        ok, txt = check_bridge()
        if ok:
            Q.put(("msg", "桥接已启动（%s）" % txt))
        else:
            Q.put(("msg", "启动失败，点「看日志」看报错。"))
        Q.put(("status", {
            "bridge": check_bridge(), "watchdog": check_watchdog(),
            "cdp": check_cdp(), "tabs": doubao_tab_count()}))

        # 浏览器调试端口：不在就自动带参拉起所选浏览器（夸克/Chrome）
        bname = get_browser()
        if not browser_debug_ok(bname):
            label = "Chrome" if bname == "chrome" else "夸克"
            Q.put(("msg", "%s没带调试端口，正在自动启动…" % label))
            okq, msgq = start_browser(bname)
            if okq and wait_browser(bname):
                Q.put(("msg", "%s已带调试端口启动，桥接可以驱动浏览器了。" % label))
            elif okq:
                Q.put(("msg", "%s启动命令已发出但调试端口还没就绪，等 30 秒后点「刷新」。" % label))
            else:
                Q.put(("msg", msgq))
        Q.put(("status", {
            "bridge": check_bridge(), "watchdog": check_watchdog(),
            "cdp": check_cdp(), "tabs": doubao_tab_count()}))

    def _build(self):
        head = tk.Frame(self.root, bg=C_BG)
        head.pack(fill="x", padx=18, pady=(16, 8))
        tk.Label(head, text="浏览器桥接生图服务", bg=C_BG, fg=C_TEXT,
                 font=self.f_h1).pack(anchor="w")
        tk.Label(head, text="Toonflow 生图/生视频/语音走本机 127.0.0.1:8095",
                 bg=C_BG, fg=C_MUTED, font=self.f_small).pack(anchor="w", pady=(2, 0))

        card = tk.Frame(self.root, bg=C_CARD, highlightbackground=C_LINE,
                        highlightthickness=1)
        card.pack(fill="x", padx=18, pady=(4, 10))

        items = [
            ("bridge", "桥接服务  127.0.0.1:8095"),
            ("watchdog", "看门狗（已停用·按需模式）"),
            ("cdp", "浏览器调试端口（夸克/Chrome）"),
            ("login", "豆包登录态"),
        ]
        for i, (key, label) in enumerate(items):
            row = tk.Frame(card, bg=C_CARD)
            row.pack(fill="x", padx=14, pady=(10 if i == 0 else 7, 0))
            dot = tk.Canvas(row, width=10, height=10, bg=C_CARD,
                            highlightthickness=0)
            dot.create_oval(1, 1, 9, 9, fill=C_MUTED, outline="")
            dot.pack(side="left", padx=(0, 8))
            tk.Label(row, text=label, bg=C_CARD, fg=C_TEXT,
                     font=self.f_ui).pack(side="left")
            val = tk.Label(row, text="检测中…" if key != "login" else "探测中…", bg=C_CARD, fg=C_MUTED,
                           font=self.f_bold)
            val.pack(side="right")
            self.rows[key] = (dot, val)

        tk.Frame(card, bg=C_CARD, height=10).pack(fill="x")

        btns = tk.Frame(self.root, bg=C_BG)
        btns.pack(fill="x", padx=18)

        self._btn(btns, "启动桥接", self.act_start, C_ACCENT, "white", 0, 0, 2)
        self._btn(btns, "启动浏览器", self.act_browser, C_CARD, C_TEXT, 0, 2, 1)
        self._btn(btns, "停止", self.act_stop, C_CARD, C_TEXT, 0, 3, 1)
        self._btn(btns, "看日志", self.act_log, C_CARD, C_TEXT, 1, 0, 1)
        self._btn(btns, "打开目录", self.act_dir, C_CARD, C_TEXT, 1, 1, 1)
        self._btn(btns, "刷新", self.act_refresh, C_CARD, C_TEXT, 1, 2, 1)
        self._btn(btns, "重启", self.act_restart, C_CARD, C_TEXT, 1, 3, 1)
        for c in range(4):
            btns.columnconfigure(c, weight=1)

        # 浏览器选择行：夸克 / Chrome 单选
        brow = tk.Frame(self.root, bg=C_BG)
        brow.pack(fill="x", padx=18)
        self.bvar = tk.StringVar(value=get_browser())
        tk.Label(brow, text="浏览器：", bg=C_BG, fg=C_MUTED,
                 font=self.f_ui).pack(side="left")
        for text, val in (("夸克（9336）", "quark"), ("Chrome（9222）", "chrome")):
            rb = tk.Radiobutton(brow, text=text, variable=self.bvar, value=val,
                                command=self.act_switch_browser, bg=C_BG,
                                font=self.f_ui, cursor="hand2",
                                activebackground=C_BG, highlightthickness=0)
            rb.pack(side="left", padx=(0, 10))

        foot = tk.Frame(self.root, bg=C_BG)
        foot.pack(fill="both", expand=True, padx=18, pady=(10, 14))
        self.msg = tk.Label(foot, text="", bg=C_BG, fg=C_MUTED,
                            font=self.f_small, anchor="w", justify="left")
        self.msg.pack(fill="x")

        self.logbox = tk.Text(foot, height=6, bg="#0F172A", fg="#CBD5E1",
                              font=("Consolas", 8), relief="flat",
                              padx=8, pady=6, wrap="none")
        self.logbox.pack(fill="both", expand=True, pady=(6, 0))
        self.logbox.configure(state="disabled")

    def _btn(self, parent, text, cmd, bg, fg, r, c, span):
        b = tk.Button(parent, text=text, command=cmd, bg=bg, fg=fg,
                      font=self.f_ui, relief="flat", bd=0,
                      activebackground=bg, activeforeground=fg,
                      cursor="hand2", padx=8, pady=7)
        b.grid(row=r, column=c, columnspan=span, sticky="ew",
               padx=(0 if c == 0 else 6, 0), pady=(0 if r == 0 else 6, 0))
        return b

    # ------------------------------------------------------------ 状态刷新

    def _loop(self):
        while True:
            try:
                st = {
                    "bridge": check_bridge(),
                    "watchdog": check_watchdog(),
                    "cdp": check_cdp(),
                    "tabs": doubao_tab_count(),
                }
                Q.put(("status", st))
            except Exception as e:  # noqa: BLE001
                Q.put(("status", {"err": str(e)}))
            time.sleep(3)

    def _deep_once(self):
        ok, txt = deep_login()
        Q.put(("login", (ok, txt)))

    def _pump(self):
        try:
            while True:
                kind, payload = Q.get_nowait()
                if kind == "status":
                    self._apply(payload)
                elif kind == "login":
                    self._set_row("login", payload[0], payload[1])
                elif kind == "msg":
                    self.msg.configure(text=payload)
                elif kind == "log":
                    self._show_log(payload)
        except queue.Empty:
            pass
        self.root.after(250, self._pump)

    def _set_row(self, key, ok, text, muted=False):
        dot, val = self.rows[key]
        if muted:
            color = C_MUTED
        else:
            color = C_OK if ok is True else (C_BAD if ok is False else C_WARN)
        dot.delete("all")
        dot.create_oval(1, 1, 9, 9, fill=color, outline="")
        val.configure(text=text, fg=color)

    def _apply(self, st):
        if "err" in st:
            self.msg.configure(text="检测异常：" + st["err"])
            return
        ok, txt = st["bridge"]
        self._set_row("bridge", ok, ("正常 " + txt) if ok else "未运行")
        ok2, txt2 = st["watchdog"]
        if ok2:
            self._set_row("watchdog", True, "运行中 " + txt2)
        else:
            self._set_row("watchdog", None, "已停用", muted=True)
        ok3, txt3 = st["cdp"]
        self._set_row("cdp", ok3, txt3 if ok3 else "未启动")
        if not ok3:
            self._set_row("login", None, "浏览器未连上")
        elif st["tabs"] == 0:
            self._set_row("login", False, "无豆包标签页")

        if not self.busy:
            if ok and ok3:
                self.msg.configure(text="桥接正常，Toonflow 里直接点生成即可。")
            elif not ok3:
                self.msg.configure(
                    text="浏览器没带调试端口 —— 点「启动浏览器」，或面板打开时会自动尝试启动。")
            else:
                self.msg.configure(text="桥接没在跑，点「启动桥接」。")

    # ------------------------------------------------------------ 按钮动作

    def _run_bg(self, fn, msg):
        if self.busy:
            return
        self.busy = True
        self.msg.configure(text=msg)

        def work():
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                Q.put(("msg", "操作失败：%s" % e))
            finally:
                self.busy = False
        threading.Thread(target=work, daemon=True).start()

    def act_start(self):
        def job():
            ok, txt = check_bridge()
            if ok:
                Q.put(("msg", "桥接已经在跑了（%s）。" % txt))
            else:
                if kill_port():
                    time.sleep(1)
                start_bridge()
                for _ in range(10):
                    time.sleep(1.5)
                    if check_bridge()[0]:
                        break
                ok2, txt2 = check_bridge()
                if ok2:
                    Q.put(("msg", "桥接已启动（%s），可以直接生成了。" % txt2))
                else:
                    Q.put(("msg", "没起来，点「看日志」看具体报错。"))
            Q.put(("status", {
                "bridge": check_bridge(), "watchdog": check_watchdog(),
                "cdp": check_cdp(), "tabs": doubao_tab_count()}))
        self._run_bg(job, "正在启动桥接…")

    def act_stop(self):
        def job():
            if kill_port():
                time.sleep(1.2)
                Q.put(("msg", "桥接已停止。按需模式：它不会自己回来，要用了点「启动桥接」。"))
            else:
                Q.put(("msg", "没找到正在监听的桥接进程（本来就没跑）。"))
            Q.put(("status", {
                "bridge": check_bridge(), "watchdog": check_watchdog(),
                "cdp": check_cdp(), "tabs": doubao_tab_count()}))
        self._run_bg(job, "正在停止桥接…")

    def act_restart(self):
        def job():
            killed = kill_port()
            time.sleep(1.2)
            start_bridge()
            time.sleep(3.5)
            ok, txt = check_bridge()
            Q.put(("msg", ("已重启，" if killed else "未找到旧进程，已启动，")
                   + ("当前正常 " + txt if ok else "还没起来，稍等或看日志")))
            Q.put(("status", {
                "bridge": check_bridge(), "watchdog": check_watchdog(),
                "cdp": check_cdp(), "tabs": doubao_tab_count()}))
        self._run_bg(job, "正在重启桥接…")

    def act_browser(self):
        def job():
            bname = get_browser()
            label = "Chrome" if bname == "chrome" else "夸克"
            if browser_debug_ok(bname):
                Q.put(("msg", "%s调试端口已在线，不用重复启动。" % label))
                return
            Q.put(("msg", "正在启动%s…" % label))
            ok, msg = start_browser(bname)
            if ok and wait_browser(bname):
                Q.put(("msg", "%s已带调试端口启动。" % label))
            elif ok:
                Q.put(("msg", "启动命令已发出但端口还没就绪；30 秒后点「刷新」。"))
            else:
                Q.put(("msg", msg))
            Q.put(("status", {
                "bridge": check_bridge(), "watchdog": check_watchdog(),
                "cdp": check_cdp(), "tabs": doubao_tab_count()}))
        self._run_bg(job, "启动浏览器中…")

    def act_switch_browser(self):
        """切换单选时：记住选择；桥接在跑则提示需重启桥接使 CDP_PORT 生效。"""
        name = self.bvar.get()
        set_browser(name)
        label = "Chrome（9222）" if name == "chrome" else "夸克（9333~9336）"
        if check_bridge()[0]:
            Q.put(("msg", "已切换浏览器为%s。桥接正在跑，重启桥接后生效（点「重启」）。" % label))
        else:
            Q.put(("msg", "已切换浏览器为%s，下次启动桥接自动生效。" % label))
        Q.put(("status", {
            "bridge": check_bridge(), "watchdog": check_watchdog(),
            "cdp": check_cdp(), "tabs": doubao_tab_count()}))

    def act_refresh(self):
        self._run_bg(lambda: (Q.put(("status", {
            "bridge": check_bridge(), "watchdog": check_watchdog(),
            "cdp": check_cdp(), "tabs": doubao_tab_count()})),
            Q.put(("login", deep_login())), Q.put(("msg", "已刷新"))), "刷新中…")

    def act_log(self):
        try:
            os.startfile(BRIDGE_LOG)
        except Exception:  # noqa: BLE001
            Q.put(("msg", "打不开日志文件"))
        self._preview(BRIDGE_LOG)

    def act_dir(self):
        try:
            os.startfile(DIR)
        except Exception:  # noqa: BLE001
            Q.put(("msg", "打不开目录"))

    def _preview(self, path):
        try:
            with open(path, "rb") as f:
                f.seek(0, os.SEEK_END)
                size = f.tell()
                f.seek(max(0, size - 6000))
                txt = f.read().decode("utf-8", "replace")
            lines = [l for l in txt.splitlines() if l.strip()][-12:]
            Q.put(("log", "\n".join(lines)))
        except Exception:  # noqa: BLE001
            pass

    def _show_log(self, txt):
        self.logbox.configure(state="normal")
        self.logbox.delete("1.0", "end")
        self.logbox.insert("1.0", txt)
        self.logbox.see("end")
        self.logbox.configure(state="disabled")


def _run_bridge_embedded():
    """在打包后的 exe 里跑桥接服务本体（不启动面板 UI）。"""
    try:
        if DIR not in sys.path:
            sys.path.insert(0, DIR)
        import bridge as _b
        _b.main()
    except Exception as ex:  # noqa: BLE001
        try:
            ctypes.windll.user32.MessageBoxW(
                0, "桥接服务启动失败：\n%s" % ex, "浏览器桥接生图服务", 0x10)
        except Exception:  # noqa: BLE001
            pass


def main():
    # 打包成单文件 exe 后，带 --bridge 就只跑桥接服务（不开面板窗口）
    if "--bridge" in sys.argv:
        _run_bridge_embedded()
        return

    # 单实例
    try:
        ctypes.windll.kernel32.CreateMutexW(None, False, "Global\\BrowserBridgePanel")
        if ctypes.windll.kernel32.GetLastError() == 183:
            ctypes.windll.user32.MessageBoxW(
                0, "面板已经在运行了。", "浏览器桥接生图服务", 0x40)
            return
    except Exception:  # noqa: BLE001
        pass

    root = tk.Tk()
    Panel(root)
    root.mainloop()


if __name__ == "__main__":
    main()
