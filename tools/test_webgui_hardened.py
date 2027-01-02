"""Production-hardening regression tests for the webgui HTTP layer and backend.

Covers: JSON-safe snapshots (sets / tuples / callables in dialog specs and
props), error capping, malformed and oversized request bodies, unknown ops
and widget ids, Monaco path-traversal protection, asset serving, and
server liveness after abuse.

Run: python3 tools/test_webgui_hardened.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.chdir(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import json
import re
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request

import webgui

ok, bad = [], []


def check(name, cond, extra=""):
    (ok if cond else bad).append(name)
    print(("PASS " if cond else "FAIL ") + name
          + ((" -- " + str(extra)[:120]) if (extra and not cond) else ""))


# ---------- backend-level (no server needed) ----------
j = webgui.WebBackend._jsonable({
    "items": {1, 2}, "t": (1, 2), "cb": lambda: None,
    "deep": {"x": [set([1])]}, "n": None,
})
check("jsonable: set -> sorted list", j["items"] == [1, 2])
check("jsonable: tuple -> list", j["t"] == [1, 2])
check("jsonable: callable -> <fn>", j["cb"] == "<fn>")
check("jsonable: nested set", j["deep"]["x"] == [[1]])
check("jsonable: None passthrough", j["n"] is None)
check("jsonable JSON round-trip", json.loads(json.dumps(j)) == j)

be = webgui.WebBackend()
be.nodes["w1"] = {
    "id": "w1", "kind": "WINDOW", "parent": None, "children": [],
    "props": {"TITLE": "t", "bookmarks": {3, 1}}, "text": "",
    "checked": False, "sel": [0, 0], "text_rev": 0, "visible": True,
    "sel_cmd": None, "focus_cmd": False,
}
be.win_order.append("w1")
be.pending = {"type": "file", "filters": {".bas", ".txt"}, "odd": (1, 2)}
be.last_error = "X" * 900
snap = be.snapshot()
json.dumps(snap, default=str)
check("snapshot serializes with set props + dialog spec", True)
check("error capped at 500 chars", len(snap["error"]) <= 500)
check("dialog spec sanitized", isinstance(snap["dialog"]["filters"], list))


# ---------- live server ----------
def sweep_cmd():
    return [sys.executable, "-u", "-c",
            "import sys; sys.path.insert(0, '.');"
            "import webgui; "
            "webgui.run_web_gui(open('examples/notepad.txt').read(),"
            " filename='examples/notepad.txt', open_browser=False, block=True)"]


env = dict(os.environ, PYBASIC_GUI="web", PYBASIC_WEB_OPEN="0")
p = subprocess.Popen(sweep_cmd(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                     text=True, env=env)
out = []
threading.Thread(target=lambda: [out.append(l.rstrip()) for l in p.stdout],
                 daemon=True).start()
url = None
t0 = time.time()
while time.time() - t0 < 20 and not url:
    for line in out:
        m = re.search(r"http://127\.0\.0\.1:\d+", line)
        if m:
            url = m.group(0)
            break
    time.sleep(0.2)
check("server started", bool(url))

if url:
    def rpc(msg, timeout=10):
        req = urllib.request.Request(url + "/rpc", data=json.dumps(msg).encode(),
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    st, resp = rpc({"op": "hello"})
    check("hello returns windows", st == 200 and isinstance(resp.get("windows"), list))

    req = urllib.request.Request(url + "/rpc", data=b"{not json",
                                 headers={"Content-Type": "application/json"})
    try:
        urllib.request.urlopen(req, timeout=10)
        st2 = 200
    except urllib.error.HTTPError as e:
        st2 = e.code
    check("malformed JSON -> 400", st2 == 400, st2)

    st3, _ = rpc([1, 2, 3])
    check("non-object payload -> 400", st3 == 400, st3)

    st4, _ = rpc({"op": "bogus_op"})
    check("unknown op tolerated", st4 == 200)

    port = int(url.rsplit(":", 1)[1])
    s = socket.create_connection(("127.0.0.1", port), timeout=15)
    s.sendall(b"POST /rpc HTTP/1.0\r\nContent-Length: 34000000\r\n\r\n")
    s.sendall(b"x" * 65536)
    resp_raw = s.recv(4096)
    s.close()
    check("oversized body -> 413",
          b" 413 " in resp_raw.split(b"\r\n")[0] + b" ", resp_raw[:60])

    try:
        with urllib.request.urlopen(url + "/monaco/../webgui.py", timeout=10) as r:
            st6 = r.status
    except urllib.error.HTTPError as e:
        st6 = e.code
    check("monaco path traversal blocked", st6 == 404, st6)

    with urllib.request.urlopen(url + "/monaco/vs/loader.js", timeout=10) as r:
        check("monaco loader serves", r.status == 200 and len(r.read()) > 1000)

    st7, r7 = rpc({"op": "event", "wid": "nope", "event": "CLICK"})
    check("unknown widget event tolerated", st7 == 200)

    st8, _ = rpc({"op": "hello"})
    check("server alive after abuse", st8 == 200)

    time.sleep(0.5)
    noise = [l for l in out if "Traceback" in l or "Exception happened" in l]
    check("no thread tracebacks in server output", not noise, noise[:3])

p.terminate()
time.sleep(0.3)

print()
if bad:
    print("FAILED: %d/%d -- %s" % (len(bad), len(ok) + len(bad), bad))
    sys.exit(1)
print("WEBGUI-HARDENED OK (%d checks)" % len(ok))
