import json, sys, time, urllib.request

def cmd(name, args, timeout=30):
    body = json.dumps({"cmd": name, "args": args, "timeout": timeout}).encode()
    req = urllib.request.Request("http://127.0.0.1:8765/command", data=body,
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout + 10) as r:
        return json.loads(r.read().decode("utf-8"))

text = sys.argv[1] if len(sys.argv) > 1 else "打开 example.com 告诉我页面标题"

r = cmd("inputs", {"tabId": "panel"})
ins = (r.get("data") or {}).get("inputs") or []
print("inputs:", [(x.get("i"), x.get("tag"), x.get("w"), (x.get("value") or "")[:20]) for x in ins])
if not ins:
    print("no input"); sys.exit(1)
inp = sorted(ins, key=lambda x: -(x.get("w") or 0))[0]

r = cmd("fill", {"tabId": "panel", "i": inp["i"], "text": text})
print("fill:", json.dumps(r, ensure_ascii=False)[:300])

btn = None
t0 = time.time()
while time.time() - t0 < 8:
    s = cmd("snapshot", {"tabId": "panel", "maxElements": 260, "maxText": 20})
    els = (s.get("data") or {}).get("elements") or []
    for e in els:
        if (e.get("text") or "").strip() == "发送" or (e.get("ariaLabel") or "") == "发送":
            btn = e; break
    if btn: break
    time.sleep(0.4)
print("send btn:", btn)
if btn:
    c = cmd("click", {"tabId": "panel", "index": btn["i"]})
    print("click:", json.dumps(c, ensure_ascii=False)[:300])