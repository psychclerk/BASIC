"""webgui.py — HTML/CSS/JS backend for PyBASIC GUI scripts (Option A).

Runs the same CREATE-based scripts as the wx backend, but renders them in a
browser page (WebView2 / Chrome / Edge) instead of wxWindows.

Architecture
------------
- gui.preprocess() rewrites scripts into `gui._CREATE/_SET/_ADD/_ON/SHOW/RUN`
  calls plus no-prefix builtins (MSG, INPUT, ...).  In web mode gui.py's
  module-level functions delegate to the WebBackend object set as gui._WEB:
  widgets become nodes in a JSON tree.
- A loopback-only HTTP server (127.0.0.1, ephemeral port) serves one page:
  a JS shell renders the tree as DOM (flex layouts, textarea editor, menus,
  toolbar, dialogs) and posts DOM events back as JSON.
- Python -> JS updates: long-poll `GET /poll?seq=N` (returns when seq moves).
  JS -> Python: `POST /rpc` (events, dialog results, hello).
- Editors/entries keep their text in the browser (typing never fights
  re-renders); Python-side writes bump `text_rev`, which the shell applies.

Enable with PYBASIC_GUI=web, or `python gui.py --web examples/notepad.txt`.
"""

import http.server
import json
import os
import re
import threading
import time
import webbrowser


# ----------------------------------------------------------------------------
# Backend

def _attr_upper(name):
    """Uppercase an attribute name, splitting camelCase humps into
    underscores so `tabsSelect` resolves like `TABS_SELECT`."""
    s = str(name)
    if "_" not in s and s != s.upper() and s != s.lower():
        s = re.sub(r"(?<!^)(?=[A-Z])", "_", s)
    return s.upper()


class WebBackend:
    """JSON widget tree + event/dialog dispatcher for the web shell."""

    def __init__(self):
        self.cond = threading.Condition(threading.RLock())
        self.seq = 1
        self.nodes = {}
        self.win_order = []
        self.handlers = {}          # (wid, EVENT) -> cb
        self.hotkeys = {}           # "CTRL+S" -> cb
        self.pending = None         # dialog spec while a dialog is open
        self.dialog_result = None
        self.dialog_done = False
        self.quit = False
        self.clipboard = ""
        self.undo = {}
        self.last_error = None
        self.block_run = True
        self.open_browser = True
        self.srv = None
        self.url = ""

    # -- tree ----------------------------------------------------------------
    def node(self, wid):
        return self.nodes.get(wid)

    def _pid(self, x):
        return x if isinstance(x, str) else getattr(x, "_wid", str(x))

    def register(self, kind, wid, parent):
        if wid in self.nodes:
            raise RuntimeError("duplicate widget id: %r" % (wid,))
        node = {
            "id": wid,
            "kind": str(kind).upper(),
            "parent": self._pid(parent) if parent else None,
            "children": [],
            "props": {},
            "text": "",
            "checked": False,
            "sel": [0, 0],
            "text_rev": 0,
            "visible": str(kind).upper() != "WINDOW",  # windows appear on SHOW
            "sel_cmd": None,
            "focus_cmd": False,
        }
        self.nodes[wid] = node
        if node["kind"] == "WINDOW":
            self.win_order.append(wid)
        elif node["parent"] and node["parent"] in self.nodes:
            self.nodes[node["parent"]]["children"].append(wid)
        return node

    def bump(self):
        self.seq += 1
        self.cond.notify_all()

    def with_cond(self, fn=None):
        with self.cond:
            if fn is not None:
                fn()
            self.bump()

    # -- snapshot ------------------------------------------------------------
    @staticmethod
    def _safe_props(props):
        out = {}
        for k, v in props.items():
            if k == "items" and isinstance(v, list):
                out[k] = [
                    [it[0], bool(it[3]) if len(it) > 3 else False]
                    if isinstance(it, (list, tuple)) else str(it)
                    for it in v]
            elif callable(v):
                out[k] = "<fn>"
            elif isinstance(v, (set, frozenset)):
                try:
                    out[k] = sorted(v)
                except TypeError:
                    out[k] = [str(x) for x in v]
            elif isinstance(v, (list, tuple)):
                out[k] = json.loads(json.dumps(
                    list(v), default=str))
            else:
                try:
                    json.dumps(v)
                    out[k] = v
                except (TypeError, ValueError):
                    out[k] = str(v)
        return out

    def _serialize(self, node):
        sel_cmd = node["sel_cmd"]
        focus_cmd = node["focus_cmd"]
        if sel_cmd is not None or focus_cmd:
            node["sel_cmd"] = None
            node["focus_cmd"] = False
        return {
            "id": node["id"],
            "kind": node["kind"],
            "props": self._safe_props(node["props"]),
            "text": node["text"],
            "checked": node["checked"],
            "sel": list(node["sel"]),
            "text_rev": node["text_rev"],
            "visible": node["visible"],
            "sel_cmd": sel_cmd,
            "focus_cmd": focus_cmd,
            "children": [self._serialize(self.nodes[c]) for c in node["children"]
                         if c in self.nodes],
        }

    @staticmethod
    def _jsonable(obj, depth=0):
        """Best-effort conversion of a dialog spec / error value to JSON-safe data."""
        if depth > 8:
            return str(obj)
        if obj is None or isinstance(obj, (bool, int, float, str)):
            return obj
        if isinstance(obj, (set, frozenset)):
            try:
                return sorted(obj)
            except TypeError:
                return sorted(str(x) for x in obj)
        if isinstance(obj, (list, tuple)):
            return [WebBackend._jsonable(x, depth + 1) for x in obj]
        if isinstance(obj, dict):
            return {str(k): WebBackend._jsonable(v, depth + 1)
                    for k, v in obj.items()}
        if callable(obj):
            return "<fn>"
        return str(obj)

    def snapshot(self):
        with self.cond:
            return {
                "seq": self.seq,
                "windows": [self._serialize(self.nodes[w]) for w in self.win_order
                            if w in self.nodes],
                "dialog": self._jsonable(self.pending),
                "hotkeys": sorted(self.hotkeys.keys()),
                "error": (self.last_error[:500] if isinstance(self.last_error, str)
                          else self.last_error),
            }

    # -- lifecycle protocol (called from gui.py) ------------------------------
    def create(self, kind, wid, parent_id=None):
        with self.cond:
            self.register(kind, wid, parent_id)
            self.bump()
        return W(self, wid)

    def add(self, parent_id, child_id):
        parent_id, child_id = self._pid(parent_id), self._pid(child_id)
        def do():
            pn = self.nodes.get(parent_id)
            cn = self.nodes.get(child_id)
            if pn is None or cn is None:
                return
            old = cn["parent"]
            if old and old in self.nodes and child_id in self.nodes[old]["children"]:
                self.nodes[old]["children"].remove(child_id)
            if child_id not in pn["children"]:
                pn["children"].append(child_id)
            cn["parent"] = parent_id
        self.with_cond(do)

    def set(self, wid, prop, value):
        node = self.nodes.get(self._pid(wid))
        if node is None:
            return
        def do():
            self.set_prop(node, str(prop).upper(), value)
        self.with_cond(do)

    def on(self, wid, event, callback):
        self.handlers[(self._pid(wid), str(event).upper())] = callback

    def show(self, wid):
        def do():
            n = self.nodes.get(self._pid(wid))
            if n:
                n["visible"] = True
        self.with_cond(do)

    def close(self, wid):
        with self.cond:
            self.close_window(self._pid(wid))

    def run(self):
        if not self.block_run:
            return
        self.wait_quit()

    def focus(self, wid):
        self.method(self._pid(wid), "WIDGET_FOCUS", (), {})

    def hotkey(self, combo, callback):
        self.hotkeys[str(combo).upper()] = callback

    def await_ms(self, ms):
        time.sleep(max(0, int(ms)) / 1000.0)

    # -- dialogs --------------------------------------------------------------
    def dialog(self, spec):
        with self.cond:
            self.dialog_result = None
            self.dialog_done = False
            self.pending = spec
            self.bump()
            try:
                while not self.dialog_done and not self.quit:
                    self.cond.wait(0.5)
            finally:
                val = self.dialog_result
                self.pending = None
                self.dialog_result = None
                self.dialog_done = False
                self.bump()
        return val

    def resolve_dialog(self, value):
        with self.cond:
            self.dialog_result = value
            self.dialog_done = True
            self.bump()

    # dialog protocol methods (called from gui.py delegates)
    def dlg_msg(self, text, title, error=False):
        self.dialog({"type": "error" if error else "msg",
                     "title": title or ("Error" if error else "Message"),
                     "message": "" if text is None else str(text)})

    def dlg_confirm(self, text, title, buttons):
        return self.dialog({"type": "confirm", "title": title or "Question",
                            "message": "" if text is None else str(text),
                            "buttons": buttons})

    def dlg_prompt(self, message, title, value="", multiline=False,
                   password=False):
        return self.dialog({"type": "prompt", "title": title or "Input",
                            "message": "" if message is None else str(message),
                            "value": "" if value is None else str(value),
                            "multiline": multiline, "password": password})

    def dlg_choice(self, text, title, choices):
        v = self.dialog({"type": "choice", "title": title or "Choose",
                         "message": "" if text is None else str(text),
                         "items": [str(c) for c in (choices or [])],
                         "value": 0})
        return v

    def dlg_number(self, text, title, default, min_val, max_val):
        v = self.dialog({"type": "number", "title": title or "Number",
                         "message": "" if text is None else str(text),
                         "value": str(default),
                         "min": min_val, "max": max_val})
        try:
            n = float(v)
            n = int(n) if float(n).is_integer() else n
        except (TypeError, ValueError):
            return default
        if min_val is not None and n < min_val:
            return min_val
        if max_val is not None and n > max_val:
            return max_val
        return n

    def dlg_font(self, title, default):
        v = self.dialog({"type": "font", "title": title or "Font",
                         "message": "",
                         "value": "Consolas,12" if not default else str(default)})
        if isinstance(v, dict):
            try:
                sz = int(v.get("size", 12))
            except (TypeError, ValueError):
                sz = 12
            return {"name": str(v.get("name", "Consolas")), "size": sz,
                    "bold": bool(v.get("bold")), "italic": bool(v.get("italic")),
                    "underline": bool(v.get("underline"))}
        if not v or "," not in str(v):
            return None
        name, size = str(v).rsplit(",", 1)
        try:
            sz = int(size.strip())
        except ValueError:
            return None
        return {"name": name.strip(), "size": sz, "bold": False,
                "italic": False, "underline": False}

    def dlg_color(self, title, default="#ffffff"):
        v = self.dialog({"type": "color", "title": title or "Colour",
                         "message": "",
                         "value": str(default or "#ffffff")})
        if isinstance(v, str) and re.match(r"^#[0-9a-fA-F]{6}$", v.strip()):
            return v.strip().lower()
        return None

    def dlg_file(self, mode="open", title="File", path=""):
        v = self.dialog({"type": "file", "mode": str(mode),
                         "title": title or "File", "message": "",
                         "value": str(path or "")})
        if isinstance(v, str) and v.strip():
            return v
        return None

    def dlg_date(self, title, value=""):
        v = self.dialog({"type": "date", "title": title or "Date",
                         "message": "", "value": str(value or "")})
        if isinstance(v, str) and v.strip():
            return v
        return None

    # -- events (cond held) ---------------------------------------------------
    def run_event(self, wid, event, payload):
        payload = payload or {}
        event = str(event).upper()
        node = self.nodes.get(wid)
        if event == "CHANGE":
            if node is not None and node["kind"] == "NOTEBOOK":
                if "index" in payload:
                    node["props"]["selected"] = int(payload["index"])
                    self.with_cond()
                cb = self.handlers.get((wid, "CHANGE"))
                if cb is not None:
                    try:
                        idx = int(payload.get("index", 0))
                        params = getattr(cb, "params", None)
                        if params is not None and len(params) >= 1:
                            cb(idx)
                        else:
                            cb()
                    except Exception as e:
                        self._fail(e)
                return {"ok": True}
            if node is not None:
                if "text" in payload:
                    node["text"] = payload["text"]
                if "value" in payload and node["kind"] in (
                        "SPINBOX", "SLIDER", "PROGRESS", "CALENDAR",
                        "DATEPICKER", "TIMEPICKER"):
                    node["props"]["VALUE"] = payload["value"]
                node["sel"] = payload.get("sel") or node["sel"]
            cb = self.handlers.get((wid, "CHANGE"))
            if cb is None:
                return {"ok": True}
            try:
                cb(payload.get("text", ""))
            except Exception as e:
                self._fail(e)
            return {"ok": True}
        if event == "CURSOR":
            if node is not None:
                node["sel"] = payload.get("sel") or node["sel"]
            cb = self.handlers.get((wid, "CURSOR"))
            if cb is None:
                return {"ok": True}
            args = payload.get("args") or [1, 1]
            try:
                cb(*args)
            except Exception as e:
                self._fail(e)
            return {"ok": True}
        if event == "CLICK" and node is not None and node["kind"] in ("CHECKBOX", "RADIO"):
            if "checked" in payload:
                with self.cond:
                    node["checked"] = bool(payload["checked"])
                    if node["kind"] == "RADIO" and node["checked"]:
                        grp = node["props"].get("GROUP")
                        if grp:
                            for n2 in self.nodes.values():
                                if (n2 is not node and n2.get("kind") == "RADIO"
                                        and n2.get("props", {}).get("GROUP") == grp
                                        and n2.get("checked")):
                                    n2["checked"] = False
                    self.bump()
        if event == "SELECT" and node is not None and "sel" in payload:
            node["sel"] = payload["sel"] or node["sel"]
        if event == "HOTKEY":
            cb = self.hotkeys.get(str(payload.get("combo", "")).upper())
            if cb is None:
                return {"ok": True, "handled": False}
            try:
                cb()
            except Exception as e:
                self._fail(e)
            return {"ok": True, "handled": True}
        if event == "ROUTELINK":
            url = str(payload.get("url") or "")
            scheme = url.split(":", 1)[0].lower()
            topic = url.split(":", 1)[1] if ":" in url else ""
            if topic.startswith("//"):
                topic = topic[2:]
            routes = getattr(self, "routes", {})
            cb = routes.get((wid, scheme)) or routes.get((wid, scheme + "://"))
            if cb is None:
                return {"ok": True, "handled": False}
            try:
                cb(topic)
            except Exception as e:
                self._fail(e)
            return {"ok": True, "handled": True}

        if event == "TABCLOSE" and node is not None and node["kind"] == "NOTEBOOK":
            cb = self.handlers.get((wid, "TABCLOSE"))
            if cb is None:
                # default: just remove the page
                pages = [self.nodes[c] for c in node["children"]]
                idx = int(payload.get("index", -1))
                if 0 <= idx < len(pages):
                    self.destroy(pages[idx]["id"])
                    self.bump()
                return {"ok": True}
            try:
                idx = int(payload.get("index", -1))
                params = getattr(cb, "params", None)
                if params and len(params) >= 1:
                    cb(idx)
                else:
                    cb()
            except Exception as e:
                self._fail(e)
            return {"ok": True}

        if event == "MENUITEM":
            items = (node or {}).get("props", {}).get("items", [])
            label = payload.get("label")
            cb = None
            for it in items:
                if it and it[0] == label:
                    cb = it[1]
                    break
            if cb is None:
                return {"ok": True, "veto": False}
            try:
                cb()
            except Exception as e:
                self._fail(e)
            return {"ok": True, "veto": False}

        cb = self.handlers.get((wid, event))
        if cb is None:
            if event == "CLOSE":
                self.close_window(wid)
                return {"ok": True, "veto": False}
            return {"ok": True, "veto": False}
        result = None
        try:
            if isinstance(cb, tuple) and len(cb) == 2 and cb[0] == "bind":
                result = cb[1](W(self, wid), payload)
            else:
                result = cb()
        except Exception as e:
            self._fail(e)
        if event == "CLOSE":
            veto = (result is False)
            if not veto:
                self.close_window(wid)
            return {"ok": True, "veto": veto}
        return {"ok": True}

    def _fail(self, e):
        import traceback
        traceback.print_exc()
        msg = "%s: %s" % (type(e).__name__, e)
        self.last_error = msg[:500]

    def close_window(self, wid):
        node = self.nodes.get(wid)
        if node is not None:
            node["visible"] = False
        if not any(self.nodes[w]["visible"] for w in self.win_order):
            self.quit = True
        self.bump()

    def destroy(self, wid):
        """Remove a node (and its subtree) from the tree."""
        node = self.nodes.pop(wid, None)
        if node is None:
            return
        def rec(nid):
            n = self.nodes.pop(nid, None)
            if n is None:
                return
            for c in list(n["children"]):
                rec(c)
        for c in list(node["children"]):
            rec(c)
        parent = node["parent"]
        if parent and parent in self.nodes:
            ch = self.nodes[parent]["children"]
            if wid in ch:
                ch.remove(wid)
        if wid in self.win_order:
            self.win_order.remove(wid)
        for key in [k for k in self.handlers if k[0] == wid]:
            del self.handlers[key]
        self.bump()

    def wait_quit(self, timeout=3600.0):
        deadline = time.time() + timeout
        with self.cond:
            while not self.quit and time.time() < deadline:
                self.cond.wait(0.5)

    # -- editor ops (cond held) ----------------------------------------------
    def push_undo(self, wid, text):
        stack = self.undo.setdefault(wid, [])
        stack.append(text)
        if len(stack) > 100:
            stack.pop(0)

    def set_text(self, node, text):
        self.push_undo(node["id"], node["text"])
        node["text"] = text
        node["text_rev"] += 1
        self.bump()

    def splice(self, node, start, end, repl):
        text = node["text"]
        start = max(0, min(int(start), len(text)))
        end = max(start, min(int(end), len(text)))
        self.push_undo(node["id"], text)
        node["text"] = text[:start] + repl + text[end:]
        node["text_rev"] += 1
        self.bump()
        return start

    # -- properties -----------------------------------------------------------
    def set_prop(self, node, up, value):
        kind = node["kind"]
        if up == "TEXT":
            node["text"] = "" if value is None else str(value)
        elif up == "VALUE" and kind in ("EDITOR", "TEXTAREA", "ENTRY"):
            self.set_text(node, "" if value is None else str(value))
        elif up == "VALUE" and kind in ("SPINBOX", "SLIDER", "PROGRESS",
                                        "CALENDAR", "DATEPICKER", "TIMEPICKER"):
            node["props"]["VALUE"] = value
        elif up in ("VALUE", "CHECKED"):
            node["checked"] = bool(value)
        elif up == "TITLE":
            node["props"]["TITLE"] = "" if value is None else str(value)
        elif up == "ITEMS":
            if kind == "MENU":
                items = []
                for spec in (value or []):
                    try:
                        label = spec[0]
                        cb = spec[1] if len(spec) > 1 else None
                        accel = spec[2] if len(spec) > 2 else None
                    except (TypeError, IndexError):
                        label, cb, accel = str(spec), None, None
                    items.append([str(label), cb, accel])
                    if accel:
                        self.hotkeys[str(accel).upper()] = cb
                node["props"]["items"] = items
            else:
                node["props"]["items"] = [str(x) for x in (value or [])]
        elif up == "ICON":
            node["props"]["ICON"] = str(value)
        elif up == "PLACEHOLDER":
            node["props"]["PLACEHOLDER"] = str(value)
        elif up == "SEL" and kind in ("LISTBOX", "COMBOBOX", "CHOICE"):
            try:
                idx = int(value)
            except (TypeError, ValueError):
                idx = -1
            node["sel"] = [idx] if idx >= 0 else []
        elif up == "PATH" and kind == "FILETREE":
            node["props"]["PATH"] = str(value)
            try:
                import os as _os
                p = str(value)
                node["props"]["_entries"] = sorted(
                    (e + ("/" if _os.path.isdir(_os.path.join(p, e)) else ""))
                    for e in _os.listdir(p))[:200]
            except OSError:
                node["props"]["_entries"] = []
        elif up in ("WIDTH", "HEIGHT", "PADDING", "SPACING", "ROWS"):
            try:
                node["props"][up] = int(value)
            except (TypeError, ValueError):
                node["props"][up] = value
        elif up in ("CENTER", "AUTOFIT", "RESIZABLE", "WRAP", "DISABLED"):
            node["props"][up] = bool(value)
        else:
            node["props"][up] = value

    # -- handle methods -------------------------------------------------------
    def method(self, wid, up, args, kwargs):
        with self.cond:
            return self._method_locked(wid, up, args, kwargs)

    def _method_locked(self, wid, up, args, kwargs):
        node = self.nodes.get(wid)
        if node is None:
            return None
        kind = node["kind"]
        a = list(args)

        def arg(i, d=None):
            return a[i] if len(a) > i else d

        # ---- editor / textarea ----
        if kind in ("EDITOR", "TEXTAREA"):
            if up == "GET_TEXT":
                return node["text"]
            if up == "SET_TEXT":
                self.set_text(node, str(arg(0, "")))
                return None
            if up == "UNDO":
                stack = self.undo.get(wid)
                if stack:
                    node["text"] = stack.pop()
                    node["text_rev"] += 1
                    self.bump()
                return None
            if up == "CUT":
                s, e = node["sel"]
                self.clipboard = node["text"][s:e]
                start = self.splice(node, s, e, "")
                node["sel"] = [start, start]
                return None
            if up == "COPY":
                s, e = node["sel"]
                self.clipboard = node["text"][s:e]
                return None
            if up == "PASTE":
                s, e = node["sel"]
                start = self.splice(node, s, e, self.clipboard)
                node["sel"] = [start, start + len(self.clipboard)]
                return None
            if up == "SELECT_ALL":
                node["sel"] = [0, len(node["text"])]
                node["sel_cmd"] = [0, len(node["text"])]
                node["focus_cmd"] = True
                self.bump()
                return None
            if up == "SELECT_POS":
                pos, ln = int(arg(0, 0)), int(arg(1, 0))
                node["sel"] = [pos, pos + ln]
                node["sel_cmd"] = [pos, pos + ln]
                node["focus_cmd"] = True
                self.bump()
                return None
            if up in ("GET_SEL_RANGE", "GET_SELECTION"):
                return list(node["sel"])
            if up in ("GET_INSERT_POS", "GET_INSERTION_POINT"):
                return node["sel"][0]
            if up == "INSERT_TEXT":
                pos = int(arg(0, 0))
                ins = str(arg(1, ""))
                start = self.splice(node, pos, pos, ins)
                node["sel"] = [start + len(ins), start + len(ins)]
                return None
            if up in ("CLEAR_SELECTION", "DELETE_SELECTION"):
                s, e = node["sel"]
                if e > s:
                    start = self.splice(node, s, e, "")
                    node["sel"] = [start, start]
                return None
            if up == "DELETE":
                return self._method_locked(wid, "CLEAR_SELECTION", [], {})
            if up == "MARK_ALL":
                needle = str(arg(0, ""))
                if not needle:
                    return 0
                cs = bool(arg(1, True))
                hay = node["text"] if cs else node["text"].lower()
                nee = needle if cs else needle.lower()
                count, i = 0, hay.find(nee)
                while i != -1:
                    count += 1
                    i = hay.find(nee, i + len(nee))
                node["props"]["marks"] = needle
                self.bump()
                return count
            if up == "REPLACE_ALL":
                needle, repl, cs = str(arg(0, "")), str(arg(1, "")), bool(arg(2, True))
                if not needle:
                    return 0
                text = node["text"]
                if cs:
                    count = text.count(needle)
                    if count:
                        self.set_text(node, text.replace(needle, repl))
                else:
                    low, nee = text.lower(), needle.lower()
                    count, i, out = low.count(nee), 0, []
                    while True:
                        j = low.find(nee, i)
                        if j < 0:
                            break
                        out += [text[i:j], repl]
                        i = j + len(needle)
                    out.append(text[i:])
                    if count:
                        self.set_text(node, "".join(out))
                return count
            if up == "REPLACE_SELECTION":
                repl = str(arg(0, ""))
                s, e = node["sel"]
                start = self.splice(node, s, e, repl)
                node["sel"] = [start + len(repl), start + len(repl)]
                return None
            if up == "SET_FONT":
                node["props"]["FONT"] = [str(arg(0, "Consolas")), int(arg(1, 12))]
                self.bump()
                return None
            if up == "SET_WRAP":
                node["props"]["WRAP"] = bool(arg(0, True))
                self.bump()
                return None
            if up in ("SET_LANGUAGE", "SET_LINE_NUMBERS", "SET_FOLDING",
                      "SET_INDENTATION_GUIDES"):
                if up == "SET_LANGUAGE":
                    node["props"]["LANGUAGE"] = str(arg(0, "none") or "none")
                    self.bump()
                elif up == "SET_LINE_NUMBERS":
                    node["props"]["LINE_NUMBERS"] = bool(arg(0, True))
                    self.bump()
                return None
            if up == "SET_READ_ONLY":
                node["props"]["READONLY"] = bool(arg(0, True))
                self.bump()
                return None
            if up == "GOTO_LINE":
                ln = int(arg(0, 1))
                pos = sum(len(l) + 1 for l in node["text"].split("\n")[:ln - 1])
                return self._method_locked(wid, "SELECT_POS", [pos, 0], {})

        # ---- entry ----
        if kind == "ENTRY" and up in ("SET_TEXT", "SET_VALUE"):
            node["text"] = str(arg(0, ""))
            node["text_rev"] += 1
            self.bump()
            return None

        # ---- menus ----
        if kind == "MENU" and up == "ADD_SEPARATOR":
            node["props"].setdefault("items", []).append(["-", None, None])
            self.bump()
            return None
        if kind == "MENU" and up in ("ITEM_DISABLE", "ITEM_ENABLE"):
            items = node["props"].get("items") or []
            idx = int(arg(0, -1))
            if 0 <= idx < len(items) and isinstance(items[idx], list):
                while len(items[idx]) < 4:
                    items[idx].append(False)
                items[idx][3] = (up == "ITEM_DISABLE")
            self.bump()
            return None
        if kind == "MENU" and up in ("ITEM_REMOVE", "REMOVE"):
            items = node["props"].get("items") or []
            idx = int(arg(0, -1))
            if 0 <= idx < len(items):
                items.pop(idx)
            self.bump()
            return None
        if kind == "MENU" and up == "CLEAR":
            node["props"]["items"] = []
            self.bump()
            return None
        if kind == "MENU" and up in ("ADD", "MENU_ADD"):
            node["props"].setdefault("items", []).append(
                [str(arg(0, "")), arg(1), arg(2)])
            if arg(2):
                self.hotkeys[str(arg(2)).upper()] = arg(1)
            self.bump()
            return None
        if kind == "MENUBAR" and up in ("ADD", "MENUBAR_ADD"):
            self.add(self._pid(arg(1)) if len(a) > 1 else None, node["id"])
            return None

        # ---- notebook (tabs) ----
        if kind == "NOTEBOOK":
            pages = [self.nodes[c] for c in node["children"] if c in self.nodes]
            if up == "ADD_EDITOR":
                title = str(arg(0, "page"))
                pid = node["id"] + "_page%d" % len(pages)
                eid = node["id"] + "_ed%d" % len(pages)
                with self.cond:
                    self.register("PAGE", pid, node["id"])
                    self.nodes[pid]["text"] = title
                    self.register("EDITOR", eid, pid)
                    self.bump()
                return W(self, eid)
            if up == "ADD":
                title = str(arg(0, "page"))
                pid = node["id"] + "_page%d" % len(pages)
                with self.cond:
                    self.register("PAGE", pid, node["id"])
                    self.nodes[pid]["text"] = title
                    self.bump()
                return W(self, pid)
            if up == "SELECT" or up == "TABS_SELECT":
                idx = int(arg(0, 0))
                def do():
                    node["props"]["selected"] = idx
                self.with_cond(do)
                return None
            if up == "SELECTED" or up == "TABS_SELECTED":
                return int(node["props"].get("selected", 0))
            if up == "COUNT" or up == "TABS_COUNT":
                return len(pages)
            if up == "REMOVE" or up == "TABS_REMOVE":
                idx = int(arg(0, 0))
                if 0 <= idx < len(pages):
                    self.destroy(pages[idx]["id"])
                return None
            if up == "SET_TITLE" or up == "TABS_SET_TITLE":
                idx = int(arg(0, 0))
                if 0 <= idx < len(pages):
                    def do():
                        pages[idx]["text"] = str(arg(1, ""))
                    self.with_cond(do)
                return None

        # ---- webview ----
        if kind == "WEBVIEW":
            if up == "LOAD_HTML":
                def do():
                    node["props"]["html"] = str(arg(0, ""))
                    node["props"].pop("url", None)
                self.with_cond(do)
                return None
            if up == "LOAD_URL":
                def do():
                    node["props"]["url"] = str(arg(0, ""))
                    node["props"].pop("html", None)
                self.with_cond(do)
                return None
            if up == "GET_URL":
                return node["props"].get("url", "")
            if up == "ROUTE_SCHEME":
                scheme = str(arg(0, "")).replace("://", "").rstrip(":/")
                if scheme and callable(arg(1)):
                    if not hasattr(self, "routes"):
                        self.routes = {}
                    self.routes[(wid, scheme.lower())] = arg(1)
                return True
            if up in ("RELOAD", "STOP", "BACK", "FORWARD", "PRINT", "FIND",
                      "SET_USER_AGENT", "SET_EDITABLE", "CLEAR_CACHE",
                      "CLEAR_HISTORY"):
                return None
            if up == "SET_ZOOM":
                node["props"]["zoom"] = float(arg(0, 1.0))
                return None
            if up == "GET_ZOOM":
                return float(node["props"].get("zoom", 1.0))
            if up in ("CAN_GO_BACK", "CAN_GO_FORWARD"):
                return False
            if up == "RUN_SCRIPT":
                return ""

        # ---- editor marks / caret ----
        if kind in ("EDITOR", "TEXTAREA"):
            if up == "SET_BOOKMARK":
                node["props"].setdefault("bookmarks", set()).add(int(arg(0, 0)))
                self.bump()
                return None
            if up in ("CLEAR_BOOKMARKS", "CLEAR_MARKS"):
                node["props"].pop("bookmarks", None)
                node["props"].pop("marks", None)
                self.bump()
                return None
            if up == "SET_CARET":
                val = arg(0, "LINE")
                node["props"]["CARET"] = str(val) if not str(val).lstrip("-").isdigit() else int(val)
                self.bump()
                return None
            if up == "SET_CURRENT_LINE":
                ln = int(arg(0, 1))
                pos = sum(len(l) + 1 for l in node["text"].split("\n")[:ln - 1])
                node["sel"] = [pos, pos]
                node["sel_cmd"] = [pos, pos]
                node["focus_cmd"] = True
                self.bump()
                return None

        # ---- canvas drawing ----
        if kind == "CANVAS":
            if up == "CLEAR":
                def do():
                    node["props"]["draw"] = []
                self.with_cond(do)
                return None
            if up in ("RECT", "CIRCLE", "LINE", "TEXT", "POINT"):
                cmd = {"op": up.lower()}
                for i, key in enumerate(("x", "y", "w", "h", "x2", "y2")):
                    if len(a) > i:
                        cmd[key] = a[i]
                if up == "CIRCLE" and len(a) >= 3:
                    cmd["r"] = a[2]
                if up == "TEXT" and len(a) >= 3:
                    cmd["text"] = str(a[2])
                fill = kwargs.get("fill") or kwargs.get("colour") or kwargs.get("color")
                outline = kwargs.get("outline") or kwargs.get("pen")
                if fill:
                    cmd["fill"] = str(fill)
                if outline:
                    cmd["outline"] = str(outline)
                def do():
                    node["props"].setdefault("draw", []).append(cmd)
                self.with_cond(do)
                return None

        # ---- table ----
        if kind == "TABLE":
            if up == "APPEND":
                def do():
                    node["props"].setdefault("ROWS", []).append(
                        [str(c) for c in (arg(0) or [])])
                self.with_cond(do)
                return None
            if up == "CLEAR":
                def do():
                    node["props"]["ROWS"] = []
                self.with_cond(do)
                return None

        # ---- richtext (minimal styling ops) ----
        if kind == "RICHTEXT" and up in ("BOLD", "ITALIC", "UNDERLINE"):
            def do():
                node["props"].setdefault("styles", []).append(up.lower())
            self.with_cond(do)
            return None

        # ---- generic ----
        if up in ("SET_TEXT", "SET_LABEL", "LABEL_TEXT"):
            node["text"] = str(arg(0, ""))
            self.bump()
            return None
        if up in ("WIDGET_SHOW", "SHOW_WIDGET"):
            node["visible"] = True
            self.bump()
            return None
        if up in ("WIDGET_HIDE", "HIDE_WIDGET"):
            node["visible"] = False
            self.bump()
            return None
        if up in ("WIDGET_FOCUS", "SET_FOCUS"):
            node["focus_cmd"] = True
            self.bump()
            return None
        if up == "WIDGET_DISABLE":
            node["props"]["DISABLED"] = True
            self.bump()
            return None
        if up == "WIDGET_ENABLE":
            node["props"]["DISABLED"] = False
            self.bump()
            return None
        if up == "WIDGET_TOOLTIP":
            node["props"]["TOOLTIP"] = str(arg(0, ""))
            self.bump()
            return None
        if up == "WINDOW_CLOSE":
            self.close_window(wid)
            return None
        if up == "WINDOW_CENTER":
            return None
        if up == "WINDOW_TITLE":
            node["props"]["TITLE"] = str(arg(0, ""))
            self.bump()
            return None
        if up == "STATUSBAR_SET_TEXT" or (kind == "STATUS_BAR" and up == "SET_TEXT"):
            node["text"] = str(arg(0, ""))
            self.bump()
            return None
        if up == "ON_CHANGE":
            self.handlers[(wid, "CHANGE")] = arg(0)
            return None
        if up == "ON_CURSOR":
            self.handlers[(wid, "CURSOR")] = arg(0)
            return None
        if up == "ON_CLICK":
            self.handlers[(wid, "CLICK")] = arg(0)
            return None
        if up in ("ON_TAB_CLOSE", "ONTABCLOSE"):
            self.handlers[(wid, "TABCLOSE")] = arg(0)
            return None
        raise NotImplementedError(
            "web backend: .%s() on %s is not supported yet" % (up, kind))


