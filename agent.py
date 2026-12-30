#!/usr/bin/env python3
"""Agent Bridge — 浏览器 AI 助手（像 Muse 一样在扩展侧边栏里对话，由它帮你操作网页）。

工作方式：
  扩展侧边栏（sidepanel）→ POST /agent/chat → 本模块启动一个任务线程：
    1. 把用户消息 + 历史发给 LLM（OpenAI 兼容接口：Agnes / DeepSeek / 任意兼容网关）
    2. LLM 返回 tool_calls → 本模块通过 bridge.dispatch_command 让扩展执行（open/snapshot/click/type...）
    3. 把工具结果回传给 LLM，循环直到它给出最终回答
  期间所有事件（delta 文本、tool_call、tool_result、done）写进任务事件队列，
  侧边栏用 GET /agent/events?task=..&after=n 轮询读取，实时渲染。

配置保存在同目录 agent_config.json：{"base_url", "api_key", "model", "max_steps"}。
"""

import hashlib
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
import uuid

ROOT = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(ROOT, "agent_config.json")

DEFAULT_CONFIG = {
    "provider": "api",               # api = OpenAI 兼容接口；doubao_web = 驱动已登录的豆包网页版
    "base_url": "https://api.agnes-ai.cn/v1",
    "api_key": "",
    "model": "agnes-3.0-flash",
    "max_steps": 16,
    # 豆包网页版：固定复用一个“首条消息就是规则”的对话线程，之后不再每次发开头规则
    "web_thread_url": "",
    "web_thread_max_turns": 25,
}

_dispatch = None          # bridge.dispatch_command
_cfg_lock = threading.Lock()
_config = None
_sessions = {}            # session_id -> {"messages": [{role, content}], "lock": Lock}
_tasks = {}               # task_id -> Task
_tasks_order = []
_ctx = {"doubao_tab": None, "work_tab": None, "recover_url": None}   # doubao_web 模式：豆包页 tab / 当前工作网页 tab / 固定线程地址

SYSTEM_PROMPT = """你是 Agent Bridge，一个运行在用户自己 Chrome 浏览器里的网页操作助手（通过扩展 + 本机桥控制浏览器）。
你能通过工具：列出标签页、打开/跳转/后退/刷新/切换/关闭标签页、读取当前页面快照（可交互元素列表 + 正文）、点击元素、在输入框打字（可回车提交）、滚动、抓取整页正文、查找文字、等待、截图。

工作规则：
1. 操作页面时先 snapshot 拿到元素 index，再用 index 去 click / type。页面跳转或发生点击后 index 会失效，要重新 snapshot。
2. 不要在没看页面的情况下编造页面内容；所有页面事实都来自工具返回。
3. 遇到登录、验证码、付费、需要用户本人确认的操作时停下来，说明卡在哪一步，请用户手动处理后再说继续。
4. 回答使用用户的语言（默认中文），直接给结果，必要时用简短列表说明你做了什么。
5. 尽量用最少的步骤完成任务；不要把整页正文原样贴给用户，除非用户要求全文。
"""


# ------------------------------------------------------------------ config

def _load_config():
    global _config
    cfg = dict(DEFAULT_CONFIG)
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                saved = json.load(f)
            if isinstance(saved, dict):
                for k in ("provider", "base_url", "api_key", "model", "max_steps", "web_thread_url", "web_thread_max_turns"):
                    if saved.get(k) not in (None, ""):
                        cfg[k] = saved[k]
        except Exception:
            pass
    if not cfg.get("api_key"):
        # 首次使用：尝试复用本机 Agnes 桌面端已有的 key
        try:
            appdata = os.environ.get("APPDATA") or os.path.expanduser("~\\AppData\\Roaming")
            p = os.path.join(appdata, "AgnesCreator", "config.json")
            if os.path.exists(p):
                with open(p, "r", encoding="utf-8") as f:
                    ag = json.load(f)
                if ag.get("api_key"):
                    cfg["api_key"] = ag["api_key"]
                    cfg["base_url"] = ag.get("base_url") or cfg["base_url"]
        except Exception:
            pass
    _config = cfg
    return cfg


def get_config():
    with _cfg_lock:
        cfg = dict(_config) if _config else _load_config()
        return {"provider": cfg.get("provider") or "api", "base_url": cfg["base_url"], "model": cfg["model"], "has_key": bool(cfg.get("api_key")), "max_steps": cfg.get("max_steps", 16), "web_thread_url": cfg.get("web_thread_url") or "", "web_thread_max_turns": cfg.get("web_thread_max_turns", 25)}


