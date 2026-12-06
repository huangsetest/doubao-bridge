# -*- coding: utf-8 -*-
"""豆包桥接看门狗 —— 确保 http://127.0.0.1:8095 一直活着。

历史坑（2026-12-03 排查）：
1. 老版本每 20s 探 /health，而 /health 里同步跑 bsk（最长 20s），探针 6s 就超时，
   于是被判定「死了」→ 反复拉起新 bridge → 每十几分钟闪一次黑框。
2. 拉起用 python.exe + DETACHED_PROCESS，bridge 本身没有控制台，它再调
   bsk.exe（console 程序）时 Windows 会新分配控制台窗口 → 生成时不断闪黑框。
3. 端口已被占也照样拉起，产生僵尸 python 进程。

现在：
- 探针 12s 超时、连续 3 次失败才动手。
- 动手前先连一下 8095 端口，已经有人监听就绝不再拉，直接算恢复。
- 统一用 pythonw.exe（无控制台）+ CREATE_NO_WINDOW，子进程 bsk 也设了
  CREATE_NO_WINDOW（见 bridge.py 的 NO_WINDOW）。
"""
import os
import socket
import subprocess
import sys
import time
import urllib.request

PYW = r"C:\Users\Administrator\AppData\Local\Programs\Python\Python312\pythonw.exe"
PY = r"C:\Users\Administrator\AppData\Local\Programs\Python\Python312\python.exe"
BRIDGE = r"C:\doubao-bridge\bridge.py"
WORKDIR = r"C:\doubao-bridge"
LOG = r"C:\doubao-bridge\watchdog.log"
PIDFILE = r"C:\doubao-bridge\watchdog.pid"
HEALTH = "http://127.0.0.1:8095/health"

# DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
FLAGS = 0x00000008 | 0x00000200 | 0x08000000
INTERVAL = 20
TIMEOUT = 12


def log(msg):
    line = time.strftime("[%Y-%m-%d %H:%M:%S] ") + msg
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:  # noqa: BLE001
        pass


def port_open(port=8095, timeout=2):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except Exception:  # noqa: BLE001
        return False


def _pid_alive(pid):
    """进程是否还活着（纯 ctypes，不依赖 psutil）。"""
    try:
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, int(pid))  # QUERY_LIMITED_INFORMATION
        if not h:
            return False
        try:
            code = ctypes.c_ulong()
            if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
                return False
            return code.value == 259  # STILL_ACTIVE
        finally:
            k32.CloseHandle(h)
    except Exception:  # noqa: BLE001
        return False


def running_pid():
    """已在跑就返回它的 pid，否则 None。"""
    try:
        with open(PIDFILE, encoding="utf-8") as f:
            pid = int((f.read() or "0").strip())
    except Exception:  # noqa: BLE001
        return None
    return pid if pid > 0 and _pid_alive(pid) else None


def write_pid():
    try:
        with open(PIDFILE, "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))
    except Exception:  # noqa: BLE001
        pass


def clear_pid():
    try:
        with open(PIDFILE, encoding="utf-8") as f:
            mine = (f.read() or "").strip() == str(os.getpid())
        if mine:
            os.remove(PIDFILE)
    except Exception:  # noqa: BLE001
        pass


def healthy():
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(HEALTH, timeout=TIMEOUT) as r:
            return b'"ok"' in r.read()
    except Exception:  # noqa: BLE001
        return False


def spawn_bridge():
    if port_open():
        # 端口还在人就在，只是 /health 慢（正在生成图片）——绝不重复拉起
        log("端口 8095 仍在监听，跳过拉起")
        return True
    exe = PYW if os.path.exists(PYW) else PY
    try:
        lf = open(os.path.join(WORKDIR, "bridge_watchdog_out.log"), "ab")
        subprocess.Popen(
            [exe, BRIDGE], cwd=WORKDIR, stdout=lf, stderr=lf,
            creationflags=FLAGS, close_fds=True,
        )
        log("已拉起 bridge.py (%s)" % os.path.basename(exe))
        return True
    except Exception as e:  # noqa: BLE001
        log("拉起失败: %s" % e)
        return False


def main():
    pid = running_pid()
    if pid and pid != os.getpid():
        log("已有看门狗在跑 (pid=%d)，本实例退出" % pid)
        return
    write_pid()
    log("看门狗启动 (pid=%d)" % os.getpid())
    # 冷启动别等三次探测（那要 90 秒），端口没人就直接拉
    if not port_open():
        spawn_bridge()
    fails = 0
    try:
        while True:
            try:
                if healthy():
                    if fails:
                        log("恢复正常")
                    fails = 0
                else:
                    fails += 1
                    log("探测失败 (%d)" % fails)
                    if fails >= 3:
                        if spawn_bridge():
                            fails = 0
                        time.sleep(15)
            except Exception as e:  # noqa: BLE001
                log("看门狗异常: %s" % e)
            time.sleep(INTERVAL)
    finally:
        clear_pid()


if __name__ == "__main__":
    main()