# ----------------------------------------------------------------------------
# Handle

class W:
    """Handle for a web-backed widget: property attributes + any method name."""

    def __init__(self, be, wid):
        object.__setattr__(self, "_be", be)
        object.__setattr__(self, "_wid", wid)

    @property
    def _node(self):
        return self._be.node(self._wid)

    def __getattr__(self, name):
        be = object.__getattribute__(self, "_be")
        wid = object.__getattribute__(self, "_wid")
        node = be.node(wid)
        if node is None:
            raise RuntimeError("widget destroyed: %r" % (wid,))
        up = _attr_upper(name)
        if up == "VALUE":
            if node["kind"] in ("EDITOR", "TEXTAREA", "ENTRY"):
                return node["text"]
            if node["kind"] == "SEARCH":
                return node["text"]
            if node["kind"] in ("COMBOBOX", "CHOICE", "LISTBOX"):
                items = node["props"].get("items") or []
                sel = node["sel"] or []
                if items and sel:
                    idx = sel[0]
                    if isinstance(idx, int) and 0 <= idx < len(items):
                        return items[idx]
                return ""
            return node["props"].get("VALUE")
        if up == "SELECTION":
            sel = node["sel"] or []
            items = node["props"].get("items") or []
            if items and sel:
                idx = sel[0]
                if isinstance(idx, int) and 0 <= idx < len(items):
                    return items[idx]
            return ""
        if up == "SEL" and node["kind"] in ("LISTBOX", "COMBOBOX", "CHOICE"):
            sel = node["sel"] or []
            return sel[0] if sel else -1
        if up == "SELECTIONS":
            items = node["props"].get("items") or []
            return [items[i] for i in (node["sel"] or [])
                    if isinstance(i, int) and 0 <= i < len(items)]
        if up == "ITEM_COUNT":
            rows = node["props"].get("ROWS") or node["props"].get("items") or []
            return len(rows)
        if up == "TEXT" and node["kind"] != "CANVAS":
            return node["text"]
        if up == "TITLE":
            return node["props"].get("TITLE", "")
        if up == "CHECKED":
            return bool(node["checked"])
        if up == "ITEMS":
            items = node["props"].get("items") or []
            if items and isinstance(items[0], (list, tuple)):
                return [it[0] for it in items]
            if node["kind"] == "FILETREE":
                return list(node["props"].get("_entries") or [])
            return list(items)
        api_fn = WEB_API.get(name)
        if api_fn is not None:
            return lambda *a, **k: api_fn(be, self, *a, **k)
        return lambda *a, **k: be.method(wid, up, a, k)

    def __setattr__(self, name, value):
        if name.startswith("_"):
            object.__setattr__(self, name, value)
            return
        self._be.set(self._wid, name, value)

    def __repr__(self):
        return "<web handle %r>" % (self._wid,)