def set_config(patch):
    global _config
    with _cfg_lock:
        cfg = dict(_config) if _config else _load_config()
        for k in ("base_url", "model", "api_key"):
            if isinstance(patch.get(k), str) and patch[k].strip():
                cfg[k] = patch[k].strip()
        if patch.get("provider") in ("api", "doubao_web"):
            cfg["provider"] = patch["provider"]
        if patch.get("max_steps"):
            try:
                cfg["max_steps"] = max(1, min(40, int(patch["max_steps"])))
            except Exception:
                pass
        if isinstance(patch.get("web_thread_url"), str):
            cfg["web_thread_url"] = patch["web_thread_url"].strip()
        if patch.get("web_thread_max_turns"):
            try:
                cfg["web_thread_max_turns"] = max(3, min(200, int(patch["web_thread_max_turns"])))
            except Exception:
                pass
        _config = cfg
        try:
            with open(CONFIG_PATH, "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=2)
        except Exception as e:
            return {"ok": False, "error": "保存失败: %s" % e}
        return {"ok": True, "provider": cfg.get("provider") or "api", "base_url": cfg["base_url"], "model": cfg["model"], "has_key": bool(cfg.get("api_key")), "max_steps": cfg.get("max_steps", 16), "web_thread_url": cfg.get("web_thread_url") or "", "web_thread_max_turns": cfg.get("web_thread_max_turns", 25)}


# ------------------------------------------------------------------ tools

def _schema(props=None, required=None):
    return {"type": "object", "properties": props or {}, "required": required or []}


S = {"type": "string"}
I = {"type": "integer"}

TOOLS = [
    {"type": "function", "function": {"name": "list_tabs", "description": "列出当前 Chrome 所有打开的标签页（id、标题、url、是否激活）。", "parameters": _schema()}},
    {"type": "function", "function": {"name": "open", "description": "新开一个标签页并加载 url，等页面加载完。", "parameters": _schema({"url": dict(S, description="完整网址，如 https://example.com")}, ["url"])}},
    {"type": "function", "function": {"name": "navigate", "description": "让当前标签页跳转到 url（也可指定 tabId）。", "parameters": _schema({"url": dict(S, description="完整网址"), "tabId": dict(I, description="可选，标签页 id")}, ["url"])}},
    {"type": "function", "function": {"name": "back", "description": "当前标签页后退。", "parameters": _schema({"tabId": I})}},
    {"type": "function", "function": {"name": "forward", "description": "当前标签页前进。", "parameters": _schema({"tabId": I})}},
    {"type": "function", "function": {"name": "reload", "description": "刷新当前标签页。", "parameters": _schema({"tabId": I})}},
    {"type": "function", "function": {"name": "switch_tab", "description": "切换到指定 id 的标签页并激活窗口。", "parameters": _schema({"tabId": I}, ["tabId"])}},
    {"type": "function", "function": {"name": "close_tab", "description": "关闭指定标签页（不传 tabId 则关当前标签页）。小心别关错。", "parameters": _schema({"tabId": I})}},
    {"type": "function", "function": {"name": "snapshot", "description": "读取当前标签页快照：标题、url、正文摘要、可交互元素列表（index/tag/text/href/placeholder）。点击或输入前必须先调用它拿 index。", "parameters": _schema({"maxElements": dict(I, description="最多返回多少个可交互元素，默认 60，最大 120"), "maxText": dict(I, description="正文最多字符数，默认 2500")})}},
    {"type": "function", "function": {"name": "click", "description": "点击元素。优先用 snapshot 返回的 index；也可用 selector（CSS）或 text（按可见文字包含匹配）。", "parameters": _schema({"index": dict(I, description="snapshot 返回的元素 index"), "selector": dict(S, description="CSS 选择器"), "text": dict(S, description="元素文字片段")})}},
    {"type": "function", "function": {"name": "type", "description": "向输入框/文本域录入文字（默认先清空）。submit=true 时随后按回车提交。", "parameters": _schema({"index": I, "selector": S, "text": dict(S, description="要输入的文字"), "submit": {"type": "boolean", "description": "输入后是否回车提交"}}, ["text"])}},
    {"type": "function", "function": {"name": "scroll", "description": "页面滚动：dy 为竖直滚动像素（正数向下，负数向上）；toY 直接滚到指定位置。", "parameters": _schema({"dy": I, "toY": I})}},
    {"type": "function", "function": {"name": "get_text", "description": "抓取当前页面正文（优先 main/article），最多 max 字符。", "parameters": _schema({"max": dict(I, description="最多字符数，默认 8000")})}},
    {"type": "function", "function": {"name": "find", "description": "在当前页面正文中查找一段文字是否存在，返回是否找到及上下文片段。", "parameters": _schema({"text": S}, ["text"])}},
    {"type": "function", "function": {"name": "wait", "description": "等待页面上出现某段文字（text）或某个元素（selector），最多 timeout 毫秒。", "parameters": _schema({"text": S, "selector": S, "timeout": I})}},
    {"type": "function", "function": {"name": "screenshot", "description": "给当前可见页面截图（保存到本机 screenshots 目录）。只用于留档，不能把图片内容给你看。", "parameters": _schema()}},
]


def _norm_url(u):
    u = (u or "").strip()
    if not u:
        return u
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.\-]*:", u):
        u = "https://" + u
    return u


def _compact_snapshot(data):
    els = []
    for e in (data.get("elements") or [])[:80]:
        item = {"i": e.get("i"), "tag": e.get("tag"), "text": e.get("text")}
        if e.get("href"):
            item["href"] = e["href"][:160]
        if e.get("placeholder"):
            item["placeholder"] = e["placeholder"][:60]
        if e.get("value"):
            item["value"] = e["value"][:80]
        if e.get("type"):
            item["type"] = e["type"]
        els.append(item)
    return {"tabId": data.get("tabId"), "url": data.get("url"), "title": data.get("title"), "text": (data.get("text") or "")[:3000], "elements": els, "elementCount": data.get("elementCount")}


def _pick_work_tab():
    """当前“工作网页”的 tabId：优先上次 open/navigate 打开的那个；绝不返回豆包网页版所在的标签页。"""
    dou = _ctx.get("doubao_tab")
    wt = _ctx.get("work_tab")
    if wt and wt != dou:
        return wt
    r = _dispatch("list_tabs", {}, timeout=30)
    tabs = (r.get("data") or []) if r.get("ok") else []
    for t in tabs:
        if t.get("id") != dou and t.get("active") and str(t.get("url") or "").startswith("http"):
            _ctx["work_tab"] = t.get("id")
            return t.get("id")
    return None


def _need_work_tab(a):
    """给页面类工具补上 tabId：不传就默认操作“当前工作网页”，而不是激活中的豆包页。"""
    tid = a.get("tabId") or _pick_work_tab()
    if tid and _ctx.get("doubao_tab") and tid == _ctx.get("doubao_tab"):
        return None
    return tid


