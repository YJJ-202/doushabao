#!/usr/bin/env python3
"""命令行测试侧边栏对话链路：python test_agent.py "你的指令"

直接跟本地桥的 /agent/chat 说话，把工具调用和回答实时打印出来（和侧边栏走的是同一套接口）。
"""
import json
import sys
import urllib.request

BASE = "http://127.0.0.1:8765"


def post(path, obj):
    req = urllib.request.Request(BASE + path, data=json.dumps(obj).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST")
    return json.loads(urllib.request.urlopen(req, timeout=60).read().decode("utf-8"))


def get(path):
    return json.loads(urllib.request.urlopen(BASE + path, timeout=60).read().decode("utf-8"))


def main():
    msg = " ".join(sys.argv[1:]) or "打开 example.com 然后告诉我页面标题"
    print(">> " + msg)
    r = post("/agent/chat", {"session": "cli-test", "message": msg})
    if not r.get("ok"):
        print("ERROR:", r)
        return
    task, after = r["task"], 0
    while True:
        e = get("/agent/events?task=%s&after=%d&wait=20" % (task, after))
        if not e.get("ok"):
            print("ERROR:", e)
            return
        for ev in e["events"]:
            t = ev["t"]
            if t == "delta":
                print(ev["text"], end="", flush=True)
            elif t == "tool_call":
                print("\n[TOOL] %s %s" % (ev["name"], json.dumps(ev["args"], ensure_ascii=False)))
            elif t == "tool_result":
                print("[RESULT] %s %s" % ("OK" if ev["ok"] else "FAIL", ev["summary"]))
            elif t == "done":
                print("\n[DONE] " + (ev.get("text") or "")[:400])
            elif t == "error":
                print("\n[ERROR] " + ev["error"])
        after = e["next"]
        if e["done"]:
            break


if __name__ == "__main__":
    main()