# ----------------------------------------------------------------------------
# Shell page (HTML + CSS + JS renderer)

SHELL_HTML = """<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>PyBASIC</title>
<style>
:root { --bg:#1e1e1e; --fg:#d4d4d4; --panel:#252526; --line:#3a3a3a;
        --accent:#4477aa; --btn:#2d2d30; }
* { box-sizing: border-box; }
body { margin:0; background:#111; color:var(--fg);
       overflow-x:hidden;
       font: 13px/1.4 "Segoe UI",system-ui,sans-serif; }
.win { position:absolute; background:var(--panel); border:1px solid var(--line);
       border-radius:6px; box-shadow:0 8px 30px rgba(0,0,0,.5);
       display:flex; flex-direction:column;
       overflow-x:hidden; overflow-y:auto;
       resize: horizontal; isolation:isolate; }
.win::-webkit-scrollbar { width: 11px; }
.win::-webkit-scrollbar-track { background: transparent; }
.win::-webkit-scrollbar-thumb { background: rgba(128,128,128,.45); border-radius: 6px;
       border: 2px solid transparent; background-clip: content-box; }
.win::-webkit-scrollbar-thumb:hover { background-color: rgba(160,160,160,.65); }
.win.hidden { display:none; }
.titlebar { background:#333; padding:4px 8px; font-weight:600;
            display:flex; justify-content:space-between; }
.titlebar .x { cursor:pointer; padding:0 6px; }
      .titlebar .x.inert, .titlebar .x.inert:hover { cursor: default; background: transparent; opacity: .45; }
.titlebar .x:hover { background:#c44; }
.wbody { flex:1; display:flex; flex-direction:column; }
.vbox { display:flex; flex-direction:column; flex:1; min-height:0; }
.hbox { display:flex; flex-direction:row; align-items:center; }
button.pbtn { background:var(--btn); color:var(--fg); border:1px solid var(--line);
      border-radius:4px; padding:4px 10px; cursor:pointer; }
button.pbtn:hover { background:#3e3e42; }
button.pbtn:disabled { opacity:.5; cursor:default; }
input.pe, textarea.pta, select.pe { background:#1b1b1b; color:var(--fg);
      border:1px solid var(--line); border-radius:4px; padding:4px 6px;
      font: 13px "Segoe UI", sans-serif; }
textarea.pta { flex:1; width:100%; font-family:Consolas,monospace; resize:none;
      font-size:14px; }
.pta, .q-field__native { font-size:14px; }
.pmonaco-host { flex:1 1 auto; width:100%; min-height:260px; position:relative;
      border:1px solid var(--line); }
.pmonaco-host textarea.pmonaco-fallback { position:absolute; inset:0; }
.pmonaco-host .monaco-fallback { position:absolute; inset:0; }
.lbl { padding:2px; }
.menubar { display:flex; background:var(--panel); border-bottom:1px solid var(--line); }
.menu { position:relative; }
.menu .mt { padding:4px 10px; cursor:default; }
.menu .mt:hover, .menu.open .mt { background:var(--accent); }
.dropdown { display:none; position:absolute; top:100%; left:0; background:var(--panel);
            color:var(--fg); border:1px solid var(--line); border-radius:4px; z-index:50;
            min-width:180px; box-shadow:0 6px 18px rgba(0,0,0,.5); }
.menu.open .dropdown { display:block; }
.dropdown .itm { padding:5px 14px; cursor:pointer; white-space:nowrap; }
.dropdown .itm:hover { background:var(--accent); }
.dropdown .sep { border-top:1px solid var(--line); margin:2px 6px; }
.toolbar { display:flex; gap:4px; padding:4px; background:var(--panel);
           border-bottom:1px solid var(--line); flex-wrap:wrap; }
.toolbar .tsep { width:1px; background:var(--line); margin:2px 4px; }
.psplit { flex:1 1 auto; }
.tbtn { background:var(--btn); color:inherit; border:1px solid var(--line);
        border-radius:4px; padding:3px 10px; cursor:pointer; font:inherit; }
.tbtn:hover { filter:brightness(1.25); }
.statusbar { background:var(--panel); border-top:1px solid var(--line);
             padding:3px 8px; font-size:12px; color:#9a9a9a; }
.spacer { flex:1; }
.sep { border-top:1px solid var(--line); margin:4px 0; }
.plb { background:var(--panel); color:inherit; border:1px solid var(--line);
  padding:3px; min-width:140px; }
.ptable table { border-collapse:collapse; }
.ptable th, .ptable td { border:1px solid var(--line); padding:2px 8px;
  font-size:12px; }
.ptable tr { cursor:default; }
.ptable tr:hover { background:var(--hover, #2a2a2a); }
.ptree-row { padding:2px 4px; cursor:pointer; white-space:pre; }
.ptree-row:hover { background:var(--hover, #2a2a2a); }
.plink { color:#6cb2ff; text-decoration:underline; cursor:pointer; }
.prich { padding:4px; }
.pprogress { background:var(--panel); border:1px solid var(--line);
  height:12px; width:180px; }
.pprogress .pbar { background:var(--accent); height:100%; }

/* ---- calendar / date / time ---- */
.pcal { background:var(--panel); border:1px solid var(--line); border-radius:6px;
  padding:6px; user-select:none; width:fit-content; }
.pcal-head { display:flex; align-items:center; justify-content:space-between;
  margin-bottom:4px; }
.pcal-label { font-weight:600; }
.pcal-nav { cursor:pointer; padding:2px 8px; border-radius:4px; }
.pcal-nav:hover { background:var(--hover, #2a2a2a); }
.pcal-grid { display:grid; grid-template-columns:28px repeat(6, 28px);
  gap:1px; }
.pcal-dow { font-size:10px; color:#888; text-align:center; font-weight:600; }
.pcal-day { text-align:center; padding:4px 0; cursor:pointer; border-radius:4px;
  font-size:12px; }
.pcal-day:hover { background:var(--hover, #2a2a2a); }
.pcal-day.pcal-sel { background:var(--accent); color:#fff; font-weight:600; }
.pcal-empty { cursor:default; }
.pcal-wrap { display:inline-block; align-self:flex-start; }
.pdp { position:relative; display:inline-block; }
.pdp-btn { font-size:12px; }
.pdp-pop { position:absolute; top:100%; left:0; z-index:60; margin-top:4px;
  box-shadow:0 8px 24px rgba(0,0,0,.5); }
.ptp select.pe { width:64px; margin-right:4px; }

/* ---- file browser dialog ---- */
.pfile { display:flex; flex-direction:column; gap:4px; }
.pfile-path { font:11px monospace; background:var(--field); color:var(--fg);
  border:1px solid var(--line); border-radius:4px; padding:3px 6px;
  white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
.pfile-list { height:240px; overflow:auto; border:1px solid var(--line);
  border-radius:4px; }
.pfile-item { padding:3px 8px; cursor:pointer; white-space:nowrap;
  font-size:13px; }
.pfile-item:hover { background:var(--hover, #2a2a2a); }
.pfile-namerow { display:flex; gap:6px; }

/* ---- color / font dialogs ---- */
.pcolor { display:flex; flex-direction:column; gap:8px; align-items:flex-start; }
.pcolor input[type="color"] { width:56px; height:32px; padding:0;
  border:1px solid var(--line); border-radius:4px; background:none; }
.pcolor-presets { display:flex; gap:5px; }
.pswatch { width:20px; height:20px; border-radius:4px; cursor:pointer;
  display:inline-block; border:1px solid var(--line); }
.pfont { display:flex; flex-direction:column; gap:8px; }
.pfont-styles { display:flex; gap:14px; }
.pfont-preview { border:1px solid var(--line); border-radius:4px;
  padding:8px; min-height:40px; background:var(--field); }
.pchoice { display:flex; flex-direction:column; gap:4px; margin-bottom:8px; }
.dlg-ic { font-size:20px; margin-right:10px; }
.dlg .msg { display:flex; align-items:center; }

/* ---- named themes ---- */
.win.theme-win7 { border-radius:8px 8px 4px 4px; border:1px solid #7da2c4;
  box-shadow:0 8px 28px rgba(0,20,40,.45); }
.win.theme-win7 .titlebar { color:var(--title-fg);
  background:linear-gradient(180deg,#dceaf7 0%,#c1d9ee 6%,#a3c8e6 22%,#8db8dc 50%,#a9cce8 78%,#dceaf7 100%);
  border-bottom:1px solid #6d94bb; text-shadow:0 1px 0 rgba(255,255,255,.7); }
.win.theme-win7 .titlebar .x { border-radius:3px; }
.win.theme-win7 .titlebar .x:hover { background:#d3504c; color:#fff; }
.win.theme-win7 button.pbtn { background:linear-gradient(180deg,#f8f8f8,#e4e8ec);
  border:1px solid #adbbc4; color:#1a1a1a; border-radius:3px; }
.win.theme-win7 button.pbtn:hover { background:linear-gradient(180deg,#eaf4fd,#d3e9fb);
  border-color:#5f97d1; }
.win.theme-win7 input.pe, .win.theme-win7 textarea.pta,
.win.theme-win7 select.pe, .win.theme-win7 .plb {
  background:var(--field); color:#1a1a1a; border:1px solid #abadb3; }
.win.theme-win7 .menubar, .win.theme-win7 .toolbar,
.win.theme-win7 .statusbar { background:#f0f5fa; }

.win.theme-winxp { border-radius:9px 9px 4px 4px; border:1px solid #0831d9;
  box-shadow:0 8px 28px rgba(0,20,60,.5); }
.win.theme-winxp .titlebar { color:var(--title-fg); font-weight:bold;
  background:linear-gradient(180deg,#0058ee 0%,#3a81f3 8%,#2b6fe0 40%,#1050d8 88%,#003ecc 100%);
  border-bottom:1px solid #0831d9; }
.win.theme-winxp .titlebar .x { border-radius:3px; font-weight:bold; }
.win.theme-winxp .titlebar .x:hover { background:#e04343; color:#fff; }
.win.theme-winxp button.pbtn { background:linear-gradient(180deg,#fdfdfd,#e7e4d6);
  border:1px solid #7f9db9; color:#000; border-radius:3px; }
.win.theme-winxp button.pbtn:hover { background:linear-gradient(180deg,#fffdf3,#f4e8b8);
  border-color:#e0b84f; }
.win.theme-winxp input.pe, .win.theme-winxp textarea.pta,
.win.theme-winxp select.pe, .win.theme-winxp .plb {
  background:var(--field); color:#000; border:1px solid #7f9db9; }
.win.theme-winxp .menubar { background:#ece9d8; }
.win.theme-winxp .toolbar, .win.theme-winxp .statusbar { background:#dfe8f4; }
.win.theme-winxp .menu.open .mt { background:#316ac5; color:#fff; }

.win.theme-macos { border-radius:10px; border:1px solid #c8c8c8;
  box-shadow:0 12px 34px rgba(0,0,0,.4); }
.win.theme-macos .titlebar { color:var(--title-fg);
  background:linear-gradient(#ececec,#dcdcdc);
  border-bottom:1px solid #c0c0c4; justify-content:flex-start; }
.win.theme-macos .titlebar .tl-group { display:flex; align-items:center; gap:8px;
  margin-right:14px; }
.win.theme-macos .titlebar .tl-group + .tb-title { flex:1; text-align:center; }
.win.theme-macos .titlebar .tl { width:12px; height:12px; border-radius:50%;
  display:inline-block; cursor:pointer; margin-left:0;
  box-shadow:inset 0 0 2px rgba(0,0,0,.25); }
.win.theme-macos .titlebar .tl-close { background:#ff5f57; }
.win.theme-macos .titlebar .tl-min { background:#febc2e; }
.win.theme-macos .titlebar .tl-max { background:#28c840; }
.win.theme-macos button.pbtn { background:var(--btn); border:1px solid #d1d1d6;
  color:#1d1d1f; border-radius:6px; }
.win.theme-macos button.pbtn:hover { background:#f0f0f3; }
.win.theme-macos input.pe, .win.theme-macos textarea.pta,
.win.theme-macos select.pe, .win.theme-macos .plb {
  background:var(--field); color:#1d1d1f; border:1px solid #d1d1d6;
  border-radius:6px; }
.win.theme-macos .menubar, .win.theme-macos .toolbar {
  background:#f0eff4; }
.win.theme-macos .statusbar { background:#f0eff4; }
.win.theme-macos .menu.open .mt { background:var(--accent); color:#fff; }

/* body-level theme (dialogs follow the main window's theme) */
.win.theme-light .titlebar { color:var(--title-fg);
  background:linear-gradient(#f6f6f6,#e8e8e8); border-bottom:1px solid #c8c8c8; }
.win.theme-light button.pbtn { background:var(--btn); color:#1a1a1a;
  border:1px solid #c8c8c8; border-radius:4px; }
.win.theme-light input.pe, .win.theme-light textarea.pta,
.win.theme-light select.pe, .win.theme-light .plb {
  background:var(--field); color:#1a1a1a; border:1px solid #c8c8c8; }
body.theme-win7 .dlg input.pe, body.theme-winxp .dlg input.pe,
body.theme-macos .dlg input.pe, body.theme-light .dlg input.pe,
body.theme-win7 .dlg select.pe, body.theme-winxp .dlg select.pe,
body.theme-macos .dlg select.pe, body.theme-light .dlg select.pe,
body.theme-win7 .dlg textarea.pta, body.theme-winxp .dlg textarea.pta,
body.theme-macos .dlg textarea.pta, body.theme-light .dlg textarea.pta {
  background:#fff; color:#1a1a1a; border:1px solid #abadb3; }
body.theme-win7, body.theme-winxp, body.theme-macos { font-size:13px; }
body.theme-win7 .dlg, body.theme-winxp .dlg { background:#f0f0f0; color:#1a1a1a;
  border:1px solid #7da2c4; }
body.theme-macos .dlg { background:#f6f6f6; color:#1d1d1f;
  border:1px solid #c8c8c8; border-radius:10px; }
body.theme-win7 .dlg .tt, body.theme-winxp .dlg .tt { color:#17364e; }
.dlg .tt { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.dlg .tt .dlgmax { cursor: pointer; padding: 0 6px; border-radius: 4px; opacity: .7; }
.dlg .tt .dlgmax:hover { opacity: 1; background: var(--hover, #333); }
#dlgoverlay .dlg.maxed { width: 96vw; max-width: none; height: 92vh; display: flex; flex-direction: column; overflow: auto; }
#dlgoverlay .dlg.maxed .pfile-list { height: auto; flex: 1; min-height: 240px; }
.pbtn .tabx { margin-left: 7px; opacity: .55; padding: 0 2px; }
.pbtn .tabx:hover { opacity: 1; color: #e66; }
body.theme-macos .dlg .tt { color:#3a3a3a; }
body.theme-winxp .dlg .pbtn, body.theme-win7 .dlg .pbtn {
  background:linear-gradient(180deg,#f8f8f8,#e4e8ec); color:#1a1a1a;
  border:1px solid #adbbc4; }
body.theme-macos .dlg .pbtn { background:#fff; color:#1d1d1f;
  border:1px solid #d1d1d6; border-radius:6px; }
#dlgoverlay { position:fixed; inset:0; background:rgba(0,0,0,.45); z-index:100000;
              display:flex; align-items:center; justify-content:center; }
.dlg { background:var(--panel); border:1px solid var(--line); border-radius:8px;
       min-width:340px; max-width:560px; padding:14px 16px;
       box-shadow:0 12px 40px rgba(0,0,0,.6); }
.dlg .tt { font-weight:600; margin-bottom:8px; }
.dlg .msg { white-space:pre-wrap; margin-bottom:12px; }
.dlg .row { display:flex; gap:8px; justify-content:flex-end; margin-top:10px; }
.dlg input, .dlg select { width:100%; }
.dlg.err { border-color:#c44; }
</style>
<script src="/monaco/vs/loader.js"></script>
</head>
<body><div id="root"></div><div id="overlays"></div>
<script>
"use strict";
const ICONS = {new:"\\u{1F4C4}",open:"\\u{1F4C2}",save:"\\u{1F4BE}",find:"\\u{1F50D}",
 goto:"\\u27A1\\uFE0F",refresh:"\\u{1F504}",check:"\\u2705",run:"\\u25B6\\uFE0F",
 stop:"\\u23F9\\uFE0F",help:"\\u2753",undo:"\\u21A9\\uFE0F",redo:"\\u21AA\\uFE0F",
 back:"\\u2B05\\uFE0F",forward:"\\u27A1\\uFE0F",home:"\\u{1F3E0}",plus:"\\u2795",
 minus:"\\u2796",info:"\\u2139\\uFE0F",warning:"\\u26A0\\uFE0F",error:"\\u26D4\\uFE0F",
 print:"\\u{1F5A8}\\uFE0F",copy:"\\u{1F4CB}",cut:"\\u2702\\uFE0F",paste:"\\u{1F4CC}",
 up:"\\u2B06\\uFE0F",down:"\\u2B07\\uFE0F",left:"\\u2B05\\uFE0F",right:"\\u27A1\\uFE0F",
 exit:"\\u{1F6AA}",wrap:"\\u{1F501}"};

let seq = 0;
let docTheme = "winxp";    // default theme for windows without their own THEME
const est = {};            // id -> {rev, text, dirty} browser-side value cache

// Send any pending (debounced) text edits immediately, so a button click
// that reads .VALUE/.TEXT sees what the user typed (e.g. Save Notes).
function flushEdits(){
  const jobs = [];
  for (const wid in monacoPool){
    const entry = monacoPool[wid];
    const e = est[wid];
    if (!entry.ed || !e || !e.dirty) continue;
    e.dirty = false;
    e.text = entry.ed.getValue();
    const pos = entry.ed.getPosition();
    const off = entry.ed.getModel().getOffsetAt(pos);
    jobs.push(rpc({op:"event", wid: wid, event:"CHANGE",
      payload:{text: e.text, sel:[off, off]}}));
  }
  for (const wid in est){
    if (!est[wid].dirty) continue;
    est[wid].dirty = false;
    const elm = document.querySelector('[data-wid="'+wid+'"]');
    if (!elm || ("value" in elm) === false) continue;
    jobs.push(rpc({op:"event", wid: wid, event:"CHANGE",
      payload:{text: elm.value, sel:[elm.selectionStart || 0, elm.selectionEnd || 0]}}));
  }
  return Promise.all(jobs);
}
let hotkeysKnown = [];
let selFocus = null, selPos = null;
let openMenuId = null;
let menuPinned = null;
let dragWin = null;
const winPos = {};
document.addEventListener("mousedown", (e) => {
  if (openMenuId && !e.target.closest(".menu")) {
    openMenuId = null;
    menuPinned = null;
    document.querySelectorAll(".menu.open").forEach(m => m.classList.remove("open"));
  }
});
document.addEventListener("mousemove", (e) => {
  if(!dragWin) return;
  const x = Math.max(0, e.clientX - dragWin.dx);
  const y = Math.max(0, e.clientY - dragWin.dy);
  dragWin.win.style.left = x + "px";
  dragWin.win.style.top = y + "px";
  if(dragWin.id) winPos[dragWin.id] = {x: x, y: y};
});
document.addEventListener("mouseup", () => { dragWin = null; });

function sleep(ms){ return new Promise(r => setTimeout(r, ms)); }
function rpc(msg){ return fetch("/rpc",{method:"POST",
  headers:{"Content-Type":"application/json"},body:JSON.stringify(msg)})
  .then(r=>r.json()); }

async function poll(){
  for(;;){
    try{
      const r = await fetch("/poll?seq="+seq);
      if(r.status === 204){ await sleep(400); continue; }
      const j = await r.json();
      seq = j.seq; renderAll(j);
    }catch(e){ await sleep(600); }
  }
}

function debounce(fn, ms){ let t=null;
  return (...a)=>{ clearTimeout(t); t=setTimeout(()=>fn(...a),ms); }; }

function collectFocus(){
  const a = document.activeElement;
  selFocus = null; selPos = null;
  if (!a) return;
  const pm = a.closest ? a.closest(".pmonaco-host") : null;
  if (pm && pm.dataset && pm.dataset.wid){
    selFocus = pm.dataset.wid;   // monaco keeps its own caret
    return;
  }
  selFocus = (a.dataset && a.dataset.wid) ? a.dataset.wid : null;
  selPos = (a.selectionStart !== undefined) ? [a.selectionStart, a.selectionEnd] : null;
}
function restoreFocus(){
  if(!selFocus) return;
  const me = monacoPool[selFocus];
  if (me && me.ed){ try{ me.ed.focus(); }catch(e){} return; }
  if (me && me.fb){ me.fb.focus(); return; }
  const el = document.querySelector('[data-wid="'+selFocus+'"]');
  if(el){ el.focus();
    if(selPos && el.selectionStart !== undefined && el.tagName !== "DIV")
      try{ el.setSelectionRange(selPos[0], selPos[1]); }catch(e){} }
}

function harvestValues(){
  document.querySelectorAll("[data-wid]").forEach(elm => {
    if (elm.tagName === "INPUT" || elm.tagName === "TEXTAREA"){
      const wid = elm.dataset.wid;
      if (!est[wid]) est[wid] = {rev: -1, text: ""};
      est[wid].text = elm.value;
    }
  });
}

let lastTree = null;
// Effective text of a node: while the user is typing (or the server has not
// caught up yet) the browser-side value is the truth, so hashing uses it.
// This keeps window DOM stable while typing in editors and entries.
function effText(n){
  const e = est[n.id];
  if (!e) return n.text || "";
  if (n.kind === "EDITOR" || n.kind === "TEXTAREA" || n.kind === "ENTRY"){
    if (e.dirty) return e.text || "";
    if (e.rev === n.text_rev) return e.text || "";
  }
  return n.text || "";
}
function treeKey(n){
  return [n.id, n.kind, effText(n),
    JSON.stringify(n.props || {}),
    n.checked ? 1 : 0,
    n.visible === false ? 0 : 1,
    n.sel_cmd ? JSON.stringify(n.sel_cmd) : "",
    n.focus_cmd ? 1 : 0,
    (n.children || []).map(treeKey)];
}
const winCache = {};
function renderAll(j){
  lastTree = j;
  harvestValues();
  collectFocus();
  if(j.error) console.warn("callback error:", j.error);
  const root = document.getElementById("root");
  const seen = new Set();
  let i = 0;
  let prev = null;
  for(const w of j.windows){
    seen.add(w.id);
    const key = JSON.stringify(treeKey(w)) + "|" + (w.props.THEME || "");
    const cached = winCache[w.id];
    let win;
    if (cached && cached.key === key && cached.el.isConnected){
      win = cached.el;
    } else {
      const old = document.getElementById("win-" + w.id);
      if (old) old.remove();
      win = renderWindow(w, i === 0);
      winCache[w.id] = {key: key, el: win};
    }
    let pos = winPos[w.id];
    const hasSize = w.props.WIDTH && w.props.HEIGHT;
    if(!pos){
      if(i === 0 && !hasSize){
        pos = {x: 0, y: 0};
      } else if(w.props.CENTER){
        pos = {x: Math.max(0, Math.round((window.innerWidth - (w.props.WIDTH || 640)) / 2)),
               y: Math.max(0, Math.round((window.innerHeight - (w.props.HEIGHT || 480)) / 2))};
      } else if (i === 0){
        pos = {x: 40, y: 40};
      } else if (i === 1 && j.windows[0]){
        const m0 = j.windows[0];
        const mp = winPos[m0.id] || {x: 40, y: 40};
        const mw = m0.props.WIDTH || 900;
        const mh = m0.props.HEIGHT || 650;
        const ww = w.props.WIDTH || 460, hh = w.props.HEIGHT || 220;
        pos = {x: Math.max(10, mp.x + mw - ww - 30),
               y: Math.max(10, mp.y + mh - hh - 40)};
      } else {
        pos = {x: 40 + i*160, y: 40 + i*100};
      }
      winPos[w.id] = pos;
    }
    win.style.left = pos.x + "px"; win.style.top = pos.y + "px";
    if(i === 0 && !hasSize){
      if(win.style.width !== "100%"){
        win.style.width = "100%";
        win.style.height = "100vh";
        win.style.minHeight = "0";
        win.style.borderRadius = "0";
        win.style.resize = "none";
      }
      win.style.height = "100vh";
    }
    if(w.visible === false){ win.classList.add("hidden"); }
    else { win.classList.remove("hidden"); }
    if (win.parentNode !== root){
      root.appendChild(win);
    } else if (prev === null){
      if (root.firstChild !== win) root.insertBefore(win, root.firstChild);
    } else if (prev.nextElementSibling !== win){
      prev.after(win);
    }
    prev = win;
    if(w.props.AUTOFIT){
      const w0 = win.style.width, h0 = win.style.height;
      win.style.width = "auto"; win.style.height = "auto";
      const natW = win.offsetWidth, natH = win.offsetHeight;
      win.style.width = Math.max(parseInt(w0) || 0, natW) + "px";
      win.style.height = Math.max(parseInt(h0) || 0, natH) + "px";
    }
    i += 1;
  }
  for (const k in winCache){
    if (!seen.has(k)){
      const c = winCache[k];
      if (c.el && c.el.parentNode) c.el.remove();
      delete winCache[k];
    }
  }
  const main = j.windows.find(x => x.visible !== false);
  if (main){
    document.title = main.props.TITLE || "PyBASIC";
    if(typeof main.props.THEME === "string")
      applyDocumentTheme(main.props.THEME);
    else
      applyDocumentTheme("winxp");
  }
  renderDialog(j.dialog);
  hotkeysKnown = j.hotkeys || [];
  restoreFocus();
}

const TALL_KINDS = new Set(["EDITOR","TEXTAREA","TABLE","DATAGRID","LISTBOX",
  "TREEVIEW","FILETREE","WEBVIEW","CANVAS","RICHTEXT","HTML","IMAGE",
  "NOTEBOOK","SPLITTER"]);
function hasTallWidget(n){
  if(TALL_KINDS.has(n.kind)) return true;
  return (n.children||[]).some(hasTallWidget);
}

function renderWindow(w, isMain){
  const win = el("div","win"); win.id = "win-"+w.id;
  win.dataset.wid = w.id;
  const thm = (typeof w.props.THEME === "string" && THEMES[w.props.THEME])
    ? w.props.THEME : docTheme;
  if (thm){
    win.classList.add("theme-" + thm);
    applyThemeVars(win, thm);
  } else if (w.props.THEME) {
    win.style.background = w.props.THEME[1];
    win.style.color = w.props.THEME[2];
    win.style.setProperty("--panel", w.props.THEME[1]);
    win.style.setProperty("--fg", w.props.THEME[2]);
  }
  if(w.props.WIDTH) win.style.width = w.props.WIDTH+"px";
  if(w.props.HEIGHT) win.style.height = w.props.HEIGHT+"px";
  if(w.props.RESIZABLE){
    win.style.resize = "both"; win.style.overflow = "hidden";
    win.style.minWidth = "200px"; win.style.minHeight = "120px";
  }
  const tb = el("div","titlebar");
  const t = el("span"); t.textContent = w.props.TITLE || w.id;
  if(thm === "macos"){
    const grp = el("span","tl-group");
    const mk = (cls, fn) => { const d = el("span","tl "+cls);
      if(fn) d.onclick = fn; return d; };
    grp.appendChild(mk("tl-close", isMain ? null : () =>
      rpc({op:"event", wid:w.id, event:"CLOSE"}).then(resp=>{
        if(!resp.veto) win.remove(); })));
    grp.appendChild(mk("tl-min", () => { win.classList.add("hidden"); }));
    grp.appendChild(mk("tl-max", () => {
      if(win.style.width === "100%" || win.style.width === "100vw"){
        win.style.width = (w.props.WIDTH||640)+"px";
        win.style.minHeight = "0";
        win.style.height = w.props.HEIGHT ? (w.props.HEIGHT+"px") : "";
      } else {
        win.style.width = "100%";
        win.style.height = "";
        win.style.minHeight = "100vh";
        win.style.left = "0px"; win.style.top = "0px";
      }
    }));
    tb.appendChild(grp);
    t.classList.add("tb-title");
    tb.appendChild(t);
  } else {
    tb.appendChild(t);
    const x = el("span","x"); x.textContent = "\\u2715";
    if(!isMain){
      x.onclick = () => rpc({op:"event", wid:w.id, event:"CLOSE"}).then(resp=>{
        if(!resp.veto) win.remove(); });
    } else {
      x.classList.add("inert");
      x.title = "";
    }
    tb.appendChild(x);
  }
  tb.addEventListener("mousedown", (e)=>{
    if(e.target.classList && (e.target.classList.contains("x") ||
       e.target.classList.contains("tl")))
      return;
    dragWin = {win: win, id: w.id, dx: e.clientX - win.offsetLeft, dy: e.clientY - win.offsetTop};
    e.preventDefault();
  });
  win.appendChild(tb);
  const body = el("div","wbody");
  for(const c of w.children){
    const node = renderNode(c);
    if(hasTallWidget(c)){ node.style.flex = "1 0 auto"; node.style.minHeight = "0"; }
    else { node.style.flex = "0 0 auto"; }
    body.appendChild(node);
  }
  win.appendChild(body);
  return win;
}

function el(tag, cls, wid){ const e = document.createElement(tag);
  if(cls) e.className = cls; if(wid) e.dataset.wid = wid; return e; }

// ---- themes --------------------------------------------------------------
const THEMES = {
  dark: {
    vars: { "--bg": "#1e1e1e", "--fg": "#d4d4d4", "--panel": "#252526",
            "--line": "#3a3a3a", "--accent": "#4477aa", "--btn": "#2d2d30",
            "--field": "#1b1b1b", "--title-fg": "#d4d4d4", "--hover": "#2a2a2a" },
    font: "'Segoe UI', sans-serif"
  },
  light: {
    vars: { "--bg": "#ffffff", "--fg": "#1a1a1a", "--panel": "#f3f3f3",
            "--line": "#c8c8c8", "--accent": "#2a6fc9", "--btn": "#e8e8e8",
            "--field": "#ffffff", "--title-fg": "#1a1a1a", "--hover": "#e8eef7" },
    font: "'Segoe UI', sans-serif"
  },
  win7: {
    vars: { "--bg": "#f0f0f0", "--fg": "#1a1a1a", "--panel": "#f0f0f0",
            "--line": "#adbbc4", "--accent": "#3399ff", "--btn": "#f2f2f2",
            "--field": "#ffffff", "--title-fg": "#17364e", "--hover": "#e3edf9" },
    font: "'Segoe UI', Tahoma, sans-serif"
  },
  winxp: {
    vars: { "--bg": "#ece9d8", "--fg": "#000000", "--panel": "#ece9d8",
            "--line": "#7f9db9", "--accent": "#316ac5", "--btn": "#f4f2ea",
            "--field": "#ffffff", "--title-fg": "#ffffff", "--hover": "#dbe5f4" },
    font: "Tahoma, 'Segoe UI', sans-serif"
  },
  macos: {
    vars: { "--bg": "#f6f6f6", "--fg": "#1d1d1f", "--panel": "#f6f6f6",
            "--line": "#d1d1d6", "--accent": "#007aff", "--btn": "#ffffff",
            "--field": "#ffffff", "--title-fg": "#3a3a3a", "--hover": "#e8e8ed" },
    font: "-apple-system, 'SF Pro Text', 'Helvetica Neue', Arial, sans-serif"
  }
};
function applyThemeVars(el, name){
  const th = THEMES[name];
  if(!th) return;
  for(const k in th.vars) el.style.setProperty(k, th.vars[k]);
  el.style.fontFamily = th.font;
}
function applyDocumentTheme(name){
  if(!THEMES[name]) return;
  docTheme = name;
  applyThemeVars(document.documentElement, name);
  document.body.className = "theme-" + name;
}

// ---- Monaco code editor (EDITOR kind; textarea fallback) -----------------
const monacoPool = {};      // wid -> {host, ed, rev, lang, built}
let monacoReady = false, monacoTried = false;
const monacoQueue = [];

const BASIC_KEYWORDS = ["AND","AS","ASK","BYREF","CALL","CASE","CATCH","CLASS",
 "CLOSE","CONST","DIM","DO","ELSE","ELSEIF","END","EXIT","EXTENDS","FALSE",
 "FOR","FUNCTION","GLOBAL","GOTO","IF","IMPORT","IN","IS","LOOP","MOD","NEW",
 "NEXT","NOT","NULL","ON","OR","PROPERTY","RETURN","SELECT","STEP","SUB",
 "SWITCH","THEN","THIS","THROW","TO","TRUE","TRY","UNTIL","WEND","WHILE","XOR"];
const BASIC_BUILTINS = ["ABS","APPEND","ASC","ATN","CHR","COS","COUNT","EXP",
 "HEX","INPUT","INSTR","IS_LIST","IS_NULL","JOIN","LEFT","LEN","LIST","LOWER",
 "LTRIM","MAX","MID","MIN","NOW","OPEN","POP","PRINT","REPLACE","REVERSED",
 "RIGHT","RND","ROUND","RTRIM","SIN","SPLIT","SQR","STR","TAN","TODAY","TRIM",
 "TYP","UPPER","VAL","MSG","ERROR","YES_NO","NUMBER_DIALOG","DIR_DIALOG",
 "DATE_DIALOG","OPENFILE","SAVEFILE","SHOW","RUN","HOTKEY","RANGE","SORTED",
 "SUM","AVERAGE","ENUMERATE","ZIP","TYPE","DIR","LEN"];

function registerBasicLanguage(){
  if(!window.monaco) return;
  if(monaco.languages.getLanguages().some(l => l.id === "pybasic")) return;
  monaco.languages.register({id: "pybasic"});
  monaco.languages.setMonarchTokensProvider("pybasic", {
    ignoreCase: true,
    builtins: BASIC_BUILTINS,
    keywords: BASIC_KEYWORDS,
    tokenizer: {
      root: [
        [/REM\\b.*$/, "comment"],
        [/'[^'\\n]*$/, "comment"],
        [/"([^"\\\\]|\\\\.)*"/, "string"],
        [/\\$\\{[^}\\n]*\\}/, "string"],
        [/\\b(\\d+\\.?\\d*|0x[0-9a-fA-F]+)\\b/, "number"],
        [/[A-Za-z_][\\w]*/, {
          cases: {
            "@keywords": "keyword",
            "@builtins": "type.identifier",
            "@default": "identifier"
          }
        }],
        [/[=+\\-*/<>!&|]/, "operators"],
        [/[()\\[\\],.:]/, "delimiter"]
      ]
    }
  });
  // keywords need word matching: supply them via the cases above
}

function registerBasicCompletions(){
  if (!window.monaco || monaco.completionsRegistered) return;
  monaco.completionsRegistered = true;
  const toSugs = (list, kind) => list.map(k => ({
    label: k, kind: kind, insertText: k,
    detail: kind === monaco.languages.CompletionItemKind.Keyword ? "keyword" : "builtin"
  }));
  const kw = toSugs(BASIC_KEYWORDS, monaco.languages.CompletionItemKind.Keyword);
  const bi = toSugs(BASIC_BUILTINS.filter(w => w.indexOf("_") > -1 || /^[A-Z]/.test(w)),
                    monaco.languages.CompletionItemKind.Function);
  const snippets = [
    {label: "if", kind: monaco.languages.CompletionItemKind.Snippet,
     insertText: "IF ${1:cond} THEN\\n\\t$0\\nEND IF", detail: "IF block",
     insertTextRules: monaco.languages.CompletionItemInsertTextRule.InsertAsSnippet},
    {label: "for", kind: monaco.languages.CompletionItemKind.Snippet,
     insertText: "FOR i = 0, ${1:10} DO\\n\\t$0\\nEND FOR", detail: "numeric FOR loop",
     insertTextRules: monaco.languages.CompletionItemInsertTextRule.InsertAsSnippet},
    {label: "forin", kind: monaco.languages.CompletionItemKind.Snippet,
     insertText: "FOR ${1:item} IN ${2:collection} DO\\n\\t$0\\nEND FOR", detail: "FOR-IN loop",
     insertTextRules: monaco.languages.CompletionItemInsertTextRule.InsertAsSnippet},
    {label: "while", kind: monaco.languages.CompletionItemKind.Snippet,
     insertText: "WHILE ${1:cond} DO\\n\\t$0\\nEND WHILE", detail: "WHILE loop",
     insertTextRules: monaco.languages.CompletionItemInsertTextRule.InsertAsSnippet},
    {label: "sub", kind: monaco.languages.CompletionItemKind.Snippet,
     insertText: "SUB ${1:Name}()\\n\\t$0\\nEND SUB", detail: "SUB definition",
     insertTextRules: monaco.languages.CompletionItemInsertTextRule.InsertAsSnippet}
  ];
  monaco.languages.registerCompletionItemProvider("pybasic", {
    triggerCharacters: [".", "_"],
    provideCompletionItems(model, position){
      const word = model.getWordUntilPosition(position);
      const range = {startLineNumber: position.lineNumber, endLineNumber: position.lineNumber,
                     startColumn: word.startColumn, endColumn: word.endColumn};
      return {suggestions: [
        ...kw.map(x => Object.assign({}, x, {range})),
        ...bi.map(x => Object.assign({}, x, {range})),
        ...snippets.map(x => Object.assign({range}, x))
      ]};
    }
  });
}

function buildMonacoEditor(wid, host, text, lang, font, readonly){
  const entry = monacoPool[wid];
  const tryBuild = () => {
    if(!window.monaco){ fallbackTextarea(entry, wid, text); return; }
    registerBasicLanguage();
            registerBasicCompletions();
    const langMap = {basic: "pybasic", pybasic: "pybasic", none: "plaintext",
                     text: "plaintext", ini: "ini", json: "json",
                     python: "python", py: "python", html: "html", css: "css",
                     js: "javascript", javascript: "javascript", xml: "xml",
                     sql: "sql", markdown: "markdown", md: "markdown"};
    const mlang = langMap[(lang || "none").toLowerCase()] || "plaintext";
    const ed = monaco.editor.create(entry.host, {
      value: text, language: mlang, automaticLayout: true,
      fontSize: Math.max(12, (font && font[1]) || 15),
      fontFamily: (font && font[0]) || "Consolas, monospace",
      minimap: {enabled: false}, lineNumbers: (entry.lineNumbers === false) ? "off" : "on",
      folding: true, renderLineHighlight: "all",
      readOnly: !!readonly, scrollBeyondLastLine: false, theme: "vs-dark"
    });
    entry.ed = ed;
    est[wid] = est[wid] || {rev: -1, text: text, dirty: false};
    ed.onDidChangeModelContent(() => {
      const v = ed.getValue();
      if (est[wid]) { est[wid].text = v; est[wid].dirty = true; }
      else est[wid] = {rev: entry.rev, text: v, dirty: true};
    });
    ed.onDidChangeModelContent(debounce(()=>{
      const val = ed.getValue();
      est[wid] = {rev: entry.rev, text: val, dirty: false};
      const pos = ed.getPosition();
      const off = ed.getModel().getOffsetAt(pos);
      rpc({op:"event", wid:wid, event:"CHANGE",
        payload:{text:val, sel:[off, off]}});
    },250));
    ed.onDidChangeCursorPosition(debounce(()=>{
      const pos = ed.getPosition();
      const sel = ed.getSelection();
      const m_ = ed.getModel();
      rpc({op:"event", wid:wid, event:"CURSOR",
        payload:{args:[pos.lineNumber, pos.column],
                 sel:[m_.getOffsetAt(sel.getStartPosition()),
                      m_.getOffsetAt(sel.getEndPosition())]}});
    },150));
    syncMonacoTheme(ed);
  };
  if(window.monaco){ tryBuild(); }
  else if(window.require && !monacoTried){
    monacoTried = true;
    window.require.config({paths: {vs: "/monaco/vs"}});
    window.require(["vs/editor/editor.main"], ()=>{ monacoReady = true;
      monacoQueue.splice(0).forEach(j=>j()); tryBuild(); },
      ()=>{ monacoReady = false; monacoQueue.splice(0).forEach(j=>j()); });
  } else if(window.require && monacoTried && !monacoReady){
    monacoQueue.push(tryBuild);
  } else {
    // loader failed or not present: build fallbacks for anything queued
    fallbackTextarea(entry, wid, text);
  }
}

function fallbackTextarea(entry, wid, text){
  if(entry.fb) return;
  entry.fb = document.createElement("textarea");
  entry.fb.className = "pta monaco-fallback";
  entry.fb.value = text;
  entry.fb.style.width = "100%"; entry.fb.style.height = "100%";
  entry.fb.style.fontFamily = "Consolas,monospace";
  entry.fb.addEventListener("input", debounce(()=>{
    est[wid] = {rev: entry.rev, text: entry.fb.value, dirty: false};
    rpc({op:"event", wid:wid, event:"CHANGE",
      payload:{text:entry.fb.value, sel:[entry.fb.selectionStart, entry.fb.selectionEnd]}});
  },200));
  entry.host.appendChild(entry.fb);
}

function syncMonacoTheme(ed){
  try{ monaco.editor.setTheme("vs-dark"); }catch(e){}
}

function buildMonacoHost(n){
  const host = el("div","pmonaco-host", n.id);
  let entry = monacoPool[n.id];
  if(!entry){
    entry = monacoPool[n.id] = {host: document.createElement("div"),
      ed: null, rev: -1, lang: n.props.LANGUAGE || "basic",
      lineNumbers: n.props.LINE_NUMBERS};
    entry.host.style.cssText = "position:absolute; inset:0;";
    host.appendChild(entry.host);
    buildMonacoEditor(n.id, host, n.text || "", entry.lang,
                      n.props.FONT, n.props.READONLY);
    entry.rev = n.text_rev;   // built from this server revision
  } else {
    host.appendChild(entry.host);
    if(entry.ed){
      syncMonacoTheme(entry.ed);
      const wantLn = (n.props.LINE_NUMBERS === false) ? "off" : "on";
      const wantWrap = (n.props.WRAP === false) ? "off" : "on";
      const wantFont = Math.max(9, (n.props.FONT && n.props.FONT[1]) || 15);
      const wantFam = (n.props.FONT && n.props.FONT[0]) || "Consolas, monospace";
      if(entry.ln !== wantLn || entry.wrap !== wantWrap ||
         entry.fs !== wantFont || entry.fam !== wantFam){
        entry.ln = wantLn; entry.wrap = wantWrap;
        entry.fs = wantFont; entry.fam = wantFam;
        try{ entry.ed.updateOptions({lineNumbers: wantLn, wordWrap: wantWrap,
          fontSize: wantFont, fontFamily: wantFam}); }catch(e){}
      }
    }
    if(entry.ed && entry.rev !== n.text_rev){
      const e = est[n.id];
      if (e && e.dirty && e.text === (n.text || "")){
        e.dirty = false; e.rev = n.text_rev; entry.rev = n.text_rev;
      } else if (!e || !e.dirty){
        entry.rev = n.text_rev;
        entry.ed.setValue(n.text || "");
        if (e){ e.rev = n.text_rev; e.text = n.text || ""; }
      } else {
        entry.rev = n.text_rev;
        entry.ed.setValue(n.text || "");
        e.text = n.text || "";
        e.dirty = false;
        e.rev = n.text_rev;
      }
    }
    if(!entry.ed && entry.fb && entry.rev !== n.text_rev){
      const e = est[n.id];
      if (!(e && e.dirty)){
        entry.rev = n.text_rev;
        entry.fb.value = n.text || "";
        if (e){ e.rev = n.text_rev; e.text = n.text || ""; }
      }
    }
  }
  if(n.sel_cmd && entry.ed){
    try{
      const m_ = entry.ed.getModel();
      const st = m_.getPositionAt(Math.min(n.sel_cmd[0], m_.getValueLength()));
      const en = m_.getPositionAt(Math.min(n.sel_cmd[1], m_.getValueLength()));
      entry.ed.setSelection(monaco.Selection.fromPositions(st, en));
      entry.ed.revealPositionInCenter(st);
      entry.ed.focus();
    }catch(e){}
  } else if(n.sel_cmd && entry.fb){
    try{ entry.fb.setSelectionRange(n.sel_cmd[0], n.sel_cmd[1]);
      entry.fb.focus(); }catch(e){}
  } else if(n.focus_cmd && entry.ed){
    entry.ed.focus();
  }
  return host;
}

function injectLinkHooks(wid, html){
  const s = "<" + "script>(function(){document.addEventListener('click',function(e){"
    + "var a=e.target&&e.target.closest?e.target.closest('a'):null;"
    + "if(!a)return;var h=a.getAttribute('href')||'';"
    + "if(/^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(h) && h.indexOf('http') !== 0){"
    + "e.preventDefault();e.stopPropagation();"
    + "parent.postMessage({__pblink:{wid:" + JSON.stringify(wid) + ",href:h}},'*');}"
    + "},true);})();" + "<" + "/script>";
  if (/<[/]body>/i.test(html)) return html.replace(/<[/]body>/i, s + "</body>");
  return html + s;
}
window.addEventListener("message", (ev)=>{
  const d = ev.data;
  if(!d || !d.__pblink) return;
  const b = d.__pblink;
  flushEdits().then(()=>rpc({op:"event", wid: b.wid, event:"ROUTELINK", payload:{url: b.href}}));
});

function renderNode(n){
  const k = n.kind;
  const kids = (d) => { for(const c of n.children) d.appendChild(renderNode(c));
                        return d; };
  if(k === "VBOX"){
    const d = el("div","vbox", n.id);
    d.style.padding = (n.props.PADDING||0)+"px";
    d.style.gap = (n.props.SPACING||4)+"px";
    for(const c of n.children){
      const ce = renderNode(c);
      const f = String((c.props||{}).FILL || "").toLowerCase();
      if(f === "both" || f === "y"){
        ce.style.flexGrow = "1";
        ce.style.flexShrink = "1";
      }
      d.appendChild(ce);
    }
    return d;
  }
  if(k === "HBOX"){
    const d = el("div","hbox", n.id);
    d.style.padding = (n.props.PADDING||0)+"px";
    d.style.gap = (n.props.SPACING||4)+"px";
    return kids(d); }
  if(k === "MENUBAR"){
    const d = el("div","menubar", n.id);
    for(const c of n.children){
      const m = el("div","menu", c.id);
      if (openMenuId === c.id) m.classList.add("open");
      const mt = el("span","mt"); mt.textContent = c.text || c.props.TITLE || c.id;
      const dd = el("div","dropdown");
      for(const it of (c.props.items||[])){
        if(it[0] === "-"){ dd.appendChild(el("div","sep")); continue; }
        const item = el("div","itm"); item.textContent = it[0];
        if(it[1]){ item.style.opacity = ".45"; item.style.pointerEvents = "none"; }
          item.onclick = async (ev)=>{ ev.stopPropagation();
          m.classList.remove("open");
          openMenuId = null;
          await flushEdits();
          rpc({op:"event", wid:c.id, event:"MENUITEM", payload:{label:it[0]}});
        };
        dd.appendChild(item);
      }
      m.appendChild(mt); m.appendChild(dd);
      const closeAllMenus = () => {
        document.querySelectorAll(".menu.open").forEach(x => x.classList.remove("open"));
        openMenuId = null;
        menuPinned = null;
      };
      // hover opens and switches menus; click pins so the dropdown stays
      mt.addEventListener("mouseenter", () => {
        if (openMenuId === c.id) return;
        closeAllMenus();
        openMenuId = c.id;
        m.classList.add("open");
      });
      mt.onclick = (ev) => {
        ev.stopPropagation();
        if (openMenuId === c.id && menuPinned !== c.id) {
          menuPinned = c.id;          // opened by hover: click pins it
        } else if (openMenuId === c.id) {
          closeAllMenus();            // second click closes
        } else {
          closeAllMenus();
          openMenuId = c.id;
          menuPinned = c.id;
          m.classList.add("open");
        }
      };
      d.appendChild(m);
    }
    return d;
  }
  if(k === "TOOLBAR"){
    const d = el("div","toolbar", n.id);
    for(const c of n.children){
      if(c.kind === "SEPARATOR"){ d.appendChild(el("div","tsep")); continue; }
      if(c.kind === "BUTTON"){
        const b = el("button","pbtn", c.id);
        b.textContent = (ICONS[c.props.ICON]||"") + (c.text ? " "+c.text : "");
        b.title = c.props.TOOLTIP || c.text || c.id;
        b.onclick = async ()=>{ await flushEdits();
          rpc({op:"event", wid:c.id, event:"CLICK"}); };
        if(c.props.DISABLED) b.disabled = true;
        d.appendChild(b);
      } else { d.appendChild(renderNode(c)); }
    }
    return d;
  }
  if(k === "STATUS_BAR"){ const d = el("div","statusbar", n.id);
    d.textContent = n.text || ""; return d; }
  if(k === "BUTTON"){
    const b = el("button","pbtn", n.id);
    b.textContent = (ICONS[n.props.ICON] ? ICONS[n.props.ICON]+" " : "") + n.text;
    b.onclick = async ()=>{ await flushEdits();
      rpc({op:"event", wid:n.id, event:"CLICK"}); };
    if(n.props.DISABLED) b.disabled = true;
    if(n.props.TOOLTIP) b.title = n.props.TOOLTIP;
    return b;
  }
  if(k === "LABEL"){ const d = el("div","lbl", n.id); d.textContent = n.text; return d; }
  if(k === "ENTRY"){
    const i = el("input","pe", n.id);
    if(n.props.PLACEHOLDER) i.placeholder = n.props.PLACEHOLDER;
    if(n.props.DISABLED) i.disabled = true;
    const e0 = est[n.id];
    if (e0 && e0.dirty && e0.text !== (n.text || "") && e0.rev !== n.text_rev){
      i.value = n.text || "";
      est[n.id] = {rev: n.text_rev, text: i.value, dirty: false};
    } else {
      i.value = (e0 && (e0.dirty || e0.rev === n.text_rev)) ? e0.text : (n.text || "");
      if (e0 && n.text === e0.text){ e0.rev = n.text_rev; e0.dirty = false; }
      if (!e0) est[n.id] = {rev: n.text_rev, text: i.value, dirty: false};
    }
    i.addEventListener("input", ()=>{ est[n.id].dirty = true; });
    i.oninput = debounce(()=>{ est[n.id].text = i.value; est[n.id].dirty = false;
      rpc({op:"event", wid:n.id, event:"CHANGE",
        payload:{text:i.value, sel:[i.selectionStart||0, i.selectionEnd||0]}}); },200);
    return i;
  }
  if(k === "CHECKBOX"){
    const lab = el("label","lbl", n.id);
    const cb = document.createElement("input");
    cb.type = "checkbox"; cb.checked = !!n.checked;
    lab.appendChild(cb);
    const t = document.createElement("span"); t.textContent = " " + (n.text||"");
    lab.appendChild(t);
    cb.onchange = ()=>rpc({op:"event", wid:n.id, event:"CLICK",
      payload:{checked: cb.checked}});
    return lab;
  }
  if(k === "EDITOR"){
    return buildMonacoHost(n);
  }
  if(k === "TEXTAREA"){
    const t = el("textarea","pta", n.id);
    t.style.fontFamily = "Consolas,monospace";
    if(n.props.FONT){ t.style.fontFamily = "'"+n.props.FONT[0]+"', monospace";
      t.style.fontSize = n.props.FONT[1]+"px"; }
    t.style.whiteSpace = (n.props.WRAP === false) ? "pre" : "pre-wrap";
    if(n.props.READONLY) t.readOnly = true;
    if(n.props.HEIGHT){ t.style.height = n.props.HEIGHT + "px"; t.style.flex = "0 0 auto"; }
    const st = est[n.id];
    if (st && st.dirty){
      if (n.text === st.text || st.rev === n.text_rev){
        t.value = st.text;
        if (n.text === st.text){ st.rev = n.text_rev; st.dirty = false; }
      } else {
        t.value = n.text || "";
        st.text = t.value; st.rev = n.text_rev; st.dirty = false;
      }
    } else {
      t.value = (st && st.rev === n.text_rev) ? st.text : (n.text || "");
      est[n.id] = {rev: n.text_rev, text: t.value, dirty: false};
    }
    t.addEventListener("input", ()=>{ est[n.id].dirty = true; });
    if(n.sel_cmd){ try{ t.setSelectionRange(n.sel_cmd[0], n.sel_cmd[1]); }catch(e){}
      t.focus(); }
    if(n.focus_cmd){ t.focus(); }
    t.addEventListener("input", debounce(()=>{ est[n.id].text = t.value; est[n.id].dirty = false;
      rpc({op:"event", wid:n.id, event:"CHANGE",
        payload:{text:t.value, sel:[t.selectionStart, t.selectionEnd]}}); },200));
    const cur = debounce(()=>{
      const pos = t.selectionStart||0;
      const upto = t.value.slice(0,pos).split("\\n");
      const lineStart = upto.length > 1
        ? t.value.lastIndexOf("\\n", pos-1) + 1 : 0;
      rpc({op:"event", wid:n.id, event:"CURSOR",
        payload:{args:[upto.length, pos - lineStart + 1],
                 sel:[t.selectionStart, t.selectionEnd]}});
    },150);
    for(const evn of ["keyup","click","select"]) t.addEventListener(evn, cur);
    return t;
  }
  if(k === "NOTEBOOK"){
    const d = el("div","vbox", n.id);
    const pages = n.children;
    const selIdx = Math.min(n.props.selected || 0, pages.length - 1);
    const closable = !!(n.props && n.props.CLOSABLE);
    const bar = el("div","toolbar");
    pages.forEach((p, i) => {
      const t = el("button","pbtn", p.id);
      t.textContent = p.text || (p.props && p.props.TITLE) || ("tab " + (i+1));
      if(i === selIdx) t.style.background = "var(--accent)";
      if(closable && !(p.props && p.props.FIXED)){
        const xc = el("span","tabx");
        xc.textContent = "\\u00d7";
        xc.title = "Close tab";
        xc.onclick = async (ev) => {
          ev.stopPropagation();
          await flushEdits();
          rpc({op:"event", wid:n.id, event:"TABCLOSE", payload:{index:i}});
        };
        t.appendChild(xc);
      }
      t.onclick = () => rpc({op:"event", wid:n.id, event:"CHANGE", payload:{index:i}});
      bar.appendChild(t);
    });
    d.appendChild(bar);
    const page = pages[selIdx];
    if(page){
      const pc = el("div","vbox");
      pc.style.flex = "1 1 auto";
      pc.style.minHeight = "0";
      for(const c of page.children) pc.appendChild(renderNode(c));
      d.appendChild(pc);
    }
    return d;
  }
  if(k === "LISTBOX"){
    const items = n.props.items || n.props.ITEMS || [];
    const s = el("select","plb", n.id); s.multiple = true; s.size =
      Math.min(Math.max(items.length, 2), 12);
    s.style.minHeight = Math.min(Math.max(items.length, 14), 24) * 22 + "px";
    s.style.width = "100%";
    items.forEach((it, i)=>{
      const o = document.createElement("option"); o.value = i;
      o.textContent = Array.isArray(it) ? it[0] : it;
      if(Array.isArray(it) && it[1]) o.disabled = true;
      if((n.sel || []).includes(i)) o.selected = true;
      s.appendChild(o);
    });
    s.onchange = ()=>rpc({op:"event", wid:n.id, event:"SELECT",
      payload:{sel:[...s.selectedOptions].map(o=>+o.value)}});
    return s;
  }
  if(k === "COMBOBOX" || k === "CHOICE"){
    const items = n.props.items || n.props.ITEMS || [];
    const s = el("select","pe", n.id);
    items.forEach((it, i)=>{
      const o = document.createElement("option"); o.value = i;
      o.textContent = Array.isArray(it) ? it[0] : it;
      if(Array.isArray(it) && it[1]) o.disabled = true;
      s.appendChild(o);
    });
    if((n.sel||[]).length && n.sel[0] < items.length) s.value = String(n.sel[0]);
    s.onchange = ()=>rpc({op:"event", wid:n.id, event:"CHANGE",
      payload:{sel:[+s.value]}});
    return s;
  }
  if(k === "SPINBOX"){
    const wrap = el("div","pslider", n.id);
    const r = document.createElement("input"); r.type = "number";
    r.className = "pe"; r.style.width = "90px";
    r.min = n.props.MIN ?? 0; r.max = n.props.MAX ?? 100;
    r.value = n.props.VALUE ?? 0;
    r.onchange = ()=>rpc({op:"event", wid:n.id, event:"CHANGE",
      payload:{value:+r.value}});
    wrap.appendChild(r);
    return wrap;
  }
  if(k === "TOGGLEBUTTON"){
    const btn = el("button","pbtn", n.id);
    btn.textContent = n.text || n.id;
    btn.setAttribute("aria-pressed", n.checked ? "true" : "false");
    if(n.checked) btn.style.background = "var(--accent)";
    btn.onclick = ()=>rpc({op:"event", wid:n.id, event:"CLICK",
      payload:{checked: !n.checked}});
    return btn;
  }
  if(k === "TABLE"){
    const d = el("div","ptable", n.id);
    const cols = n.props.COLUMNS || [];
    const rows = n.props.ROWS || [];
    const t = document.createElement("table");
    if(cols.length){
      const tr = document.createElement("tr");
      cols.forEach(cname=>{ const th = document.createElement("th");
        th.textContent = cname; tr.appendChild(th); });
      t.appendChild(tr);
    }
    rows.forEach((row, ri)=>{
      const tr = document.createElement("tr");
      (row||[]).forEach(cell=>{ const td = document.createElement("td");
        td.textContent = String(cell); tr.appendChild(td); });
      tr.onclick = ()=>rpc({op:"event", wid:n.id, event:"CLICK",
        payload:{args:[ri]}});
      t.appendChild(tr);
    });
    d.appendChild(t);
    return d;
  }
  if(k === "TREEVIEW"){
    const d = el("div","ptree", n.id);
    const build = (nodes, parent, depth)=>{
      (nodes||[]).forEach((nd)=>{
        const kids = Array.isArray(nd) ? nd.slice(1) : [];
        const label = Array.isArray(nd) ? String(nd[0]) : String(nd);
        const row = el("div","ptree-row");
        row.style.paddingLeft = (depth*14+4) + "px";
        row.textContent = (kids.length ? "\\u25b8 " : "\\u2022 ") + label;
        row.onclick = ()=>rpc({op:"event", wid:n.id, event:"SELECT",
          payload:{args:[label]}});
        parent.appendChild(row);
        const kidBox = el("div");
        kidBox.style.display = "none";
        build(kids, kidBox, depth+1);
        if(kids.length){
          row.onclick = ()=>{
            const open = kidBox.style.display !== "none";
            kidBox.style.display = open ? "none" : "block";
            row.textContent = (open ? "\\u25b8 " : "\\u25be ") + label;
          };
        }
        parent.appendChild(kidBox);
      });
    };
    build(n.props.NODES || n.props.nodes || [], d, 0);
    return d;
  }
  if(k === "DATAGRID"){
    const d = el("div","ptable", n.id);
    const cells = n.props.CELLS || [];
    const formulas = n.props.FORMULAS || [];
    const grid = cells.map(r => (r||[]).slice());
    (formulas||[]).forEach(f=>{
      const [r, c, expr] = f;
      if(typeof expr === "string" && expr.startsWith("=SUM(")){
        try{
          const range = expr.slice(5, -1).split(":");
          const parse = (ref)=>{ const m = ref.match(/^([A-Z]+)(\\d+)$/);
            return m ? [parseInt(m[2],10)-1, m[1].charCodeAt(0)-65] : [0,0]; };
          const [r1,c1] = parse(range[0]); const [r2,c2] = parse(range[1]);
          let s = 0;
          for(let ri=r1; ri<=r2; ri++)
            for(let ci=c1; ci<=c2; ci++){
              const v = grid[ri] ? grid[ri][ci] : 0;
              const num = typeof v === "number" ? v : parseFloat(v);
              if(!isNaN(num)) s += num;
            }
          while(grid.length <= r) grid.push([]);
          grid[r][c] = s;
        }catch(e){}
      } else if(typeof expr === "string" && !expr.startsWith("=")){
        while(grid.length <= r) grid.push([]);
        grid[r][c] = expr;
      }
    });
    const t = document.createElement("table");
    grid.forEach(row=>{
      const tr = document.createElement("tr");
      (row||[]).forEach(cell=>{ const td = document.createElement("td");
        td.textContent = String(cell); tr.appendChild(td); });
      t.appendChild(tr);
    });
    d.appendChild(t);
    return d;
  }
  if(k === "HYPERLINK"){
    const a = document.createElement("a");
    a.className = "plink"; a.dataset.wid = n.id;
    a.textContent = n.text || n.props.URL || "";
    a.href = "#";
    a.onclick = (e)=>{ e.preventDefault();
      rpc({op:"event", wid:n.id, event:"CLICK", payload:{}}); };
    return a;
  }
  if(k === "SEARCH"){
    const i = el("input","pe", n.id); i.type = "search";
    i.placeholder = n.props.PLACEHOLDER || "Search...";
    i.value = n.text || "";
    i.oninput = debounce(()=>{ n.text = i.value;
      rpc({op:"event", wid:n.id, event:"CHANGE",
        payload:{text:i.value}}); },250);
    return i;
  }
  if(k === "CALENDAR"){
    const d = el("div","pcal-wrap", n.id);
    d.appendChild(buildCalendar(n.props.VALUE || null, (iso)=>{
      n.props.VALUE = iso;
      rpc({op:"event", wid:n.id, event:"CHANGE", payload:{value:iso}});
    }));
    return d;
  }
  if(k === "DATEPICKER"){
    const wrap = el("span","pdp", n.id);
    const btn = el("button","pe pdp-btn");
    btn.textContent = n.props.VALUE || "\\u{1F4C5} pick date...";
    const pop = el("div","pdp-pop");
    pop.style.display = "none";
    btn.onclick = (e)=>{ e.stopPropagation();
      pop.style.display = pop.style.display === "none" ? "block" : "none"; };
    pop.appendChild(buildCalendar(n.props.VALUE || null, (iso)=>{
      btn.textContent = iso; n.props.VALUE = iso;
      pop.style.display = "none";
      rpc({op:"event", wid:n.id, event:"CHANGE", payload:{value:iso}});
    }));
    wrap.appendChild(btn); wrap.appendChild(pop);
    return wrap;
  }
  if(k === "TIMEPICKER"){
    const wrap = el("span","ptp", n.id);
    const cur = String(n.props.VALUE || "08:30").split(":");
    const h = el("select","pe"); const m = el("select","pe");
    for(let i = 0; i < 24; i++){
      const o = document.createElement("option");
      o.value = String(i).padStart(2,"0"); o.textContent = o.value;
      if(String(cur[0]).padStart(2,"0") === o.value) o.selected = true;
      h.appendChild(o);
    }
    for(let i = 0; i < 60; i++){
      const o = document.createElement("option");
      o.value = String(i).padStart(2,"0"); o.textContent = o.value;
      if(String(cur[1]).padStart(2,"0") === o.value) o.selected = true;
      m.appendChild(o);
    }
    const send = ()=>{ const v = h.value + ":" + m.value;
      n.props.VALUE = v;
      rpc({op:"event", wid:n.id, event:"CHANGE", payload:{value:v}}); };
    h.onchange = send; m.onchange = send;
    wrap.appendChild(h); wrap.appendChild(m);
    return wrap;
  }
  if(k === "RICHTEXT"){
    const d = el("div","prich", n.id);
    d.contentEditable = "true";
    d.innerHTML = n.text || n.props.VALUE || "";
    d.style.minHeight = "48px"; d.style.border = "1px solid #444";
    return d;
  }
  if(k === "WEBVIEW"){
    const f = document.createElement("iframe");
    f.dataset.wid = n.id; f.className = "pweb";
    if(n.props.html) f.srcdoc = injectLinkHooks(n.id, n.props.html);
    else if(n.props.url) f.src = n.props.url;
    f.style.width = "100%";
    if(n.props.HEIGHT){
      f.style.height = n.props.HEIGHT + "px";
      f.style.minHeight = n.props.HEIGHT + "px";
    } else {
      f.style.flex = "1"; f.style.minHeight = "160px";
    }
    f.style.border = "1px solid var(--line)"; f.style.background = "#fff";
    return f;
  }
  if(k === "GROUPBOX"){
    const fs = document.createElement("fieldset");
    fs.className = "pgroup"; fs.dataset.wid = n.id;
    const lg = document.createElement("legend"); lg.textContent = n.text || "";
    fs.appendChild(lg);
    for(const c of n.children) fs.appendChild(renderNode(c));
    return fs;
  }
  if(k === "FORM"){
    const d = el("div","pform", n.id);
    for(const c of n.children) d.appendChild(renderNode(c));
    return d;
  }
  if(k === "SPLITTER"){
    const d = el("div","psplit", n.id);
    const vert = String(n.props.SPLIT || "horizontal").toLowerCase() === "vertical";
    d.style.display = "flex";
    d.style.flexDirection = vert ? "column" : "row";
    d.style.gap = "6px";
    d.style.minHeight = "120px";
    if(vert) d.style.height = "100%";
    const sash = parseInt(n.props.SASH || 0, 10) || 0;
    const minPane = Math.max(parseInt(n.props.MIN_PANE || 0, 10), 0);
    const kids = n.children;
    n.children.forEach((c, i) => {
      const pane = el("div", "psplit-pane");
      pane.style.display = "flex";
      pane.style.flexDirection = "column";
      pane.style.minWidth = "0";
      pane.style.minHeight = "0";
      pane.style.overflow = "hidden";
      if(i === 0 && sash > 0){
        const reserve = (minPane > 0 ? minPane : 80) + 20;
        pane.style.flex = "0 0 " + sash + "px";
        pane.style.flexBasis = "min(" + sash + "px, calc(100% - " + (reserve + 8) + "px))";
        pane.style.minWidth = vert ? "" : (minPane ? "0" : "");
      } else if(i === 0){
        pane.style.flex = "1 1 0";
      } else {
        pane.style.flex = "1 1 0";
        if(minPane){
          if(vert){ pane.style.minHeight = minPane + "px"; }
          else { pane.style.minWidth = minPane + "px"; }
        }
      }
      const ce = renderNode(c);
      const f = String((c.props || {}).FILL || "").toLowerCase();
      if(f === "both" || f === "y" || f === "x"){
        ce.style.flexGrow = "1";
        ce.style.flexShrink = "1";
      }
      pane.appendChild(ce);
      d.appendChild(pane);
    });
    // draggable sash between pane 0 and pane 1
    const panes = [...d.children];
    if(panes.length >= 2){
      const sashEl = document.createElement("div");
      sashEl.className = "psplit-sash";
      sashEl.style.cssText = vert
        ? ("flex:0 0 6px;cursor:row-resize;background:var(--line);border-radius:3px;")
        : ("flex:0 0 6px;cursor:col-resize;background:var(--line);border-radius:3px;");
      d.insertBefore(sashEl, panes[1]);
      let dragging = null;
      sashEl.addEventListener("mousedown", (e) => {
        dragging = { x: e.clientX, y: e.clientY,
          p0: panes[0].getBoundingClientRect()[vert ? "height" : "width"] };
        e.preventDefault();
      });
      window.addEventListener("mousemove", (e) => {
        if(!dragging) return;
        const delta = vert ? (e.clientY - dragging.y) : (e.clientX - dragging.x);
        const total = (vert ? d.getBoundingClientRect().height : d.getBoundingClientRect().width) - 16;
        let nx = Math.max(40, Math.min(dragging.p0 + delta, total - (minPane || 40)));
        panes[0].style.flex = "0 0 " + Math.round(nx) + "px";
        panes[0].style.flexBasis = Math.round(nx) + "px";
      });
      window.addEventListener("mouseup", () => { dragging = null; });
    }
    return d;
  }
  if(k === "SCROLLFRAME"){
    const d = el("div","pscroll", n.id);
    d.style.overflow = "auto";
    if(n.props.HEIGHT) d.style.height = n.props.HEIGHT + "px";
    for(const c of n.children) d.appendChild(renderNode(c));
    return d;
  }
  if(k === "GRID"){
    const d = el("div","pgrid", n.id);
    d.style.display = "grid";
    d.style.gap = (n.props.SPACING ?? 4) + "px";
    for(const c of n.children){
      const cell = renderNode(c);
      if(c.props && c.props.ROW) cell.style.gridRow = c.props.ROW;
      if(c.props && c.props.COL) cell.style.gridColumn = c.props.COL;
      d.appendChild(cell);
    }
    return d;
  }
  if(k === "CANVAS"){
    const c = el("canvas","pcanvas", n.id);
    c.width = n.props.WIDTH || 300; c.height = n.props.HEIGHT || 200;
    c.style.background = "#111"; c.style.border = "1px solid #444";
    let ctx = null, drawing = false;
    const pos = (e)=>{ const r = c.getBoundingClientRect();
      return [Math.round(e.clientX - r.left), Math.round(e.clientY - r.top)]; };
    c.addEventListener("mousedown", (e)=>{ drawing = true; const [x,y] = pos(e);
      ctx = c.getContext("2d"); ctx.fillStyle = "#eee";
      ctx.fillRect(x-1, y-1, 3, 3);
      rpc({op:"event", wid:n.id, event:"CLICK", payload:{args:[x, y]}}); });
    c.addEventListener("mousemove", (e)=>{ if(!drawing) return;
      const [x,y] = pos(e); ctx.strokeStyle = "#eee"; ctx.lineTo(x, y);
      ctx.stroke(); });
    c.addEventListener("mouseup", ()=>{ drawing = false;
      rpc({op:"event", wid:n.id, event:"RELEASE", payload:{args:[]}}); });
    const replay = ()=>{
      const cx = c.getContext("2d");
      (n.props.draw || []).forEach(cmd=>{
        if(cmd.op === "clear"){ cx.clearRect(0, 0, c.width, c.height); return; }
        if(cmd.op === "rect"){
          cx.fillStyle = cmd.fill || "#888";
          cx.strokeStyle = cmd.outline || cmd.fill || "#888";
          cx.fillRect(cmd.x||0, cmd.y||0, cmd.w||0, cmd.h||0);
          cx.strokeRect(cmd.x||0, cmd.y||0, cmd.w||0, cmd.h||0);
        } else if(cmd.op === "circle"){
          cx.beginPath();
          cx.arc(cmd.x||0, cmd.y||0, cmd.r||4, 0, Math.PI*2);
          cx.fillStyle = cmd.fill || "#888"; cx.fill();
          cx.strokeStyle = cmd.outline || "#888"; cx.stroke();
        } else if(cmd.op === "line"){
          cx.beginPath(); cx.moveTo(cmd.x||0, cmd.y||0);
          cx.lineTo(cmd.w||0, cmd.h||0);
          cx.strokeStyle = cmd.outline || cmd.fill || "#888"; cx.stroke();
        } else if(cmd.op === "text"){
          cx.fillStyle = cmd.fill || "#eee";
          cx.fillText(cmd.text||"", cmd.x||0, cmd.y||0);
        }
      });
    };
    replay();
    return c;
  }
  if(k === "SLIDER"){
    const wrap = el("div","pslider", n.id);
    const r = document.createElement("input"); r.type = "range";
    r.min = n.props.MIN ?? 0; r.max = n.props.MAX ?? 100;
    r.value = n.props.VALUE ?? 0;
    r.onchange = ()=>rpc({op:"event", wid:n.id, event:"CHANGE",
      payload:{value:+r.value}});
    wrap.appendChild(r);
    const v = el("span","plbl"); v.textContent = String(r.value);
    r.oninput = ()=>{ v.textContent = r.value; };
    wrap.appendChild(v);
    return wrap;
  }
  if(k === "PROGRESS"){
    const wrap = el("div","pprogress", n.id);
    const bar = el("div","pbar");
    const max = n.props.MAX ?? 100, val = n.props.VALUE ?? 0;
    bar.style.width = Math.max(0, Math.min(100, val / max * 100)) + "%";
    wrap.appendChild(bar);
    return wrap;
  }
  if(k === "RADIO"){
    const lab = el("label","lbl", n.id);
    const rb = document.createElement("input");
    rb.type = "radio"; rb.name = n.props.GROUP || "radio"; rb.checked = !!n.checked;
    rb.onchange = ()=>rpc({op:"event", wid:n.id, event:"CLICK",
      payload:{checked: rb.checked}});
    lab.appendChild(rb);
    const t = document.createElement("span"); t.textContent = " " + (n.text||"");
    lab.appendChild(t);
    return lab;
  }
  if(k === "FILETREE"){
    const d = el("div","ptree", n.id);
    const root = el("div","ptree-row");
    root.textContent = "\\u25be " + (n.props.PATH || "/");
    d.appendChild(root);
    const box = el("div");
    (n.props._entries || []).forEach(e=>{
      const row = el("div","ptree-row");
      row.textContent = (e.endsWith("/") ? "\\u25b8 " : "  ") + e;
      row.style.paddingLeft = "18px";
      box.appendChild(row);
    });
    root.onclick = ()=>{ box.style.display =
      box.style.display === "none" ? "block" : "none"; };
    d.appendChild(box);
    return d;
  }
  if(k === "TOOLBUTTON"){
    const b = el("button", "tbtn", n.id);
    b.textContent = (ICONS[n.props.ICON] ? ICONS[n.props.ICON] + " " : "") + (n.text || "");
    b.title = n.props.TOOLTIP || n.text || n.id;
    b.onclick = async () => { await flushEdits(); rpc({op: "event", wid: n.id, event: "CLICK"}); };
    if(n.props.DISABLED) b.disabled = true;
    return b;
  }
  if(k === "SEPARATOR"){ return el("div","sep", n.id); }
  if(k === "SPACER"){ return el("div","spacer", n.id); }
  const d = el("div","lbl", n.id);
  d.textContent = "["+k+"]";
  return kids(d);
}

// ---- dialogs ----
let dlgKeyHandler = null;

function buildCalendar(sel, onpick){
  const box = el("div","pcal");
  let view = sel ? new Date(sel + "T12:00:00") : new Date();
  view = new Date(view.getFullYear(), view.getMonth(), 1);
  const head = el("div","pcal-head");
  const prev = el("span","pcal-nav"); prev.textContent = "\\u25c0";
  const label = el("span","pcal-label");
  const next = el("span","pcal-nav"); next.textContent = "\\u25b6";
  const grid = el("div","pcal-grid");
  function render(){
    label.textContent = view.toLocaleString("en",
      {month:"long", year:"numeric"});
    grid.textContent = "";
    ["S","M","T","W","T","F","S"].forEach(d => {
      const c = el("div","pcal-dow"); c.textContent = d; grid.appendChild(c); });
    const first = new Date(view.getFullYear(), view.getMonth(), 1);
    const days = new Date(view.getFullYear(), view.getMonth()+1, 0).getDate();
    for(let i=0; i<first.getDay(); i++)
      grid.appendChild(el("div","pcal-day pcal-empty"));
    for(let d=1; d<=days; d++){
      const c = el("div","pcal-day"); c.textContent = d;
      const iso = view.getFullYear() + "-" +
        String(view.getMonth()+1).padStart(2,"0") + "-" + String(d).padStart(2,"0");
      if(iso === sel) c.classList.add("pcal-sel");
      c.onclick = ()=>onpick(iso);
      grid.appendChild(c);
    }
  }
  prev.onclick = ()=>{ view = new Date(view.getFullYear(), view.getMonth()-1, 1); render(); };
  next.onclick = ()=>{ view = new Date(view.getFullYear(), view.getMonth()+1, 1); render(); };
  head.appendChild(prev); head.appendChild(label); head.appendChild(next);
  box.appendChild(head); box.appendChild(grid);
  render();
  return box;
}

function renderDialog(d){
  const host = document.getElementById("overlays");
  host.textContent = "";
  if(dlgKeyHandler){
    document.removeEventListener("keydown", dlgKeyHandler, true);
    dlgKeyHandler = null;
  }
  if(!d) return;
  dlgKeyHandler = (e)=>{
    if(!document.getElementById("dlgoverlay")) return;
    const tag = (e.target && e.target.tagName) || "";
    const tt = (e.target && e.target.type) || "";
    const isTextEntry = tag === "TEXTAREA" || tag === "SELECT" ||
      (tag === "INPUT" && !["radio","checkbox","button"].includes(tt));
    if(isTextEntry) return;
    const btns = [...document.querySelectorAll("#dlgoverlay .dlg .row .pbtn")];
    if(!btns.length) return;
    if(e.key === "Enter"){
      e.preventDefault();
      (btns.find(b=>b.textContent==="OK") || btns[btns.length-1]).click();
    } else if(e.key === "Escape"){
      e.preventDefault();
      const cancel = btns.find(b=>b.textContent.toUpperCase()==="CANCEL");
      if(cancel) cancel.click();
      else rpc({op:"dialog", value:null});
    }
  };
  document.addEventListener("keydown", dlgKeyHandler, true);
  const ov = el("div"); ov.id = "dlgoverlay";
  const box = el("div","dlg"+(d.type==="error"?" err":""));
  const tt = el("div","tt");
  const ttTitle = document.createElement("span");
  ttTitle.textContent = d.title || "";
  tt.appendChild(ttTitle);
  // Sizable dialogs (not small fixed notices) get a maximize/restore button.
  const MAXABLE = ["file", "font", "color", "date", "choice", "prompt", "number"];
  if (MAXABLE.includes(d.type)) {
    const mx = el("span", "dlgmax");
    mx.textContent = "\\u2922";
    mx.title = "Maximize";
    mx.onclick = () => {
      const on = !box.classList.contains("maxed");
      box.classList.toggle("maxed", on);
      mx.textContent = on ? "\\u2923" : "\\u2922";
      mx.title = on ? "Restore" : "Maximize";
    };
    tt.appendChild(mx);
  }
  box.appendChild(tt);
  const DLG_ICONS = {msg: "\\u2139\\uFE0F", error: "\\u26D4\\uFE0F",
                     confirm: "\\u2753", number: "\\u2753\\uFE0F",
                     color: "\\u{1F3A8}", font: "\\u{1F524}",
                     date: "\\u{1F4C5}", file: "\\u{1F4C4}"};
  if(d.message){
    const m = el("div","msg");
    if(DLG_ICONS[d.type]){ const ic = el("span","dlg-ic");
      ic.textContent = DLG_ICONS[d.type]; m.appendChild(ic); }
    const span = document.createElement("span");
    span.textContent = d.message; m.appendChild(span);
    box.appendChild(m);
  }
  const row = el("div","row");
  const btn = (label, val) => {
    const b = el("button","pbtn"); b.textContent = label;
    b.onclick = ()=>rpc({op:"dialog", value:val}); return b; };
  if(d.type === "msg" || d.type === "error"){
    row.appendChild(btn("OK", null));
  } else if(d.type === "confirm"){
    for(const b of d.buttons)
      row.appendChild(btn(b.toUpperCase(), b));
  } else if(d.type === "choice"){
    const radios = el("div","pchoice");
    (d.items||[]).forEach((it, i)=>{
      const lab = el("label","lbl");
      const r = document.createElement("input");
      r.type = "radio"; r.name = "dlgchoice"; r.value = i;
      r.checked = (i === (d.value ?? 0));
      lab.appendChild(r);
      const sp = document.createElement("span"); sp.textContent = " " + it;
      lab.appendChild(sp);
      radios.appendChild(lab);
    });
    box.appendChild(radios);
    row.appendChild(btn("Cancel", null));
    const ok = btn("OK", null);
    ok.onclick = ()=>{ const sel = radios.querySelector("input:checked");
      rpc({op:"dialog", value: (d.items && sel) ? d.items[+sel.value] : null}); };
    row.appendChild(ok);
  } else if(d.type === "number"){
    const inp = el("input","pe"); inp.type = "number";
    inp.value = d.value || "";
    if(d.min !== null && d.min !== undefined) inp.min = d.min;
    if(d.max !== null && d.max !== undefined) inp.max = d.max;
    inp.onkeydown = (e)=>{ if(e.key==="Enter")
      rpc({op:"dialog", value: inp.value}); };
    box.appendChild(inp);
    row.appendChild(btn("Cancel", null));
    const ok = btn("OK", null); ok.onclick = ()=>rpc({op:"dialog", value: inp.value});
    row.appendChild(ok);
    setTimeout(()=>inp.focus(), 50);
  } else if(d.type === "color"){
    const wrap = el("div","pcolor");
    const ci = document.createElement("input"); ci.type = "color";
    ci.value = /^#[0-9a-fA-F]{6}$/.test(d.value || "") ? d.value : "#ffffff";
    const tx = el("input","pe"); tx.type = "text"; tx.maxLength = 7;
    tx.value = ci.value; tx.style.width = "110px";
    ci.oninput = ()=> tx.value = ci.value;
    tx.onchange = ()=>{ if(/^#[0-9a-fA-F]{6}$/.test(tx.value)) ci.value = tx.value; };
    tx.onkeydown = (e)=>{ if(e.key==="Enter" &&
      /^#[0-9a-fA-F]{6}$/.test(tx.value)) rpc({op:"dialog", value: tx.value}); };
    wrap.appendChild(ci); wrap.appendChild(tx);
    const presets = el("div","pcolor-presets");
    ["#e74c3c","#e67e22","#f1c40f","#27ae60","#3498db","#9b59b6",
     "#34495e","#ffffff","#7f8c8d","#000000"].forEach(c=>{
      const s = el("span","pswatch"); s.style.background = c;
      s.title = c;
      s.onclick = ()=>{ ci.value = c; tx.value = c; };
      presets.appendChild(s);
    });
    wrap.appendChild(presets);
    box.appendChild(wrap);
    row.appendChild(btn("Cancel", null));
    const ok = btn("OK", null); ok.onclick = ()=>rpc({op:"dialog", value: tx.value});
    row.appendChild(ok);
  } else if(d.type === "font"){
    const [fn, fs] = String(d.value || "Consolas,12").split(",");
    const wrap = el("div","pfont");
    const fam = el("select","pe"); fam.style.marginRight = "8px";
    ["Consolas","Segoe UI","Arial","Tahoma","Courier New","Georgia",
     "Times New Roman","Verdana","Helvetica","Comic Sans MS"].forEach(f=>{
      const o = document.createElement("option"); o.value = f; o.textContent = f;
      if(f === (fn || "Consolas")) o.selected = true;
      fam.appendChild(o);
    });
    const size = el("select","pe");
    ["8","9","10","11","12","14","16","18","20","24","28","36"].forEach(s=>{
      const o = document.createElement("option"); o.value = s; o.textContent = s;
      if(s === String((fs||"12").trim())) o.selected = true;
      size.appendChild(o);
    });
    wrap.appendChild(fam); wrap.appendChild(size);
    const styles = el("div","pfont-styles");
    const mkc = (label, on) => { const lab = el("label","lbl");
      const c = document.createElement("input"); c.type = "checkbox";
      c.checked = !!on; lab.appendChild(c);
      const sp = document.createElement("span"); sp.textContent = " " + label;
      lab.appendChild(sp); return [lab, c]; };
    const [blab, bchk] = mkc("Bold"); const [ilab, ichk] = mkc("Italic");
    const [ulab, uchk] = mkc("Underline");
    styles.appendChild(blab); styles.appendChild(ilab); styles.appendChild(ulab);
    wrap.appendChild(styles);
    const preview = el("div","pfont-preview");
    const upd = ()=>{ preview.style.fontFamily = fam.value;
      preview.style.fontSize = size.value + "px";
      preview.style.fontWeight = bchk.checked ? "bold" : "normal";
      preview.style.fontStyle = ichk.checked ? "italic" : "normal";
      preview.style.textDecoration = uchk.checked ? "underline" : "none"; };
    fam.onchange = upd; size.onchange = upd;
    bchk.onchange = upd; ichk.onchange = upd; uchk.onchange = upd;
    preview.textContent = "AaBbCc 123 — PyBASIC";
    upd();
    wrap.appendChild(preview);
    box.appendChild(wrap);
    row.appendChild(btn("Cancel", null));
    const ok = btn("OK", null);
    ok.onclick = ()=>rpc({op:"dialog", value:{name: fam.value,
      size: +size.value, bold: bchk.checked, italic: ichk.checked,
      underline: uchk.checked}});
    row.appendChild(ok);
  } else if(d.type === "date"){
    let picked = /^\\d{4}-\\d{2}-\\d{2}$/.test(d.value || "") ? d.value : null;
    box.appendChild(buildCalendar(picked, (iso)=>{ picked = iso; }));
    row.appendChild(btn("Cancel", null));
    const ok = btn("OK", null); ok.onclick = ()=>rpc({op:"dialog", value: picked});
    row.appendChild(ok);
  } else if(d.type === "file"){
    const mode = d.mode || "open";
    const wrap = el("div","pfile");
    const crumb = el("div","pfile-path");
    const list = el("div","pfile-list");
    const nameInp = el("input","pe"); nameInp.style.flex = "1";
    if(mode === "dir") nameInp.placeholder = "(folder selected above)";
    const nameRow = el("div","pfile-namerow");
    if(mode !== "dir"){ nameRow.appendChild(nameInp); box.appendChild(nameRow); }
    const okBtn = btn(mode === "save" ? "Save" : "OK", null);
    const load = (p) => {
      rpc({op:"fs_list", path: p || ""}).then(r => {
        if(!r.ok){ crumb.textContent = "Cannot read: " + (r.error||p);
          list.textContent = ""; return; }
        curPath = r.path;
        crumb.textContent = r.path;
        list.textContent = "";
        if(r.parent){
          const up = el("div","pfile-item pfile-dir"); up.textContent = "\\u2196 ..";
          up.ondblclick = ()=>load(r.parent);
          list.appendChild(up);
        }
        (r.entries||[]).forEach(e => {
          const it = el("div","pfile-item" + (e[1] ? " pfile-dir" : ""));
          it.textContent = (e[1] ? "\\u{1F4C1} " : "\\u{1F4C4} ") + e[0];
          if(e[1]){
            it.ondblclick = ()=>load(r.path + "/" + e[0].replace(/\\/$/,""));
          } else {
            it.onclick = ()=>{ nameInp.value = e[0]; };
            it.ondblclick = ()=>{ nameInp.value = e[0]; okBtn.click(); };
          }
          list.appendChild(it);
        });
      });
    };
    okBtn.onclick = ()=>{
      const base = curPath || crumb.textContent || d.value || "";
      let out;
      if(mode === "dir") out = base;
      else if(mode === "save") out = nameInp.value
        ? (base + "/" + nameInp.value) : null;
      else out = nameInp.value ? (base + "/" + nameInp.value) : null;
      rpc({op:"dialog", value: out});
    };
    let curPath = d.value || null;
    box.appendChild(wrap); wrap.appendChild(crumb); wrap.appendChild(list);
    row.appendChild(btn("Cancel", null));
    row.appendChild(okBtn);
    load(d.value || "");
  } else if(d.multiline){
    const ta = el("textarea","pta"); ta.value = d.value||"";
    ta.style.height="100px"; box.appendChild(ta);
    row.appendChild(btn("Cancel", null));
    const ok = btn("OK", null); ok.onclick = ()=>rpc({op:"dialog", value: ta.value});
    row.appendChild(ok);
    setTimeout(()=>ta.focus(), 50);
  } else {
    const inp = el("input","pe");
    inp.value = d.value || "";
    if(d.password) inp.type = "password";
    inp.onkeydown = (e)=>{ if(e.key==="Enter") rpc({op:"dialog", value: inp.value}); };
    box.appendChild(inp);
    row.appendChild(btn("Cancel", null));
    const ok = btn("OK", null); ok.onclick = ()=>rpc({op:"dialog", value: inp.value});
    row.appendChild(ok);
    setTimeout(()=>inp.focus(), 50);
  }
  box.appendChild(row);
  ov.appendChild(box); host.appendChild(ov);
}

// hotkeys
document.addEventListener("keydown", (e)=>{
  if(e.key === "Escape" && openMenuId){
    openMenuId = null;
    menuPinned = null;
    document.querySelectorAll(".menu.open").forEach(x => x.classList.remove("open"));
  }
  if(e.key === "F5"){ e.preventDefault(); }
  let combo = null;
  if(e.key.startsWith("F") && e.key.length <= 3 && !e.ctrlKey && !e.altKey
     && e.key.length >= 2){
    combo = e.key.toUpperCase();
  } else if(e.ctrlKey || e.altKey){
    const k = (e.key || "").toUpperCase();
    if(k.length === 1 || ["ENTER","DELETE","BACKSPACE","UP","DOWN","LEFT","RIGHT"].includes(k)){
      combo = (e.ctrlKey?"CTRL+":"") + (e.altKey?"ALT+":"") +
              (e.shiftKey?"SHIFT+":"") + k;
    }
  }
  if(combo && hotkeysKnown.includes(combo)){
    e.preventDefault();
    rpc({op:"event", wid:null, event:"HOTKEY", payload:{combo}});
  }
});

// ---- delegated low-level events (bind_event family) ----
function closestWid(node){
  while (node && node !== document.body){
    if (node.dataset && node.dataset.wid) return node.dataset.wid;
    node = node.parentNode;
  }
  return null;
}
function sendBind(event, e){
  const wid = closestWid(e.target);
  if (!wid) return;
  const payload = {x: e.clientX || 0, y: e.clientY || 0,
      delta: e.deltaY || 0, button: e.button};
  rpc({op:"event", wid:wid, event:event, payload:payload});
}
document.addEventListener("contextmenu", e => { if (closestWid(e.target)){ e.preventDefault(); sendBind("RIGHT_CLICK", e); }});
document.addEventListener("dblclick", e => sendBind("DOUBLE_CLICK", e));
document.addEventListener("auxclick", e => { if (e.button === 1) sendBind("MIDDLE_CLICK", e); });
document.addEventListener("wheel", e => sendBind("WHEEL", e), {passive:true});
document.addEventListener("mousemove", debounce(e => sendBind("MOTION", e), 250));
document.addEventListener("focusin", e => sendBind("ENTER", e));
document.addEventListener("focusout", e => sendBind("LEAVE", e));

poll();
</script></body></html></body></html>
"""



