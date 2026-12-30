import json, sys, time, urllib.request

def cmd(name, args, timeout=30):
    body = json.dumps({"cmd": name, "args": args, "timeout": timeout}).encode()
    req = urllib.request.Request("http://127.0.0.1:8765/command", data=body,
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout + 10) as r:
        return json.loads(r.read().decode("utf-8"))

text = sys.argv[1]
r = cmd("inputs", {"tabId": "panel"})
ins = (r.get("data") or {}).get("inputs") or []
print("inputs:", [(x.get("i"), x.get("tag"), x.get("w"), x.get("h"), x.get("testid")) for x in ins])
inp = sorted(ins, key=lambda x: -(x.get("w") or 0))[0]
r = cmd("fill", {"tabId": "panel", "i": inp["i"], "text": text})
d = r.get("data") or {}
print("fill:", r.get("ok"), r.get("error"), "ok=", d.get("ok"), "val_len=", len(d.get("value") or ""), repr((d.get("value") or "")[:60]))
time.sleep(1.0)
s = cmd("snapshot", {"tabId": "panel", "maxElements": 300, "maxText": 10})
els = (s.get("data") or {}).get("elements") or []
print("snapshot els:", len(els), "url:", (s.get("data") or {}).get("url"))
btns = [(e.get("i"), e.get("text"), e.get("ariaLabel")) for e in els if (e.get("text") or "")=="发送" or (e.get("ariaLabel") or "")=="发送"]
print("send btns:", btns)
if btns:
    c = cmd("click", {"tabId": "panel", "index": btns[0][0]})
    print("click:", c.get("ok"), c.get("error"), json.dumps(c.get("data"), ensure_ascii=False)[:200])
time.sleep(3)
cr = cmd("chat_read", {"tabId": "panel"})
dd = cr.get("data") or {}
print("after: gen", dd.get("generating"), "count", dd.get("count"), "input", repr(dd.get("inputText"))[:100])
ms = dd.get("messages") or []
for m in ms[-2:]:
    print("  ", m["role"], "|", (m["text"] or "")[:100].replace("\n", " "))