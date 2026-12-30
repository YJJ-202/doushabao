#!/usr/bin/env python3
"""Agent Bridge — 本地 HTTP 桥（127.0.0.1:8765）。

Chrome 扩展（Agent Bridge）会主动长轮询 /poll 取命令，执行后 POST /result 回来。

用法：
  python bridge.py                              # 启动桥服务（保持窗口开着）
  python bridge.py call <cmd> ['<json-args>']   # 向已跑的桥发一条命令并打印结果
  python bridge.py health                       # 看扩展是否在线
  python bridge.py help                         # 列出全部命令

常用命令：
  health                     桥与扩展状态
  list_tabs                  列出标签页
  open {"url":"..."}         新开标签页（wait=true 等加载完）
  navigate {"url":"..."}     当前/指定标签页跳转
  snapshot                   页面快照（可交互元素 + 文本）
  click {"index":3}          点 snapshot 里的第 3 个元素（也可 selector/text）
  type {"index":1,"text":"hi","submit":true}
  scroll {"dy":800}
  text                       页面正文
  eval {"code":"document.title"}
  wait {"text":"验证码","timeout":15000}
  screenshot                 当前可见页截图，保存到 screenshots/ 并返回路径
"""

import json
import os
import queue
import sys
import threading
import time
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import agent

HOST, PORT = "127.0.0.1", 8765
ROOT = os.path.dirname(os.path.abspath(__file__))
SHOT_DIR = os.path.join(ROOT, "screenshots")

_pending: "queue.Queue[dict]" = queue.Queue()
_lock = threading.Lock()
_waiters: dict = {}   # id -> threading.Event
_results: dict = {}   # id -> dict
_last_seen = 0.0
_connected = False


def _now():
    return time.time()


def _finalize(cmd_name, result):
    """Bridge-side post-processing: screenshot dataURL -> save file."""
    if not isinstance(result, dict):
        return result
    if result.get("ok") and cmd_name == "screenshot":
        data = result.get("data") or {}
        data_url = data.pop("dataUrl", None)
        if data_url and data_url.startswith("data:image/png;base64,"):
            import base64
            raw = base64.b64decode(data_url.split(",", 1)[1])
            os.makedirs(SHOT_DIR, exist_ok=True)
            name = "shot-%s.png" % time.strftime("%Y%m%d-%H%M%S")
            path = os.path.join(SHOT_DIR, name)
            with open(path, "wb") as f:
                f.write(raw)
            data["path"] = path
            data["bytes"] = len(raw)
    return result