# ----------------------------------------------------------------------------
# App / generic-widget API (help section 12.2) for the web backend.
# Every entry is handle-first: WEB_API["widget_enable"](be, h, ...) and is
# reachable both as gui.widget_enable(h, ...) (via the module proxy installed
# for web runs) and as h.widget_enable(...) (W.__getattr__ consults WEB_API).

WEB_API = {}


def _api(name):
    def deco(fn):
        WEB_API[name] = fn
        return fn
    return deco


def _wid_of(h):
    return h if isinstance(h, str) else getattr(h, "_wid", str(h))


def _node_of(be, h):
    return be.nodes.get(_wid_of(h))


def _w(be, wid):
    return W(be, wid)


def _setprop_locked(be, h, prop, value):
    n = _node_of(be, h)
    if n is not None:
        be.set_prop(n, str(prop).upper(), value)
        be.bump()


# -- enable / show / focus --------------------------------------------------
@_api("widget_enable")
def _api_widget_enable(be, h, flag=True):
    with be.cond:
        _setprop_locked(be, h, "DISABLED", not bool(flag))


@_api("widget_disable")
def _api_widget_disable(be, h):
    with be.cond:
        _setprop_locked(be, h, "DISABLED", True)


@_api("widget_is_enabled")
def _api_widget_is_enabled(be, h):
    n = _node_of(be, h)
    return bool(n is not None and not n["props"].get("DISABLED"))


