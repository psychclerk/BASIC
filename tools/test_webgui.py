"""End-to-end test for the web (HTML/JS) backend: webgui.py.

Runs examples/notepad.txt with the web backend (block=False) and drives the
real HTTP bridge like the browser would: render tree, typing, find/replace,
close veto, save dialog, quit.

    python tools/test_webgui.py        (needs mockwx only to import gui
                                        without real wxPython installed)
"""
import json
import os
import sys
import tempfile
import threading
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))

try:
    import mockwx  # noqa: F401 - stubs wx for sandbox/CI without real wx
except ImportError:
    pass

import webgui  # noqa: E402


def main():
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    src = open(os.path.join(here, "examples", "notepad.txt")).read()
    be = webgui.run_web_gui(src, os.path.join("examples", "notepad.txt"),
                            open_browser=False, block=False)
    url = be.url

    def rpc(msg):
        q = urllib.request.Request(url + "/rpc", json.dumps(msg).encode(),
                                   {"Content-Type": "application/json"})
        with urllib.request.urlopen(q, timeout=30) as r:
            return json.loads(r.read().decode())

    def find(tree, wid):
        def walk(n):
            if n["id"] == wid:
                return n
            for c in n["children"]:
                r = walk(c)
                if r:
                    return r
        for w in tree["windows"]:
            r = walk(w)
            if r:
                return r

    snap = rpc({"op": "hello"})
    wins = {w["id"]: w for w in snap["windows"]}
    assert wins["ui"]["visible"] and not wins["frwin"]["visible"]

    r = rpc({"op": "event", "wid": "ed", "event": "CHANGE",
             "payload": {"text": "alpha beta gamma beta", "sel": [0, 0]}})
    snap = rpc({"op": "hello"})
    assert find(snap, "ed")["text"] == "alpha beta gamma beta"
    assert find(snap, "ui")["props"].get("TITLE", "").startswith("Untitled *")

    rpc({"op": "event", "wid": "ed", "event": "CURSOR",
         "payload": {"args": [2, 5], "sel": [4, 4]}})
    snap = rpc({"op": "hello"})
    assert "Ln 2" in find(snap, "sb")["text"]

    rpc({"op": "event", "wid": "tb_find", "event": "CLICK"})
    snap = rpc({"op": "hello"})
    assert any(w["id"] == "frwin" and w["visible"] for w in snap["windows"])

    rpc({"op": "event", "wid": "fr_find_box", "event": "CHANGE",
         "payload": {"text": "beta", "sel": [4, 4]}})
    rpc({"op": "event", "wid": "fr_next", "event": "CLICK"})
    rpc({"op": "event", "wid": "fr_next", "event": "CLICK"})
    rpc({"op": "event", "wid": "fr_replace_box", "event": "CHANGE",
         "payload": {"text": "omega", "sel": [0, 0]}})
    r = rpc({"op": "event", "wid": "fr_repl", "event": "CLICK"})
    snap = rpc({"op": "hello"})
    assert find(snap, "ed")["text"] == "alpha beta gamma omega"
    r = rpc({"op": "event", "wid": "fr_all", "event": "CLICK"})
    snap = rpc({"op": "hello"})
    assert find(snap, "ed")["text"] == "alpha omega gamma omega"
    assert "Replaced 1" in find(snap, "sb")["text"]

    r = rpc({"op": "event", "wid": "frwin", "event": "CLOSE"})
    snap = rpc({"op": "hello"})
    assert r["veto"] is True and not find(snap, "frwin")["visible"]

    tmp = os.path.join(tempfile.mkdtemp(), "saved.txt")

    def saver():
        resp = rpc({"op": "event", "wid": "tb_save", "event": "CLICK"})
        s = rpc({"op": "hello"})
        assert "Saved" in find(s, "sb")["text"]

    th = threading.Thread(target=saver)
    th.start()
    deadline = time.time() + 10
    while be.pending is None and time.time() < deadline:
        time.sleep(0.05)
    assert be.pending and be.pending["type"] == "file" \
        and be.pending.get("mode") == "save"
    rpc({"op": "dialog", "value": tmp})
    th.join(30)
    assert not th.is_alive()
    assert os.path.isfile(tmp) and open(tmp).read() == "alpha omega gamma omega"

    rpc({"op": "event", "wid": "ui", "event": "CLOSE"})
    time.sleep(0.3)
    assert be.quit
    print("WEBGUI_TEST_OK (9/9 flows)")


if __name__ == "__main__":
    main()