def dispatch_command(cmd_name, args, timeout=90.0):
    """Queue a command for the extension and wait for its result."""
    if not _connected or (_now() - _last_seen) > 15:
        return {"ok": False, "error": "扩展不在线：确认 Chrome 已打开、Agent Bridge 扩展已启用、bridge.py 在跑。"}
    cid = uuid.uuid4().hex[:12]
    ev = threading.Event()
    with _lock:
        _waiters[cid] = ev
    _pending.put({"id": cid, "cmd": cmd_name, "args": args or {}})
    got = ev.wait(timeout)
    with _lock:
        _waiters.pop(cid, None)
        result = _results.pop(cid, None)
    if not got or result is None:
        return {"ok": False, "error": "等待扩展结果超时（%ss）：%s" % (timeout, cmd_name)}
    return _finalize(cmd_name, result)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *a):
        pass

    # ---- 来源校验：防止用户浏览器里打开的任意网页调用本地桥操控浏览器 ----
    # 规则：
    #   1) Host 必须是 127.0.0.1:8765 / localhost:8765（防 DNS rebinding）
    #   2) 带 Origin 的浏览器请求必须是 chrome-extension:// 来源，且带 X-Bridge-Client: doushabao
    #      （普通网页发不出这个自定义头；预检 OPTIONS 也会被拒）
    #   3) 不带 Origin 的本地请求（bridge.py 命令行、curl 等）直接放行
    def _origin(self):
        origin = (self.headers.get("Origin") or "").strip()
        return origin

    def _client_ok(self):
        host = (self.headers.get("Host") or "").strip().lower()
        if host not in ("127.0.0.1:8765", "localhost:8765"):
            return False
        origin = self._origin()
        if not origin:
            return True
        if not origin.startswith("chrome-extension://"):
            return False
        return (self.headers.get("X-Bridge-Client") or "").strip() == "doushabao"

    def _json(self, code, obj, allow_origin=None):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        origin = self._origin()
        if origin.startswith("chrome-extension://"):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Headers", "content-type, x-bridge-client")
            self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
        self.end_headers()
        self.wfile.write(body)

    def _deny(self):
        self._json(403, {"ok": False, "error": "forbidden: 仅允许扩展（chrome-extension://）或本机命令行访问本地桥"})

    def do_OPTIONS(self):
        origin = self._origin()
        if not origin.startswith("chrome-extension://"):
            self._json(403, {"ok": False, "error": "forbidden origin"})
            return
        self._json(204, {})

    def do_GET(self):
        global _last_seen, _connected
        if not self._client_ok():
            self._deny()
            return
        url = urlparse(self.path)
        path = url.path
        if path == "/health":
            online = (_now() - _last_seen) < 15
            self._json(200, {
                "ok": True, "bridge": True, "extensionOnline": online,
                "lastSeen": _last_seen, "pending": _pending.qsize(),
            })
            return
        if path == "/poll":
            q = parse_qs(url.query)
            try:
                timeout = float(q.get("timeout", ["15"])[0])
            except ValueError:
                timeout = 15.0
            item = None
            try:
                item = _pending.get(timeout=min(timeout, 25.0))
            except queue.Empty:
                item = None
            _last_seen = _now()
            _connected = True
            if item is None:
                self.send_response(204)
                self.send_header("Content-Length", "0")
                origin = self._origin()
                if origin.startswith("chrome-extension://"):
                    self.send_header("Access-Control-Allow-Origin", origin)
                    self.send_header("Vary", "Origin")
                self.end_headers()
                return
            self._json(200, item)
            return
        if path == "/agent/events":
            q = parse_qs(url.query)
            try:
                after = int(q.get("after", ["0"])[0] or 0)
            except ValueError:
                after = 0
            try:
                wait = float(q.get("wait", ["20"])[0] or 0)
            except ValueError:
                wait = 20.0
            res = agent.get_events(q.get("task", [""])[0], after, wait)
            self._json(200 if res.get("ok") else 404, res)
            return
        if path == "/agent/history":
            q = parse_qs(url.query)
            self._json(200, agent.history(q.get("session", ["default"])[0]))
            return
        if path == "/agent/thread":
            q = parse_qs(url.query)
            self._json(200, agent.thread(q.get("session", ["default"])[0]))
            return
        if path == "/agent/config":
            res = agent.get_config()
            res["ok"] = True
            self._json(200, res)
            return
        if path == "/agent/watch":
            self._json(200, dict({"ok": True}, **agent._watch))
            return
        self._json(404, {"ok": False, "error": "not found"})

    def do_POST(self):
        global _last_seen, _connected
        if not self._client_ok():
            self._deny()
            return
        url = urlparse(self.path)
        path = url.path
        try:
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length) if length else b""
            payload = json.loads(body.decode("utf-8")) if body else {}
        except Exception as e:
            self._json(400, {"ok": False, "error": "bad json: %s" % e})
            return

        if path == "/result":
            _last_seen = _now()
            _connected = True
            cid = payload.get("id")
            with _lock:
                ev = _waiters.get(cid)
                _results[cid] = {
                    "ok": bool(payload.get("ok")),
                    "data": payload.get("data"),
                    "error": payload.get("error"),
                }
            if ev:
                ev.set()
            self._json(200, {"ok": True})
            return

        if path == "/command":
            cmd_name = payload.get("cmd")
            if not cmd_name:
                self._json(400, {"ok": False, "error": "missing cmd"})
                return
            args = payload.get("args") or {}
            timeout = float(payload.get("timeout") or 90.0)
            res = dispatch_command(cmd_name, args, timeout=timeout)
            self._json(200, res)
            return

        if path == "/agent/chat":
            message = (payload.get("message") or "").strip()
            if not message:
                self._json(400, {"ok": False, "error": "message 不能为空"})
                return
            res = agent.chat(payload.get("session") or "default", message)
            self._json(200, res)
            return

        if path == "/agent/stop":
            self._json(200, agent.stop(payload.get("task") or ""))
            return

        if path == "/agent/reset":
            self._json(200, agent.reset(payload.get("session") or "default"))
            return

        if path == "/agent/config":
            self._json(200, agent.set_config(payload))
            return

        self._json(404, {"ok": False, "error": "not found"})


# ---------------- CLI ----------------

def _post_json(path, obj, timeout):
    req = urllib.request.Request(
        "http://%s:%d%s" % (HOST, PORT, path),
        data=json.dumps(obj).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def cli_health():
    try:
        with urllib.request.urlopen("http://%s:%d/health" % (HOST, PORT), timeout=5) as r:
            data = json.loads(r.read().decode("utf-8"))
            print(json.dumps(data, ensure_ascii=False, indent=2))
    except Exception as e:
        print(json.dumps({"ok": False, "error": "桥没在跑: %s" % e}, ensure_ascii=False))
        sys.exit(1)


def cli_call(argv):
    if not argv:
        print("用法: python bridge.py call <cmd> ['<json-args>'] [--timeout N]")
        sys.exit(1)
    cmd = argv[0]
    args = {}
    timeout = 90.0
    i = 1
    while i < len(argv):
        a = argv[i]
        if a == "--timeout" and i + 1 < len(argv):
            timeout = float(argv[i + 1]); i += 2; continue
        if a.startswith("--timeout="):
            timeout = float(a.split("=", 1)[1]); i += 1; continue
        try:
            parsed = json.loads(a)
            if isinstance(parsed, dict):
                args = parsed
        except Exception:
            print("参数不是合法 JSON 对象: %s" % a); sys.exit(2)
        i += 1
    try:
        res = _post_json("/command", {"cmd": cmd, "args": args, "timeout": timeout}, timeout + 15)
    except Exception as e:
        print(json.dumps({"ok": False, "error": "桥没在跑或连接失败: %s" % e}, ensure_ascii=False))
        sys.exit(1)
    print(json.dumps(res, ensure_ascii=False, indent=2))


def main():
    if len(sys.argv) > 1:
        sub = sys.argv[1]
        if sub == "call":
            return cli_call(sys.argv[2:])
        if sub == "health":
            return cli_health()
        if sub == "help":
            print(__doc__)
            return
        print("未知子命令: %s（用 help 看用法）" % sub)
        sys.exit(2)

    agent.set_dispatcher(dispatch_command)
    agent.start_panel_watcher()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    server.daemon_threads = True
    print("Agent Bridge 桥已启动: http://%s:%d" % (HOST, PORT))
    print("请在 Chrome 里启用 Agent Bridge 扩展（chrome://extensions → 加载已解压的扩展程序 → 选 extension 文件夹）")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("bye")


if __name__ == "__main__":
    main()