@_api("widget_show")
def _api_widget_show(be, h):
    with be.cond:
        n = _node_of(be, h)
        if n is not None:
            n["visible"] = True
        be.bump()


@_api("widget_hide")
def _api_widget_hide(be, h):
    with be.cond:
        n = _node_of(be, h)
        if n is not None:
            n["visible"] = False
        be.bump()


@_api("widget_is_visible")
def _api_widget_is_visible(be, h):
    n = _node_of(be, h)
    return bool(n is not None and n["visible"] and n["kind"] != "WINDOW"
                or (n is not None and n["kind"] == "WINDOW" and n["visible"]))


@_api("widget_focus")
def _api_widget_focus(be, h):
    be.method(_wid_of(h), "WIDGET_FOCUS", (), {})


# -- appearance -------------------------------------------------------------
@_api("widget_tooltip")
def _api_widget_tooltip(be, h, text):
    with be.cond:
        _setprop_locked(be, h, "TOOLTIP", text)


@_api("widget_bgcolor")
def _api_widget_bgcolor(be, h, color):
    with be.cond:
        _setprop_locked(be, h, "BG", color)


@_api("widget_fgcolor")
def _api_widget_fgcolor(be, h, color):
    with be.cond:
        _setprop_locked(be, h, "FG", color)