def run_tool(name, args):
    """Execute one model tool call through the bridge; returns (result_dict, summary_str)."""
    if _dispatch is None:
        return {"ok": False, "error": "内部分发器未初始化"}, "内部错误"
    a = args if isinstance(args, dict) else {}
    try:
        if name == "list_tabs":
            r = _dispatch("list_tabs", {})
            if r.get("ok"):
                r = {"ok": True, "data": [{"id": t.get("id"), "title": t.get("title"), "url": t.get("url"), "active": t.get("active")} for t in (r.get("data") or [])]}
        elif name == "open":
            url = _norm_url(a.get("url"))
            r = _dispatch("open", {"url": url, "wait": True}, timeout=45)
            if r.get("ok") and isinstance(r.get("data"), dict) and r["data"].get("tabId"):
                _ctx["work_tab"] = r["data"]["tabId"]
        elif name == "navigate":
            url = _norm_url(a.get("url"))
            tid = _need_work_tab(a)
            if tid:
                r = _dispatch("navigate", {"url": url, "tabId": tid, "wait": True}, timeout=45)
                if r.get("ok"):
                    _ctx["work_tab"] = tid
            else:
                # 没有工作网页（或模型指到了豆包页）→ 新开标签页，绝不把豆包网页版跳走
                r = _dispatch("open", {"url": url, "wait": True}, timeout=45)
                if r.get("ok") and isinstance(r.get("data"), dict) and r["data"].get("tabId"):
                    _ctx["work_tab"] = r["data"]["tabId"]
        elif name in ("back", "forward", "reload"):
            tid = _need_work_tab(a)
            if not tid:
                r = {"ok": False, "error": "没有可操作的工作网页：先用 open 打开网址"}
            else:
                r = _dispatch(name, {"tabId": tid}, timeout=45)
        elif name == "switch_tab":
            r = _dispatch("activate", {"tabId": a.get("tabId")})
            if r.get("ok") and a.get("tabId") and a.get("tabId") != _ctx.get("doubao_tab"):
                _ctx["work_tab"] = a.get("tabId")
        elif name == "close_tab":
            tid = _need_work_tab(a)
            if not tid:
                r = {"ok": False, "error": "不能关闭豆包网页版标签页；也没指定要关闭的工作网页"}
            else:
                r = _dispatch("close", {"tabId": tid})
                if r.get("ok") and _ctx.get("work_tab") == tid:
                    _ctx["work_tab"] = None
        elif name == "snapshot":
            tid = _need_work_tab(a)
            if not tid:
                r = {"ok": False, "error": "还没有工作网页：先用 open 打开一个网址"}
            else:
                args2 = {"tabId": tid, "maxElements": min(int(a.get("maxElements") or 60), 120), "maxText": min(int(a.get("maxText") or 2500), 6000)}
                r = _dispatch("snapshot", args2, timeout=45)
                if r.get("ok") and isinstance(r.get("data"), dict):
                    r = {"ok": True, "data": _compact_snapshot(r["data"])}
        elif name == "click":
            tid = _need_work_tab(a)
            args2 = {k: a[k] for k in ("index", "selector", "text") if a.get(k) not in (None, "")}
            if not tid:
                r = {"ok": False, "error": "还没有工作网页：先用 open 打开一个网址"}
            else:
                args2["tabId"] = tid
                r = _dispatch("click", args2)
                if r.get("ok") and isinstance(r.get("data"), dict) and r["data"].get("ok") is False:
                    r = {"ok": False, "error": r["data"].get("error") or "点击失败"}
        elif name == "type":
            tid = _need_work_tab(a)
            args2 = {k: a[k] for k in ("index", "selector", "text", "submit") if a.get(k) not in (None, "")}
            if not tid:
                r = {"ok": False, "error": "还没有工作网页：先用 open 打开一个网址"}
            else:
                args2["tabId"] = tid
                r = _dispatch("type", args2)
                if r.get("ok") and isinstance(r.get("data"), dict) and r["data"].get("ok") is False:
                    r = {"ok": False, "error": r["data"].get("error") or "输入失败"}
        elif name == "scroll":
            tid = _need_work_tab(a)
            args2 = {k: a[k] for k in ("dy", "toY") if isinstance(a.get(k), (int, float))}
            if not args2:
                args2 = {"dy": 600}
            if not tid:
                r = {"ok": False, "error": "还没有工作网页：先用 open 打开一个网址"}
            else:
                args2["tabId"] = tid
                r = _dispatch("scroll", args2)
        elif name == "get_text":
            tid = _need_work_tab(a)
            if not tid:
                r = {"ok": False, "error": "还没有工作网页：先用 open 打开一个网址"}
            else:
                r = _dispatch("text", {"tabId": tid, "max": min(int(a.get("max") or 8000), 15000)})
        elif name == "find":
            tid = _need_work_tab(a)
            if not tid:
                r = {"ok": False, "error": "还没有工作网页：先用 open 打开一个网址"}
            else:
                r = _dispatch("find", {"tabId": tid, "text": a.get("text", "")})
        elif name == "wait":
            tid = _need_work_tab(a)
            args2 = {"timeout": int(a.get("timeout") or 15000)}
            if a.get("text"):
                args2["text"] = a["text"]
            if a.get("selector"):
                args2["selector"] = a["selector"]
            if not tid:
                r = {"ok": False, "error": "还没有工作网页：先用 open 打开一个网址"}
            else:
                args2["tabId"] = tid
                r = _dispatch("wait", args2, timeout=float(args2["timeout"]) / 1000 + 20)
        elif name == "screenshot":
            tid = _need_work_tab(a)
            if not tid:
                r = {"ok": False, "error": "还没有工作网页：先用 open 打开一个网址"}
            else:
                r = _dispatch("screenshot", {"tabId": tid})
            if r.get("ok") and isinstance(r.get("data"), dict):
                r = {"ok": True, "data": {"path": r["data"].get("path"), "title": r["data"].get("title"), "url": r["data"].get("url")}}
        else:
            r = {"ok": False, "error": "未知工具: %s" % name}
    except Exception as e:  # noqa
        r = {"ok": False, "error": "工具执行异常: %s" % e}
    return r, _summarize(name, a, r)


def _summarize(name, a, r):
    if not r.get("ok"):
        return "✗ %s：%s" % (name, str(r.get("error") or "失败")[:160])
    d = r.get("data")
    if isinstance(d, dict):
        if name == "snapshot":
            return "读取页面《%s》(%d 个可交互元素)" % ((d.get("title") or "")[:40], len(d.get("elements") or []))
        if name == "list_tabs":
            return "列出 %d 个标签页" % (len(d) if isinstance(d, list) else 0)
        if name == "open":
            return "打开 %s" % (d.get("url") or a.get("url") or "")[:80]
        if name == "navigate":
            return "跳转到 %s" % (d.get("url") or a.get("url") or "")[:80]
        if name == "get_text":
            return "抓取正文 %s（%d 字）" % (str(d.get("title") or "")[:30], len(d.get("text") or ""))
        if name == "find":
            return "查找「%s」：%s" % (str(a.get("text") or "")[:20], "找到" if d.get("found") else "没找到")
        if name == "click":
            c = d.get("clicked") or {}
            return "点击 <%s> %s" % (c.get("tag", "?"), str(c.get("text") or "")[:40])
    if name == "list_tabs" and isinstance(d, list):
        return "列出 %d 个标签页" % len(d)
    return "✓ %s" % name


# ------------------------------------------------------------------ LLM call

def _chat_completion(cfg, messages, on_delta=None):
    """One streaming chat/completions call. Returns (content, tool_calls, finish_reason)."""
    url = cfg["base_url"].rstrip("/") + "/chat/completions"
    body = {"model": cfg["model"], "messages": messages, "tools": TOOLS, "tool_choice": "auto", "stream": True, "temperature": 0.3}
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers={"Content-Type": "application/json", "Authorization": "Bearer " + cfg["api_key"]}, method="POST")
    content = ""
    tool_calls = {}
    finish = None
    try:
        with urllib.request.urlopen(req, timeout=180) as resp:
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if "text/event-stream" not in ctype:
                raw = resp.read().decode("utf-8", "replace")
                data = json.loads(raw)
                msg = ((data.get("choices") or [{}])[0].get("message") or {})
                content = msg.get("content") or ""
                if content and on_delta:
                    on_delta(content)
                for i, tc in enumerate(msg.get("tool_calls") or []):
                    fn = tc.get("function") or {}
                    tool_calls[i] = {"id": tc.get("id") or "call_%d" % i, "name": fn.get("name"), "arguments": fn.get("arguments") or "{}"}
                return content, [tool_calls[k] for k in sorted(tool_calls)], "stop"
            for raw in resp:
                line = raw.decode("utf-8", "replace").strip()
                if not line or not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if payload == "[DONE]":
                    break
                try:
                    data = json.loads(payload)
                except Exception:
                    continue
                ch = (data.get("choices") or [None])[0]
                if not ch:
                    continue
                finish = ch.get("finish_reason") or finish
                delta = ch.get("delta") or {}
                if delta.get("content"):
                    content += delta["content"]
                    if on_delta:
                        on_delta(delta["content"])
                for tc in delta.get("tool_calls") or []:
                    idx = tc.get("index", 0)
                    slot = tool_calls.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                    if tc.get("id"):
                        slot["id"] = tc["id"]
                    fn = tc.get("function") or {}
                    if fn.get("name"):
                        slot["name"] += fn["name"]
                    if fn.get("arguments"):
                        slot["arguments"] += fn["arguments"]
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")[:400]
        except Exception:
            pass
        raise RuntimeError("模型接口返回 %s：%s" % (e.code, detail))
    except urllib.error.URLError as e:
        raise RuntimeError("连不上模型接口 %s：%s" % (url, e.reason))
    calls = [tool_calls[k] for k in sorted(tool_calls) if tool_calls[k].get("name")]
    for c in calls:
        c["id"] = c.get("id") or ("call_" + uuid.uuid4().hex[:8])
    return content, calls, finish


