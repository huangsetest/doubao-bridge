#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""仙宫云桥 8189 托管模块 —— 由豆包桥(8095)按需拉起，对外只暴露一个服务。

设计要点：
  - 懒启动：只有仙宫云视频请求进来时才拉起 comfyui-bridge.exe，
    平时不占内存、不开端口。用户只需启动豆包桥一个服务。
  - 单实例：全局锁 + 健康探活，绝不重复拉起（避开 SO_REUSEADDR 双绑定坑，
    两个进程抢同一端口会让请求随机分发、行为时好时坏）。
  - 复用外部实例：若老板已手动开了「云桥Comfy启动器」（8189 健康），
    直接复用，不抢占、不关闭。
  - 退出清理：atexit 只关掉「本模块拉起的」进程，不碰外部实例。

注意：comfyui-bridge.exe 是 Rust 编译的黑盒，封装了仙宫云私有 API
（api.xiangongyun.com/open/instance/*）与加密鉴权，无法用 Python 重写；
本模块只托管它的生命周期，不试图替代其功能。
"""
import atexit
import os
import subprocess
import threading
import time
import urllib.request

CLOUD_ROOT = os.environ.get(
    "XIANGONGYUN_ROOT", r"C:\Users\Administrator\Downloads\云桥ComfyUI整合包v1.0")
BRIDGE_DIR = os.path.join(CLOUD_ROOT, "cloud-bridge")
BRIDGE_EXE = os.path.join(BRIDGE_DIR, "comfyui-bridge.exe")
BRIDGE_PORT = 8189
BASE = "http://127.0.0.1:%d" % BRIDGE_PORT

_lock = threading.Lock()
_proc = None  # 本模块拉起的进程；外部实例恒为 None


def _say(log, msg):
    if log:
        log("云桥托管：" + str(msg))


def healthy(timeout=2):
    """8189 是否健康：status 端点返回 200 且含 session 字段。"""
    try:
        import json
        d = json.load(urllib.request.urlopen(BASE + "/bridge/api/status", timeout=timeout))
        return isinstance(d, dict) and "session" in d
    except Exception:
        return False


def ensure(log=None, timeout=60):
    """确保 8189 可用；不可用则懒启动。返回 True/False。"""
    global _proc
    if healthy():
        return True
    with _lock:
        if healthy():
            return True
        if not os.path.exists(BRIDGE_EXE):
            _say(log, "找不到 comfyui-bridge.exe：%s" % BRIDGE_EXE)
            return False
        _say(log, "懒启动 8189 云桥（cwd=%s）" % BRIDGE_DIR)
        try:
            flags = 0
            if os.name == "nt":
                flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            _proc = subprocess.Popen(
                [BRIDGE_EXE, "--mode", "cloud", "--no-browser", "--no-spawn"],
                cwd=BRIDGE_DIR, creationflags=flags,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL)
        except Exception as e:
            _say(log, "启动失败 %s %s" % (type(e).__name__, str(e)[:120]))
            _proc = None
            return False
        deadline = time.time() + timeout
        while time.time() < deadline:
            if healthy():
                _say(log, "8189 就绪 pid=%s" % _proc.pid)
                return True
            if _proc.poll() is not None:
                _say(log, "云桥进程提前退出 code=%s" % _proc.returncode)
                _proc = None
                return False
            time.sleep(1)
        _say(log, "启动超时 %.0fs" % timeout)
        return False


def _cleanup():
    """只关闭本模块拉起的进程；外部实例不碰。"""
    global _proc
    p = _proc
    if p is None:
        return
    _proc = None
    if p.poll() is not None:
        return
    try:
        urllib.request.urlopen(BASE + "/bridge/api/shutdown", timeout=2).read()
    except Exception:
        pass
    for _ in range(10):
        if p.poll() is not None:
            break
        time.sleep(0.3)
    if p.poll() is None:
        try:
            p.terminate()
        except Exception:
            pass


atexit.register(_cleanup)


def shutdown(log=None):
    """显式关闭（供豆包桥按需调用）。"""
    _say(log, "关闭托管云桥")
    _cleanup()


def ready():
    """给 /v1/engines 探活用，不触发懒启动。"""
    return {"managed": True, "healthy": healthy(),
            "exe_found": os.path.exists(BRIDGE_EXE),
            "pid": _proc.pid if _proc is not None else None}


if __name__ == "__main__":
    print("healthy:", healthy())
    print("ensure:", ensure(print))
    print("ready:", ready())