@_api("widget_font")
def _api_widget_font(be, h, name, size):
    with be.cond:
        _setprop_locked(be, h, "FONT", [str(name), int(size)])


@_api("widget_refresh")
def _api_widget_refresh(be, h):
    be.with_cond(None)


@_api("widget_freeze")
def _api_widget_freeze(be, h):
    be.with_cond(None)


@_api("widget_thaw")
def _api_widget_thaw(be, h):
    be.with_cond(None)


@_api("widget_size")
def _api_widget_size(be, h, width=None, height=None):
    n = _node_of(be, h)
    if n is None:
        return (0, 0)
    if width is not None or height is not None:
        with be.cond:
            if width is not None:
                n["props"]["WIDTH"] = int(width)
            if height is not None:
                n["props"]["HEIGHT"] = int(height)
            be.bump()
    return (int(n["props"].get("WIDTH", 0)), int(n["props"].get("HEIGHT", 0)))


@_api("widget_position")
def _api_widget_position(be, h, x=None, y=None):
    return (0, 0)


@_api("widget_center_on_parent")
def _api_widget_center_on_parent(be, h):
    return None


@_api("widget_reparent")
def _api_widget_reparent(be, h, new_parent):
    be.add(new_parent, h)
    return None


@_api("widget_destroy")
def _api_widget_destroy(be, h):
    with be.cond:
        be.destroy(_wid_of(h))