# ------------------------------------------------------------------ tasks & sessions

class Task:
    def __init__(self, session, message):
        self.id = uuid.uuid4().hex[:10]
        self.session = session
        self.message = message
        self.events = []
        self.done = False
        self.stopped = False
        self.cond = threading.Condition()
        self.created = time.time()

    def emit(self, ev):
        with self.cond:
            self.events.append(ev)
            self.cond.notify_all()

    def finish(self, ev=None):
        with self.cond:
            if ev:
                self.events.append(ev)
            self.done = True
            self.cond.notify_all()


_HISTORY_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "agent_history.json")


def _hist_load():
    try:
        with open(_HISTORY_PATH, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _hist_save(sid, messages):
    try:
        d = _hist_load()
        d[sid or "default"] = list(messages)[-40:]
        tmp = _HISTORY_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
        os.replace(tmp, _HISTORY_PATH)
    except Exception:
        pass


_THREAD_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "agent_thread.json")
_thread_lock = threading.Lock()


def _thread_load():
    try:
        with open(_THREAD_PATH, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _thread_save_all(d):
    try:
        tmp = _THREAD_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
        os.replace(tmp, _THREAD_PATH)
    except Exception:
        pass


def _thread_append(sid, role, text):
    """线程镜像：把真正写进豆包网页版线程的每条消息（用户请求 / 模型回复 / 工具结果）记下来，
    面板直接按这份镜像渲染，所以面板和豆包网页版看到的是同一条线程、同样的内容。"""
    sid = sid or "default"
    with _thread_lock:
        d = _thread_load()
        msgs = list(d.get(sid) or [])
        msgs.append({"role": role, "text": text if isinstance(text, str) else str(text)})
        d[sid] = msgs[-400:]
        _thread_save_all(d)


def _thread_clear(sid):
    sid = sid or "default"
    with _thread_lock:
        d = _thread_load()
        d[sid] = []
        _thread_save_all(d)


def thread(session):
    """线程镜像：面板用。镜像还没有时，先从豆包页面当前可见的线程消息（chat_read）播种一次。"""
    sid = session or "default"
    with _thread_lock:
        d = _thread_load()
        if sid in d:
            return {"ok": True, "messages": list(d.get(sid) or [])}
    msgs = []
    try:
        r = _dispatch("chat_read", {"tabId": PANEL_TARGET}, timeout=15) if _dispatch is not None else None
        if not (r and r.get("ok") and isinstance(r.get("data"), dict)):
            tab = _web_find_tab()
            if tab and _dispatch is not None:
                r = _dispatch("chat_read", {"tabId": tab}, timeout=15)
            else:
                r = None
        if r and r.get("ok") and isinstance(r.get("data"), dict):
            for m in (r["data"].get("messages") or []):
                if m.get("role") in ("user", "assistant") and m.get("text"):
                    msgs.append({"role": m["role"], "text": m["text"]})
    except Exception:
        msgs = []
    if msgs:
        with _thread_lock:
            d = _thread_load()
            if sid not in d:
                d[sid] = msgs[-400:]
                _thread_save_all(d)
    return {"ok": True, "messages": msgs}


def _get_session(sid):
    with _cfg_lock:
        s = _sessions.get(sid)
        if s is None:
            try:
                msgs = list(_hist_load().get(sid) or [])[-40:]
            except Exception:
                msgs = []
            s = {"messages": msgs, "lock": threading.Lock()}
            _sessions[sid] = s
        return s


def _run_task(task):
    sess = _get_session(task.session)
    try:
        with _cfg_lock:
            cfg = dict(_config) if _config else _load_config()
        if (cfg.get("provider") or "api") == "doubao_web":
            _run_task_web(task, sess, cfg)
            return
        if not cfg.get("api_key"):
            task.finish({"t": "error", "error": "还没有配置模型 API Key：点面板右上角 ⚙ 填写 Base URL / 模型 / API Key。"})
            return
        _run_task_api(task, sess, cfg)
    except Exception as e:  # noqa
        task.finish({"t": "error", "error": str(e)})


def _run_task_api(task, sess, cfg):
    try:
        with sess["lock"]:
            history = list(sess["messages"])[-16:]
        messages = [{"role": "system", "content": SYSTEM_PROMPT}] + history + [{"role": "user", "content": task.message}]
        final_text = ""
        last_content = ""
        max_steps = int(cfg.get("max_steps") or 16)
        for step in range(max_steps):
            if task.stopped:
                task.finish({"t": "done", "text": final_text or "（已停止）", "stopped": True})
                return
            content, calls, _finish = _chat_completion(cfg, messages, on_delta=lambda d: task.emit({"t": "delta", "text": d}))
            last_content = content or ""
            if not calls:
                final_text = content.strip()
                task.emit({"t": "done", "text": final_text})
                break
            assistant_msg = {"role": "assistant", "content": content or None, "tool_calls": [{"id": c["id"], "type": "function", "function": {"name": c["name"], "arguments": c["arguments"] or "{}"}} for c in calls]}
            messages.append(assistant_msg)
            for c in calls:
                if task.stopped:
                    task.finish({"t": "done", "text": final_text or "（已停止）", "stopped": True})
                    return
                try:
                    args = json.loads(c["arguments"] or "{}")
                    if not isinstance(args, dict):
                        args = {}
                except Exception:
                    args = {}
                task.emit({"t": "tool_call", "id": c["id"], "name": c["name"], "args": args})
                result, summary = run_tool(c["name"], args)
                task.emit({"t": "tool_result", "id": c["id"], "name": c["name"], "ok": bool(result.get("ok")), "summary": summary})
                messages.append({"role": "tool", "tool_call_id": c["id"], "content": json.dumps(result, ensure_ascii=False)[:8000]})
                # 给模型一小段喘息，避免连点过快
                time.sleep(0.15)
        else:
            final_text = last_content.strip()
            task.emit({"t": "done", "text": (final_text + "\n\n（已达到最大步骤数 %d，先停在这里；可以回复“继续”让我接着做。）" % max_steps).strip()})
        if final_text:
            with sess["lock"]:
                sess["messages"].append({"role": "user", "content": task.message})
                sess["messages"].append({"role": "assistant", "content": final_text})
                sess["messages"] = sess["messages"][-40:]
                _hist_save(task.session, sess["messages"])
        task.finish()
    except Exception as e:  # noqa
        task.finish({"t": "error", "error": str(e)})


# ------------------------------------------------------------------ doubao_web provider
# 把用户已登录的豆包网页版（www.doubao.com/chat）当作"模型后端"：
#   浏览器侧边栏/测试脚本 → /agent/chat → 本模块 → 扩展命令（inputs/fill/snapshot/click/chat_read）
#   → 在网页版输入框打字发送 → 轮询 chat_read 等回复 → 解析 JSON 工具协议 → 执行工具 → 把结果再贴回网页版

WEB_CHAT_URL = "https://www.doubao.com/chat/"
PANEL_TARGET = "panel"   # 扩展命令的特殊目标：侧边栏面板里嵌入的豆包聊天框（iframe）


def _panel_ok():
    """侧边栏面板里的豆包聊天框（iframe）现在能不能驱动到。"""
    try:
        r = _dispatch("chat_read", {"tabId": PANEL_TARGET}, timeout=12)
        return bool(r.get("ok") and isinstance(r.get("data"), dict))
    except Exception:
        return False

WEB_SYSTEM_PROMPT = """你是 Agent Bridge 的浏览器操作助手，运行在用户自己的 Chrome 里。你发出的每条消息都会被程序解析：要么当成一次工具调用去执行，要么当成最终回答给用户。

【输出协议｜必须严格遵守】
每次回复只输出一个 JSON 对象，不要任何解释文字，不要 markdown 代码块：
- 需要调用工具时：{"tool":"工具名","args":{...}}   （一次只调用一个工具）
- 任务完成或无需工具时：{"final":"给用户的最终回答，多行请用 \\n 表示换行"}

【可用工具】
- list_tabs {} 列出 Chrome 标签页
- open {"url":"https://..."} 新开标签页并加载
- navigate {"url":"..."} 当前标签页跳转
- back {} / forward {} / reload {} 后退 / 前进 / 刷新
- switch_tab {"tabId":123} 切换到指定标签页
- close_tab {"tabId":123} 关闭标签页
- snapshot {"maxElements":60,"maxText":2500} 读取当前标签页快照：标题、url、正文摘要、可交互元素列表（i、tag、text、href、placeholder）
- click {"index":0} 或 {"text":"可见文字"} 或 {"selector":"css"} 点击元素
- type {"index":1,"text":"要输入的字","submit":true} 往输入框打字（submit=true 会回车提交）
- scroll {"dy":600} 页面滚动（正数向下）
- get_text {"max":8000} 抓取当前页正文
- find {"text":"..."} 在当前页正文里查找
- wait {"text":"...","timeout":15000} 等文字或元素出现
- screenshot {} 截图存档

【规则】
1. 操作页面前先 snapshot 拿 index；页面跳转或点击之后 index 会失效，要重新 snapshot。
2. 页面事实只能来自工具返回，禁止编造。
3. 遇到登录、验证码、付款等需要用户本人处理的环节，停下并 {"final":"说明卡在哪一步"}。
4. 工具结果会以【工具结果｜工具名】消息发给你；根据结果决定下一步，任务完成再输出 {"final":"..."}。
5. 回答用中文、简洁，直接给结果；final 里不要提 JSON、协议这类字样。"""


def _web_read(tab_id):
    r = _dispatch("chat_read", {"tabId": tab_id}, timeout=30)
    if not r.get("ok"):
        return None
    return r.get("data") or {}


def _web_find_tab():
    r = _dispatch("list_tabs", {}, timeout=30)
    tabs = (r.get("data") or []) if r.get("ok") else []
    for t in tabs:
        if "doubao.com/chat" in (t.get("url") or ""):
            return t.get("id")
    return None


def _web_ensure_tab():
    tid = _web_find_tab()
    if tid:
        return tid
    r = _dispatch("open", {"url": WEB_CHAT_URL, "wait": True, "active": True}, timeout=45)
    if r.get("ok") and isinstance(r.get("data"), dict) and r["data"].get("tabId"):
        time.sleep(3.0)
        return r["data"]["tabId"]
    return None


def _web_new_chat(tab_id):
    if tab_id == PANEL_TARGET:
        r = _dispatch("navigate", {"tabId": tab_id, "url": WEB_CHAT_URL, "wait": True}, timeout=45)
        time.sleep(2.5)
        return bool(r.get("ok"))
    _dispatch("activate", {"tabId": tab_id}, timeout=30)
    r = _dispatch("navigate", {"tabId": tab_id, "url": WEB_CHAT_URL, "wait": True}, timeout=45)
    time.sleep(2.5)
    return bool(r.get("ok"))


def _web_open_thread(tab_id, url):
    """打开一个已有的豆包对话线程（固定复用的“已带规则”线程）。"""
    if tab_id == PANEL_TARGET:
        r = _dispatch("navigate", {"tabId": tab_id, "url": url, "wait": True}, timeout=45)
        time.sleep(2.5)
        return bool(r.get("ok"))
    _dispatch("activate", {"tabId": tab_id}, timeout=30)
    r = _dispatch("navigate", {"tabId": tab_id, "url": url, "wait": True}, timeout=45)
    time.sleep(2.5)
    return bool(r.get("ok"))


def _web_log(*a):
    try:
        print(time.strftime("[%H:%M:%S]"), "[web]", *a, flush=True)
    except Exception:
        pass


def _web_wait_inputs(tab_id, timeout=20):
    """轮询等豆包页面出现输入框（页面/对话加载慢时别急着报错）。"""
    deadline = time.time() + timeout
    while True:
        r = _dispatch("inputs", {"tabId": tab_id}, timeout=30)
        inputs = ((r.get("data") or {}).get("inputs") or []) if r.get("ok") else []
        if inputs:
            return inputs
        if time.time() >= deadline:
            return []
        time.sleep(0.8)


def _web_compact(s):
    out = []
    for ch in (s or ""):
        if ch.isspace() or ch in ("\"", "'", chr(92)):
            continue
        out.append(ch)
    return "".join(out)


def _same_text(a, b):
    """两条消息文本是不是同一条：忽略空白/引号/反斜杠（隐藏气泡用 textContent 读时换行会丢失）。"""
    ca, cb = _web_compact(a), _web_compact(b)
    if not ca or not cb:
        return False
    if ca == cb:
        return True
    return (len(ca) >= 12 and ca[:120] in cb) or (len(cb) >= 12 and cb[:200] in ca)


def _web_net_total(tab_id):
    try:
        r = _dispatch("netlog", {"tabId": tab_id, "keep": 1}, timeout=15)
        return int(((r.get("data") or {}).get("total")) or 0) if r.get("ok") else None
    except Exception:
        return None


def _web_check_sent(tab_id, text, timeout=20, net_base=None):
    """确认刚发的那条消息真的发出去了：
    1) 线程末尾出现内容匹配的 user 消息（或页面在生成中）；
    2) netlog 里出现新的、body 含本条文本的 /chat/completion 请求（请求已发出但页面还没渲染也算）。"""
    want = _norm_ws(text)
    key = want[:60]
    compact = _web_compact(text)[:14]
    t0 = time.time()
    while time.time() - t0 < timeout:
        time.sleep(0.4)
        d = _web_read(tab_id) or {}
        msgs = d.get("messages") or []
        for m in reversed(msgs[-3:]):
            if m.get("role") != "user":
                continue
            ut = _norm_ws(m.get("text"))
            if not ut:
                continue
            if ut == want or key in ut or (len(ut) >= 12 and ut[:60] in want) or _same_text(ut, want):
                return True
        if d.get("generating"):
            return True
        if compact and net_base is not None:
            try:
                nl = _dispatch("netlog", {"tabId": tab_id, "keep": 12}, timeout=15)
                data = nl.get("data") or {}
                total = int(data.get("total") or 0)
                log = data.get("log") or []
                if total > net_base:
                    for e in log[-(total - net_base):]:
                        u = e.get("url") or ""
                        if "chat/completion" not in u:
                            continue
                        b = (e.get("body") or "").replace("\\n", "").replace('\\"', '"').replace("\\\\", "\\")
                        if compact in _web_compact(b):
                            return True
            except Exception:
                pass
    return False


def _web_find_send_btn(tab_id, wait_s=6.0):
    """填字后发送按钮是异步渲染的：轮询 snapshot 直到出现 发送 按钮。"""
    t0 = time.time()
    while True:
        snap = _dispatch("snapshot", {"tabId": tab_id, "maxElements": 260, "maxText": 20}, timeout=30)
        els = ((snap.get("data") or {}).get("elements") or []) if snap.get("ok") else []
        for e in els:
            if (e.get("text") or "").strip() == "发送" or (e.get("ariaLabel") or "") == "发送":
                return e
        if time.time() - t0 >= wait_s:
            return None
        time.sleep(0.3)


def _web_send(tab_id, text):
    """往豆包网页版输入框填字并点发送；发出后校验（DOM + netlog 请求层证据），没生效才重试。"""
    inputs = _web_wait_inputs(tab_id, timeout=20)
    if not inputs:
        return {"ok": False, "error": "豆包页面没找到输入框（可能未登录、被弹窗挡住、原来的对话被删了或页面改版）"}
    inp = sorted(inputs, key=lambda x: -(x.get("w") or 0))[0]
    last_err = None
    for attempt in range(3):
        r2 = _dispatch("fill", {"tabId": tab_id, "i": inp["i"], "text": text}, timeout=30)
        if not (r2.get("ok") and isinstance(r2.get("data"), dict) and r2["data"].get("ok")):
            last_err = "往输入框写字失败: %s" % (r2.get("error") or (r2.get("data") or {}).get("error") or "未知")
            time.sleep(0.6)
            continue
        net_base = _web_net_total(tab_id)
        btn = _web_find_send_btn(tab_id, wait_s=6.0)
        how = "btn"
        if btn is not None:
            cl = _dispatch("click", {"tabId": tab_id, "index": btn["i"]}, timeout=30)
            if not (cl.get("ok") and isinstance(cl.get("data"), dict) and cl["data"].get("ok")):
                last_err = "点发送按钮失败: %s" % (cl.get("error") or "未知")
                how = "btn-fail"
        else:
            how = "enter"
            r3 = _dispatch("type", {"tabId": tab_id, "index": inp["i"], "text": text, "submit": True}, timeout=30)
            last_err = None if r3.get("ok") else "找不到发送按钮，回车提交也失败"
        if how != "btn-fail" and _web_check_sent(tab_id, text, timeout=20, net_base=net_base):
            _web_log("send ok (attempt %d, %s)" % (attempt + 1, how))
            return {"ok": True}
        _web_log("send NOT confirmed (attempt %d, %s), retry" % (attempt + 1, how))
        last_err = last_err or "点了发送但线程里没出现这条消息"
        inputs2 = _web_wait_inputs(tab_id, timeout=8)
        if inputs2:
            inp = sorted(inputs2, key=lambda x: -(x.get("w") or 0))[0]
        time.sleep(0.5)
    return {"ok": False, "error": last_err or "发送没有生效"}


def _norm_ws(s):
    return re.sub(r"\s+", " ", (s or "")).strip()


def _web_wait_reply(tab_id, sent_text, timeout=240):
    """轮询 chat_read，直到豆包网页版对本次发送给出新的 assistant 回复且文本稳定（流式结束）。

    注意：豆包网页版的消息列表是虚拟滚动，DOM 里只保留可见附近的 union_message，
    消息总数会随滚动增减，所以不能用"消息条数变多"判断新回复。做法分两段：
      1) 先等到末尾出现我们刚发的那条 user 消息（确认发送已生效）；
      2) 再等到它后面出现 assistant 消息，且连续几次读到相同文本、页面不在生成中。
    """
    sent_norm = _norm_ws(sent_text)
    start = time.time()
    sent_seen = False
    last_text = None
    stable = 0
    while time.time() - start < timeout:
        time.sleep(0.8)
        d = _web_read(tab_id)
        if not d:
            continue
        msgs = d.get("messages") or []
        if not msgs:
            continue
        if not sent_seen:
            for i in range(len(msgs) - 1, -1, -1):
                m = msgs[i]
                if m.get("role") == "user":
                    ut = _norm_ws(m.get("text"))
                    if ut and (ut == sent_norm or (len(ut) >= 12 and ut[:120] in sent_norm) or (len(sent_norm) >= 12 and sent_norm[:200] in ut) or _same_text(ut, sent_norm)):
                        sent_seen = True
                    break
            if not sent_seen:
                continue
            time.sleep(0.5)
            continue
        if d.get("generating"):
            stable = 0
            continue
        if msgs[-1].get("role") != "assistant":
            continue
        txt = (msgs[-1].get("text") or "").strip()
        if not txt:
            continue
        if txt.startswith("正在工作") or txt in ("正在思考", "正在思考中", "思考中", "正在生成", "正在分析", "正在搜索", "正在联网搜索"):
            stable = 0
            continue
        if txt == last_text:
            stable += 1
        else:
            stable = 0
            last_text = txt
        if stable >= 3:
            return txt, msgs
    return None, None


def _web_turn(task, tab_id, text, timeout=240, on_sent=None):
    """发一条消息给豆包网页版并等它的回复文本。on_sent: 确认发出后的回调（线程镜像用）。"""
    s = _web_send(tab_id, text)
    if not s.get("ok") and "没找到输入框" in (s.get("error") or "") and _ctx.get("recover_url"):
        # 豆包标签页可能被误导航走/页面跑偏 → 回到固定线程再试一次
        _web_log("no input box -> reopen thread and retry: %s" % _ctx.get("recover_url"))
        _web_open_thread(tab_id, _ctx["recover_url"])
        s = _web_send(tab_id, text)
    if not s.get("ok"):
        return None, s.get("error") or "发送失败"
    if on_sent:
        try:
            on_sent()
        except Exception:
            pass
    reply, msgs = _web_wait_reply(tab_id, text, timeout=timeout)
    if reply is None:
        return None, "等待豆包网页版回复超时（%ds）" % timeout
    return reply, None


def _parse_web_reply(text):
    """解析豆包网页版的回复：{"tool":..,"args":..} 或 {"final":".."}；解析不了就当普通最终回答。"""
    raw = (text or "").strip()
    t = raw
    if t.startswith("```"):
        t = re.sub(r"^```[a-zA-Z]*\s*", "", t)
        t = re.sub(r"\s*```\s*$", "", t).strip()
    obj = None
    try:
        obj = json.loads(t)
    except Exception:
        m = re.search(r"\{.*\}", t, re.S)
        if m:
            try:
                obj = json.loads(m.group(0))
            except Exception:
                obj = None
    if isinstance(obj, dict):
        if isinstance(obj.get("tool"), str) and obj.get("tool").strip():
            args = obj.get("args")
            return ("tool", obj["tool"].strip(), args if isinstance(args, dict) else {})
        if isinstance(obj.get("final"), str):
            return ("final", obj["final"])
    # 宽松兜底：{"final": "..."} 里有裸换行导致 JSON 非法
    m = re.search(r'"final"\s*:\s*"(.*)"\s*\}?\s*$', t, re.S)
    if m and t.lstrip().startswith("{"):
        body = m.group(1)
        body = body.replace('\\"', '"').replace("\\n", "\n").replace("\\\\", "\\")
        return ("final", body)
    return ("final", raw)


def _run_task_web(task, sess, cfg):
    try:
        # 优先驱动「侧边栏面板里嵌入的豆包聊天框」（那个 iframe 就是用户眼前的那条对话）；
        # 面板没开 / 不在豆包网页版模式时，退回后台那个豆包标签页。
        panel = _panel_ok()
        tab_id = PANEL_TARGET if panel else _web_ensure_tab()
        if not tab_id:
            task.finish({"t": "error", "error": "找不到豆包网页版聊天框（面板没开，也没有 www.doubao.com/chat 标签页）：请打开 Agent Bridge 侧边栏并确认已登录豆包网页版。"})
            return
        if not panel:
            _dispatch("activate", {"tabId": tab_id}, timeout=30)
        _ctx["doubao_tab"] = tab_id
        _ctx["work_tab"] = None
        try:
            # 把系统规则同步到扩展存储：inject_rule.js 会在“新对话第一条请求”的 body 里把规则前缀塞进去
            _dispatch("rule_set", {"enabled": True, "text": WEB_SYSTEM_PROMPT}, timeout=20)
        except Exception:
            pass
        web = sess.setdefault("web", {"ready": False, "tab": None, "turns": 0})
        max_steps = int(cfg.get("max_steps") or 16)

        # 1) 规则常驻：固定复用一个“首条消息就是规则”的豆包对话线程。
        #    后续任务直接在这个线程里发请求，不再每次往对话里塞开头规则；
        #    只有还没建线程、或线程累计任务数到上限时才新开线程并装一次规则。
        thread_url = (cfg.get("web_thread_url") or "").strip()
        max_turns = int(cfg.get("web_thread_max_turns") or 25)
        need_new = (not thread_url) or (int(web.get("turns") or 0) >= max_turns)
        _web_log("task start; thread_url=%s need_new=%s turns=%s" % (thread_url, need_new, web.get("turns")))
        if not need_new:
            _web_open_thread(tab_id, thread_url)
            if not _web_wait_inputs(tab_id, timeout=15):
                # 固定线程打不开（对话被删/失效：页面是空白“新对话”、没有输入框）→ 重建线程并重装规则
                _web_log("fixed thread has no input box -> recreate thread")
                need_new = True
            else:
                d0 = _web_read(tab_id) or {}
                msgs0 = d0.get("messages") or []
                if not msgs0:
                    time.sleep(2.0)
                    msgs0 = (_web_read(tab_id) or {}).get("messages") or []
                if not msgs0:
                    _web_log("fixed thread page has input but no messages (deleted/blank) -> recreate thread")
                    need_new = True
        if need_new:
            # 规则不再作为一条对话消息发给豆包：扩展会在新对话的第一条请求里注入规则（请求层），页面只显示用户原话
            if not _web_new_chat(tab_id):
                raise RuntimeError("打开豆包新对话失败")
            web["turns"] = 0
            _thread_clear(task.session)
        _ctx["recover_url"] = (get_config() or {}).get("web_thread_url") or thread_url or WEB_CHAT_URL
        web["ready"] = True
        web["tab"] = tab_id
        web["turns"] = int(web.get("turns") or 0) + 1

        # 2) 发用户请求（新对话的首条请求由扩展在请求层注入规则前缀）
        _sent_text = "用户请求：\n" + task.message
        reply, err = _web_turn(task, tab_id, _sent_text, timeout=240,
                               on_sent=lambda t=_sent_text: _thread_append(task.session, "user", t))
        if reply is None:
            raise RuntimeError(err or "豆包网页版没有回复")
        _thread_append(task.session, "assistant", reply)
        if need_new:
            d = _web_read(tab_id) or {}
            new_url = (d.get("url") or "").strip()
            if new_url and "/chat/" in new_url and new_url.rstrip("/") != WEB_CHAT_URL.rstrip("/"):
                set_config({"web_thread_url": new_url})
                _web_log("new thread (rule injected in request): %s" % new_url)

        final_text = None
        for step in range(max_steps):
            if task.stopped:
                final_text = "（已停止）"
                break
            parsed = _parse_web_reply(reply)
            if parsed[0] == "final":
                final_text = parsed[1]
                break
            _, name, args = parsed
            cid = "web-%d" % step
            task.emit({"t": "tool_call", "id": cid, "name": name, "args": args})
            result, summary = run_tool(name, args)
            task.emit({"t": "tool_result", "id": cid, "name": name, "ok": bool(result.get("ok")), "summary": summary})
            fb = ("【工具结果｜%s】\n%s\n\n请继续：需要下一步就只输出下一个 JSON 工具调用，否则只输出 {\"final\":\"最终答复\"}。"
                  % (name, json.dumps(result, ensure_ascii=False)[:6000]))
            reply, err = _web_turn(task, tab_id, fb, timeout=240,
                                   on_sent=lambda t=fb: _thread_append(task.session, "user", t))
            if reply is None:
                raise RuntimeError(err or "等待豆包网页版回复失败")
            _thread_append(task.session, "assistant", reply)
        if final_text is None:
            final_text = "（已达到最大步骤数 %d，先停在这里；可以回复“继续”让我接着做。）" % max_steps
        task.emit({"t": "done", "text": final_text})
        with sess["lock"]:
            sess["messages"].append({"role": "user", "content": task.message})
            sess["messages"].append({"role": "assistant", "content": final_text})
            sess["messages"] = sess["messages"][-40:]
            _hist_save(task.session, sess["messages"])
        task.finish()
    except Exception as e:  # noqa
        task.finish({"t": "error", "error": str(e)})


def chat(session, message):
    sid = session or "default"
    task = Task(sid, message)
    with _cfg_lock:
        _tasks[task.id] = task
        _tasks_order.append(task.id)
        while len(_tasks_order) > 30:
            old = _tasks_order.pop(0)
            _tasks.pop(old, None)
    threading.Thread(target=_run_task, args=(task,), daemon=True).start()
    return {"ok": True, "task": task.id}


def get_events(task_id, after, wait):
    with _cfg_lock:
        task = _tasks.get(task_id)
    if not task:
        return {"ok": False, "error": "任务不存在或已过期"}
    deadline = time.time() + max(0.0, min(float(wait or 0), 25.0))
    with task.cond:
        while len(task.events) <= after and not task.done:
            left = deadline - time.time()
            if left <= 0:
                break
            task.cond.wait(timeout=left)
        evs = task.events[after:]
        nxt = after + len(evs)
        done = task.done
    return {"ok": True, "events": evs, "next": nxt, "done": done}


def stop(task_id):
    with _cfg_lock:
        task = _tasks.get(task_id)
    if task:
        task.stopped = True
    return {"ok": True}


def history(session):
    s = _get_session(session or "default")
    with s["lock"]:
        return {"ok": True, "messages": list(s["messages"])}


def reset(session):
    sid = session or "default"
    s = _get_session(sid)
    with s["lock"]:
        s["messages"] = []
        s["web"] = {"ready": False, "tab": None}
        _hist_save(sid, [])
    _thread_clear(sid)
    return {"ok": True}


def set_dispatcher(fn):
    global _dispatch
    _dispatch = fn
    _load_config()


# ------------------------------------------------------------------ 面板豆包聊天框直驱
# 在面板的「豆包界面」里像平时一样直接打字 → 那条消息已经发进豆包线程 → 这里盯着 thread 的最后一条消息，
# 发现用户发来新问题就接管：等豆包的回复 → 解析工具协议 → 执行工具 → 把工具结果贴回同一个聊天框。

_watch = {"started": False, "inited": False, "busy": False, "last_sig": None, "beat": 0.0, "last_err": "", "last_read": ""}
_watch_lock = threading.Lock()


def _last_user_msg(msgs):
    """从消息列表末尾往前找最新的一条 user 消息；返回 (index, msg)。"""
    for i in range(len(msgs) - 1, -1, -1):
        m = msgs[i]
        if m.get("role") == "user":
            return i, m
    return -1, None


def _user_sig(msgs, idx, m):
    """最新一条用户消息的签名：文本哈希 + 它后面已有几条 assistant 消息（区分“同一句话又发了一遍”）。"""
    n_after = sum(1 for x in msgs[idx + 1:] if x.get("role") == "assistant")
    return hashlib.md5(_norm_ws(m.get("text") or "")[:600].encode("utf-8", "ignore")).hexdigest() + "|" + str(n_after)


def _panel_watch_loop():
    while True:
        time.sleep(1.2)
        _watch["beat"] = time.time()
        try:
            if get_config().get("provider") != "doubao_web" or _dispatch is None:
                _watch["inited"] = False
                continue
            if _watch["busy"]:
                continue
            r = _dispatch("chat_read", {"tabId": PANEL_TARGET}, timeout=8)
            if not (r.get("ok") and isinstance(r.get("data"), dict)):
                _watch["inited"] = False
                _watch["last_read"] = "fail: " + str((r or {}).get("error") or "")[:160]
                continue
            d = r["data"]
            msgs = d.get("messages") or []
            _watch["last_read"] = "ok %d msgs" % len(msgs)
            idx, um = _last_user_msg(msgs)
            if um is None:
                continue
            sig = _user_sig(msgs, idx, um)
            if not _watch["inited"]:
                _watch["inited"] = True
                _watch["last_sig"] = sig
                continue
            if sig == _watch["last_sig"]:
                continue
            _watch["last_sig"] = sig
            text = (um.get("text") or "").strip()
            if not text or text.startswith("【工具结果｜") or text.startswith("用户请求："):
                continue  # 这些是 agent 自己往聊天框里贴的，不算用户新提问
            _watch["busy"] = True
            threading.Thread(target=_run_panel_task, args=(text, (d.get("url") or "").strip()), daemon=True).start()
        except Exception as e:
            _watch["last_err"] = str(e)[:200]
            try:
                _web_log("watch loop err:", e)
            except Exception:
                pass


def _run_panel_task(user_text, thread_url=""):
    """用户在面板里的豆包聊天框直接打字后，由这里接管：等回复 → 解析工具协议 → 执行 → 回贴结果。"""
    task = Task("default", user_text)
    with _cfg_lock:
        _tasks[task.id] = task
        _tasks_order.append(task.id)
        while len(_tasks_order) > 30:
            _tasks.pop(_tasks_order.pop(0), None)
    _web_log("panel task:", user_text[:80].replace("\n", " "))
    try:
        _ctx["doubao_tab"] = PANEL_TARGET
        _ctx["work_tab"] = None
        try:
            _dispatch("rule_set", {"enabled": True, "text": WEB_SYSTEM_PROMPT}, timeout=20)
        except Exception:
            pass
        sess = _get_session("default")
        max_steps = int(get_config().get("max_steps") or 16)
        _ctx["recover_url"] = (get_config() or {}).get("web_thread_url") or thread_url or WEB_CHAT_URL
        _thread_append("default", "user", user_text)
        reply, _msgs = _web_wait_reply(PANEL_TARGET, user_text, timeout=240)
        if reply is None:
            raise RuntimeError("等待豆包网页版回复超时（240s）")
        _thread_append("default", "assistant", reply)
        final_text = None
        for step in range(max_steps):
            if task.stopped:
                final_text = "（已停止）"
                break
            parsed = _parse_web_reply(reply)
            if parsed[0] == "final":
                final_text = parsed[1]
                break
            _, name, args = parsed
            cid = "panel-%d" % step
            task.emit({"t": "tool_call", "id": cid, "name": name, "args": args})
            result, summary = run_tool(name, args)
            task.emit({"t": "tool_result", "id": cid, "name": name, "ok": bool(result.get("ok")), "summary": summary})
            fb = ("【工具结果｜%s】\n%s\n\n请继续：需要下一步就只输出下一个 JSON 工具调用，否则只输出 {\"final\":\"最终答复\"}。"
                  % (name, json.dumps(result, ensure_ascii=False)[:6000]))
            reply, err = _web_turn(task, PANEL_TARGET, fb, timeout=240,
                                   on_sent=lambda t=fb: _thread_append("default", "user", t))
            if reply is None:
                raise RuntimeError(err or "等待豆包网页版回复失败")
            _thread_append("default", "assistant", reply)
        if final_text is None:
            final_text = "（已达到最大步骤数 %d，先停在这里；可以回复“继续”让我接着做。）" % max_steps
        task.emit({"t": "done", "text": final_text})
        with sess["lock"]:
            sess["messages"].append({"role": "user", "content": user_text})
            sess["messages"].append({"role": "assistant", "content": final_text})
            sess["messages"] = sess["messages"][-40:]
            _hist_save("default", sess["messages"])
        task.finish()
    except Exception as e:  # noqa
        _web_log("panel task error:", e)
        task.finish({"t": "error", "error": str(e)})
    finally:
        _watch["busy"] = False
        try:
            r = _dispatch("chat_read", {"tabId": PANEL_TARGET}, timeout=8)
            if r.get("ok") and isinstance(r.get("data"), dict):
                dd = r["data"]
                ms = dd.get("messages") or []
                idx2, um2 = _last_user_msg(ms)
                if um2 is not None:
                    _watch["last_sig"] = _user_sig(ms, idx2, um2)
                cur = (dd.get("url") or "").strip()
                if cur and "/chat/" in cur and cur.rstrip("/") != (get_config().get("web_thread_url") or "").rstrip("/"):
                    set_config({"web_thread_url": cur})
        except Exception:
            pass


def start_panel_watcher():
    with _watch_lock:
        if _watch["started"]:
            return
        _watch["started"] = True
    threading.Thread(target=_panel_watch_loop, daemon=True).start()