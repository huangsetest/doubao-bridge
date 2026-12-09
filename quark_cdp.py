"""Minimal CDP client for Quark (Chromium 144) — 自动发现可用的调试端口。

夸克的调试端口来自启动参数 `--remote-debugging-port=<n>`（见 启动夸克-调试模式.cmd），
默认试 9336，其次 9335/9334/9333，也可用环境变量 CDP_PORT 指定（支持逗号分隔多个）。

特点：
- 断线/超时自动重连重试一次（渲染进程偶尔会短暂卡住）
- 不发送 Origin 头（Chrome 144 默认拒绝带 Origin 的 WS）
"""
import json
import os
import time
import urllib.parse
import urllib.request

import websocket

_DEFAULT_PORTS = (9336, 9335, 9334, 9333)
_env = os.environ.get("CDP_PORT", "").strip()
PORTS = tuple(int(x) for x in _env.replace(" ", "").split(",") if x) or _DEFAULT_PORTS

_resolved = None


_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _http(port, path, timeout=12):
    # 必须绕开系统代理：本机开了 15722/10808，直连 127.0.0.1 会被转到代理上而失败
    with _OPENER.open(f"http://127.0.0.1:{port}{path}", timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def port():
    """返回当前可用端口；全部不可用则抛错（附排查提示）。"""
    global _resolved
    if _resolved:
        try:
            _http(_resolved, "/json/version", timeout=3)
            return _resolved
        except Exception:  # noqa: BLE001
            _resolved = None
    for p in PORTS:
        try:
            _http(p, "/json/version", timeout=2)
            _resolved = p
            return p
        except Exception:  # noqa: BLE001
            continue
    raise RuntimeError(
        "夸克调试端口未开（试过 %s）。先用「启动夸克-调试模式.cmd」启动夸克。"
        % ",".join(str(p) for p in PORTS))


# 兼容旧代码里 `cdp.PORT` 的写法
def __getattr__(name):
    if name == "PORT":
        return port()
    raise AttributeError(name)


def version():
    return _http(port(), "/json/version")


def targets():
    return _http(port(), "/json/list")


def find(pred):
    for t in targets():
        if pred(t):
            return t
    return None


def ws_base():
    return "ws://127.0.0.1:%d/devtools/page/" % port()


class Tab:
    def __init__(self, ws_url, timeout=30):
        self.ws_url = ws_url
        self.timeout = timeout
        self._id = 0
        self.ws = None
        self.events = []          # 非应答类 CDP 事件（如 Page.fileChooserOpened）
        self._connect()

    # ---------------------------------------------------------------- 连接

    def _connect(self):
        if self.ws is not None:
            try:
                self.ws.close()
            except Exception:
                pass
        self.ws = websocket.create_connection(
            self.ws_url, timeout=self.timeout, max_size=64 * 1024 * 1024,
            suppress_origin=True)

    # ---------------------------------------------------------------- 收发

    def send(self, method, _retry=True, **params):
        self._id += 1
        mid = self._id
        payload = json.dumps({"id": mid, "method": method, "params": params})
        try:
            self.ws.send(payload)
            deadline = time.time() + self.timeout
            while time.time() < deadline:
                msg = json.loads(self.ws.recv())
                if msg.get("id") == mid:
                    if "error" in msg:
                        raise RuntimeError(f"{method}: {msg['error']}")
                    return msg.get("result", {})
                if msg.get("method"):
                    self.events.append(msg)
            raise TimeoutError(f"{method} recv timeout")
        except (websocket.WebSocketTimeoutException, TimeoutError, OSError,
                websocket.WebSocketConnectionClosedException):
            if not _retry:
                raise
            self._connect()
            return self.send(method, _retry=False, **params)

    def wait_event(self, method, timeout=6.0):
        """等某个 CDP 事件（借一次无害请求把服务端积压的消息读出来）。"""
        t0 = time.time()
        while time.time() - t0 < timeout:
            for i, ev in enumerate(self.events):
                if ev.get("method") == method:
                    return self.events.pop(i).get("params") or {}
            try:
                self.send("Runtime.evaluate", expression="1", returnByValue=True)
            except Exception:  # noqa: BLE001
                break
            time.sleep(0.12)
        return None

    def eval(self, expr, await_promise=False, _retry=True):
        try:
            return self._eval_once(expr, await_promise)
        except (RuntimeError, websocket.WebSocketTimeoutException, TimeoutError,
                OSError, websocket.WebSocketConnectionClosedException):
            if not _retry:
                raise
            self._connect()
            return self.eval(expr, await_promise, _retry=False)

    def _eval_once(self, expr, await_promise=False):
        r = self.send("Runtime.evaluate", expression=expr, returnByValue=True,
                      awaitPromise=await_promise, userGesture=True)
        if r.get("exceptionDetails"):
            det = r["exceptionDetails"] or {}
            exc = det.get("exception") or {}
            # 页面里抛的异常，真正有用的是 exception.description
            # （"TypeError: Cannot read properties of null" 这种），
            # 以前整段 str(details)[:300] 只截到 stackTrace，看不到错误本身。
            desc = (exc.get("description") or exc.get("value")
                    or det.get("text") or "未知错误")
            raise RuntimeError("JS 异常 %s（第 %s 行第 %s 列）"
                               % (str(desc).splitlines()[0][:300],
                                  det.get("lineNumber"), det.get("columnNumber")))
        return r.get("result", {}).get("value")

    # ---------------------------------------------------------------- 便捷

    def goto(self, url):
        self.send("Page.navigate", url=url)
        return self

    def close(self):
        try:
            self.ws.close()
        except Exception:
            pass


def attach(target):
    return Tab(target["webSocketDebuggerUrl"])


def new_tab(url="about:blank"):
    req = urllib.request.Request(
        f"http://127.0.0.1:{port()}/json/new?" + urllib.parse.quote(url, safe=""),
        method="PUT")
    with urllib.request.urlopen(req, timeout=25) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def close_tab(target_id):
    """真关掉标签页（Tab.close() 只关 websocket，页面还留着）。

    复用别人的标签页会把页面状态越攒越脏（历史结果、输入框残留、滚动位置），
    所以驱动改成「每次新开 + 用完真关」。

    ⚠️ 两个坑（2026-12-09 实测 Chrome 144）：
    1. 必须用绕代理的 _OPENER。裸 urllib 会走系统代理 15722，`/json/close/` 直接 404，
       于是标签页从来没被关掉，越堆越多。
    2. 万一 HTTP 端点还是不通，用浏览器级 CDP `Target.closeTarget` 兜底。
    """
    tid = (target_id or "").strip()
    if not tid:
        return "EMPTY"
    try:
        with _OPENER.open("http://127.0.0.1:%d/json/close/%s" % (port(), tid), timeout=10) as r:
            return r.read().decode("utf-8", "replace").strip()
    except Exception as e:  # noqa: BLE001
        err = e
    try:
        v = _http(port(), "/json/version", timeout=5)
        ws = websocket.create_connection(
            v["webSocketDebuggerUrl"], timeout=10, suppress_origin=True)
        try:
            ws.send(json.dumps({"id": 1, "method": "Target.closeTarget",
                                "params": {"targetId": tid}}))
            for _ in range(20):
                msg = json.loads(ws.recv())
                if msg.get("id") == 1:
                    return "CDP_OK"
        finally:
            try:
                ws.close()
            except Exception:  # noqa: BLE001
                pass
        return "CDP_NO_ACK"
    except Exception as e:  # noqa: BLE001
        return "ERR:%s / CDP:%s" % (err, e)