@_api("widget_set_drop_target")
def _api_widget_set_drop_target(be, h, target):
    with be.cond:
        _setprop_locked(be, h, "DROP_TARGET", True)


@_api("widget_get_drop_target")
def _api_widget_get_drop_target(be, h):
    n = _node_of(be, h)
    return None if n is None else n["props"].get("DROP_TARGET")


# -- tree queries -----------------------------------------------------------
@_api("kind_matches")
def _api_kind_matches(be, h, kinds):
    n = _node_of(be, h)
    if n is None:
        return False
    if isinstance(kinds, str):
        kinds = [kinds]
    return n["kind"] in {str(k).upper() for k in kinds}


@_api("walk_widgets")
def _api_walk_widgets(be, h):
    out = []

    def rec(n):
        out.append(_w(be, n["id"]))
        for c in n["children"]:
            cn = be.nodes.get(c)
            if cn is not None:
                rec(cn)
    n = _node_of(be, h)
    if n is not None:
        rec(n)
    return out


@_api("find_widgets")
def _api_find_widgets(be, h, kind):
    kind = str(kind).upper()
    return [w for w in _api_walk_widgets(be, h)
            if w._node is not None and w._node["kind"] == kind]


@_api("widget_count")
def _api_widget_count(be, kind=None):
    if kind is None:
        return len(be.nodes)
    kind = str(kind).upper()
    return sum(1 for n in be.nodes.values() if n["kind"] == kind)


@_api("widget_kinds")
def _api_widget_kinds(be):
    return sorted({n["kind"] for n in be.nodes.values()})


# -- app ----------------------------------------------------------------
@_api("busy_cursor")
def _api_busy_cursor(be, on=True):
    return None


def _bind(be, h, event, cb):
    be.handlers[(_wid_of(h), str(event).upper())] = ("bind", cb)


@_api("bind_event")
def _api_bind_event(be, widget, event_name, callback):
    _bind(be, widget, event_name, callback)


@_api("unbind_event")
def _api_unbind_event(be, widget, event_name):
    be.handlers.pop((_wid_of(widget), str(event_name).upper()), None)


@_api("bind_enter")
def _api_bind_enter(be, w, cb):
    _bind(be, w, "ENTER", cb)


@_api("bind_leave")
def _api_bind_leave(be, w, cb):
    _bind(be, w, "LEAVE", cb)


@_api("bind_middle_click")
def _api_bind_middle_click(be, w, cb):
    _bind(be, w, "MIDDLE_CLICK", cb)


@_api("bind_motion")
def _api_bind_motion(be, w, cb):
    _bind(be, w, "MOTION", cb)


@_api("bind_mouse_wheel")
def _api_bind_mouse_wheel(be, w, cb):
    _bind(be, w, "WHEEL", cb)


@_api("bind_right_click")
def _api_bind_right_click(be, w, cb):
    _bind(be, w, "RIGHT_CLICK", cb)


# -- toolbar factories (imperative toolbar building) ------------------------
@_api("toolbar_add_button")
def _api_toolbar_add_button(be, h, label, callback=None, bitmap=None, icon=None):
    tb = _node_of(be, h)
    if tb is None:
        return None
    wid = "%s_btn%d" % (tb["id"], len(tb["children"]))
    with be.cond:
        be.register("BUTTON", wid, tb["id"])
        be.nodes[wid]["text"] = str(label)
        if icon:
            be.nodes[wid]["props"]["ICON"] = str(icon)
        be.bump()
    if callback:
        be.handlers[(wid, "CLICK")] = callback
    return wid


@_api("toolbar_add_separator")
def _api_toolbar_add_separator(be, h):
    tb = _node_of(be, h)
    if tb is None:
        return None
    wid = "%s_sep%d" % (tb["id"], len(tb["children"]))
    with be.cond:
        be.register("SEPARATOR", wid, tb["id"])
        be.bump()
    return wid


@_api("toolbar_add_toggle")
def _api_toolbar_add_toggle(be, h, label, callback=None, icon=None):
    wid = _api_toolbar_add_button(be, h, label, callback, None, icon)
    if wid is not None:
        be.handlers[(wid, "TOGGLE")] = callback
    return wid


# -- timers / app control ---------------------------------------------------
@_api("call_after")
def _api_call_after(be, fn, *args, **kwargs):
    return fn(*args, **kwargs)


@_api("call_later")
def _api_call_later(be, delay_ms, fn, *args, **kwargs):
    def fire():
        with be.cond:
            if be.quit:
                return
            try:
                fn(*args, **kwargs)
            except Exception as e:
                be._fail(e)
            be.bump()
    t = threading.Timer(max(0, int(delay_ms)) / 1000.0, fire)
    t.daemon = True
    t.start()
    return t


@_api("call_later_cancel")
def _api_call_later_cancel(be, timer):
    if timer is not None:
        timer.cancel()
    return None


@_api("run_on_idle")
def _api_run_on_idle(be, fn, *args, **kwargs):
    return _api_call_later(be, 0, fn, *args, **kwargs)


@_api("gui_yield")
def _api_gui_yield(be):
    return None


@_api("quit")
def _api_quit(be):
    be.with_cond(lambda: setattr(be, "quit", True))


@_api("bell")
def _api_bell(be):
    return None


@_api("cursor_position")
def _api_cursor_position(be):
    return (0, 0)


@_api("cursor_set")
def _api_cursor_set(be, x, y):
    return None


@_api("dpi_scale")
def _api_dpi_scale(be):
    return 1.0


@_api("scale")
def _api_scale(be, value):
    return value


@_api("screen_size")
def _api_screen_size(be):
    return (1920, 1080)


@_api("screen_work_area")
def _api_screen_work_area(be):
    return (0, 0, 1920, 1040)


@_api("theme_apply_dark")
def _api_theme_apply_dark(be, h=None, bg="#1e1e1e", fg="#d4d4d4"):
    with be.cond:
        _setprop_locked(be, h, "THEME", ["dark", bg, fg]) if h is not None else None


@_api("theme_apply_light")
def _api_theme_apply_light(be, h=None, bg="#ffffff", fg="#000000"):
    with be.cond:
        _setprop_locked(be, h, "THEME", ["light", bg, fg]) if h is not None else None


@_api("log_debug")
def _api_log_debug(be, msg, *a):
    print("[debug]", msg, *a)


@_api("log_info")
def _api_log_info(be, msg, *a):
    print("[info]", msg, *a)


@_api("log_warning")
def _api_log_warning(be, msg, *a):
    print("[warning]", msg, *a)


@_api("log_error")
def _api_log_error(be, msg, *a):
    print("[error]", msg, *a)


def _api_lookup(name):
    """Return the WEB_API function wrapped to inject the active backend, or None."""
    fn = WEB_API.get(name)
    if fn is None:
        return None
    be = _ACTIVE_BACKEND[0]
    if be is None:
        return None

    def call(*args, **kwargs):
        return fn(be, *args, **kwargs)
    return call


_ACTIVE_BACKEND = [None]


def install_web_module_proxy(backend):
    """Replace sys.modules["gui"] with a proxy so `IMPORT gui` and gui.<name>
    resolve WEB_API entries first, then fall back to the real module."""
    import sys as _sys
    import types as _types
    current = _sys.modules.get("gui")
    real = getattr(current, "_webgui_real_module", current)
    _ACTIVE_BACKEND[0] = backend
    proxy = _types.ModuleType("gui")
    proxy.__doc__ = real.__doc__
    proxy.__package__ = "gui"
    proxy.__loader__ = getattr(real, "__loader__", None)
    proxy.__spec__ = getattr(real, "__spec__", None)

    def _mod_getattr(name):
        fn = _api_lookup(name)
        if fn is not None:
            return fn
        return getattr(real, name)
    proxy.__dict__["__getattr__"] = _mod_getattr
    proxy.__dict__["_webgui_real_module"] = real
    _sys.modules["gui"] = proxy
    return real


def restore_gui_module(real):
    import sys as _sys
    _sys.modules["gui"] = real
    _ACTIVE_BACKEND[0] = None


# ----------------------------------------------------------------------------
# HTTP server

class _Handler(http.server.BaseHTTPRequestHandler):
    backend = None
    timeout = 60  # dead-socket protection: don't hold a thread forever
    MAX_BODY = 32 * 1024 * 1024

    def log_message(self, fmt, *args):
        pass

    def _json(self, obj, status=200):
        try:
            body = json.dumps(obj, default=str).encode("utf-8")
        except Exception as e:
            body = json.dumps({"ok": False,
                               "error": "serialization failed: %s" % e}).encode()
            status = 500
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, OSError):
            self.close_connection = True

    def _send_bytes(self, body, ctype, status=200, cache=None):
        try:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            if cache:
                self.send_header("Cache-Control", cache)
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, OSError):
            self.close_connection = True

    def do_GET(self):
        try:
            self._do_get()
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception as e:
            try:
                self._json({"ok": False,
                            "error": "%s: %s" % (type(e).__name__, e)}, 500)
            except Exception:
                self.close_connection = True

    def _do_get(self):
        if self.path == "/" or self.path.startswith("/index"):
            self._send_bytes(SHELL_HTML.encode("utf-8"), "text/html; charset=utf-8")
            return
        if self.path.startswith("/monaco/"):
            self._serve_monaco()
            return
        if self.path.startswith("/poll"):
            try:
                seq = int(self.path.split("seq=")[1].split("&")[0])
            except (IndexError, ValueError):
                seq = 0
            be = self.backend
            deadline = time.time() + 15
            with be.cond:
                while be.seq <= seq and not be.quit and time.time() < deadline:
                    be.cond.wait(0.5)
                self._json(be.snapshot())
            return
        self.send_response(404)
        self.end_headers()

    _MONACO_MIME = {".js": "text/javascript", ".css": "text/css",
                    ".ttf": "font/ttf", ".woff": "font/woff",
                    ".woff2": "font/woff2", ".svg": "image/svg+xml",
                    ".html": "text/html"}

    def _serve_monaco(self):
        base = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                            "tools", "monaco"))
        rel = self.path[len("/monaco/"):].split("?")[0]
        path = os.path.normpath(os.path.join(base, rel))
        if not path.startswith(base + os.sep) or not os.path.isfile(path):
            self._send_bytes(b"not found", "text/plain; charset=utf-8", 404)
            return
        ext = os.path.splitext(path)[1].lower()
        try:
            with open(path, "rb") as f:
                body = f.read()
        except OSError:
            self._send_bytes(b"not readable", "text/plain; charset=utf-8", 404)
            return
        self._send_bytes(body, self._MONACO_MIME.get(ext, "application/octet-stream"),
                         cache="max-age=86400")

    def do_POST(self):
        try:
            self._do_post()
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception as e:
            try:
                self._json({"ok": False,
                            "error": "%s: %s" % (type(e).__name__, e)}, 500)
            except Exception:
                self.close_connection = True

    def _do_post(self):
        if self.path != "/rpc":
            self.send_response(404)
            self.end_headers()
            return
        try:
            n = int(self.headers.get("Content-Length", "0") or 0)
        except ValueError:
            n = 0
        if n < 0 or n > self.MAX_BODY:
            self._json({"ok": False, "error": "request body too large"}, 413)
            return
        try:
            msg = json.loads(self.rfile.read(n).decode("utf-8")) if n > 0 else {}
        except Exception as e:
            self._json({"ok": False, "error": str(e)}, 400)
            return
        if not isinstance(msg, dict):
            self._json({"ok": False, "error": "payload must be a JSON object"}, 400)
            return
        be = self.backend
        op = msg.get("op")
        if op == "fs_list":
            self._json(self._fs_list(str(msg.get("path") or "")))
            return
        with be.cond:
            if op == "dialog":
                be.resolve_dialog(msg.get("value"))
            elif op == "event":
                resp = be.run_event(msg.get("wid"), msg.get("event", ""),
                                    msg.get("payload") or {})
                resp["seq"] = be.seq
                self._json(resp)
                return
            self._json(be.snapshot())

    @staticmethod
    def _fs_list(raw):
        """Directory listing for the web file dialog (loopback-local app)."""
        pth = os.path.expanduser(raw.strip())
        if not pth:
            pth = os.getcwd()
        if os.path.isfile(pth):
            pth = os.path.dirname(pth) or "/"
        if not os.path.isdir(pth):
            return {"ok": False, "error": "not a directory: %s" % pth}
        dirs, files = [], []
        try:
            for name in os.listdir(pth):
                full = os.path.join(pth, name)
                try:
                    if os.path.isdir(full):
                        dirs.append([name + "/", True])
                    else:
                        files.append([name, False])
                except OSError:
                    continue
        except OSError as e:
            return {"ok": False, "error": str(e)}
        key = lambda e: e[0].lower()
        parent = os.path.dirname(pth) or None
        return {"ok": True, "path": pth, "parent": parent,
                "entries": sorted(dirs, key=key) + sorted(files, key=key)}


def start_server(backend, port=0):
    class _Srv(http.server.ThreadingHTTPServer):
        daemon_threads = True
        allow_reuse_address = True

    handler = type("H", (_Handler,), {"backend": backend})
    try:
        srv = _Srv(("127.0.0.1", port), handler)
    except OSError as e:
        raise RuntimeError("could not bind web UI to 127.0.0.1:%d (%s). "
                           "Close the program using that port or set "
                           "PYBASIC_PORT to a free port." % (port, e)) from e
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, "http://127.0.0.1:%d" % srv.server_address[1]


# ----------------------------------------------------------------------------
# Entry point

def run_web_gui(source, filename="<gui>", open_browser=True, block=True):
    """Run a GUI script with the HTML/JS backend.

    block=False makes this embeddable/testable: RUN() becomes a no-op and the
    function returns the backend (with .url/.srv) for driving /rpc directly.
    """
    import gui as _maybe_proxy
    import basic

    real = getattr(_maybe_proxy, "_webgui_real_module", _maybe_proxy)
    basic._chdir_to_script(filename)
    be = WebBackend()
    be.block_run = bool(block)
    be.open_browser = bool(open_browser)
    real._WEB = be
    real_mod = install_web_module_proxy(be)
    try:
        srv, url = start_server(be)
        be.srv, be.url = srv, url
        print("PyBASIC web UI: %s  (backend=web, script=%s)" % (url, filename))
        if open_browser:
            threading.Timer(0.5, lambda: webbrowser.open(url)).start()
        real._run_gui_common(source, filename)
    finally:
        if block:
            real._WEB = None
            restore_gui_module(real)
            if be.srv is not None:
                be.srv.shutdown()
    return be
