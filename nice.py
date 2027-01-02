"""nice.py — NiceGUI front end for the PyBASIC GUI dialect.

Instead of a hand-rolled HTML/JS shell, the declarative widget tree that the
CREATE preprocessor builds is rendered with NiceGUI (FastAPI + Quasar).

    SET PYBASIC_GUI=nice
    python basic.py examples/demogui.txt

Everything else is reused from the web backend: webgui.WebBackend owns the
widget tree, the event dispatch and the dialog protocol; webgui's module
proxy provides the widget handles (W) and the gui.<fn> API surface.  This
module only mirrors the backend tree into NiceGUI elements and routes
browser events back through backend.run_event().
"""

import os
import threading


# ---------------------------------------------------------------------------
# entry point

def run_nice_gui(source, filename="<gui>", open_browser=True, block=True):
    """Run a GUI script with the NiceGUI backend."""
    import gui as _maybe_proxy
    import basic
    import webgui

    real = getattr(_maybe_proxy, "_webgui_real_module", _maybe_proxy)
    basic._chdir_to_script(filename)
    be = webgui.WebBackend()
    be.block_run = bool(block)
    be.open_browser = bool(open_browser)
    real._WEB = be
    real_mod = webgui.install_web_module_proxy(be)

    port = int(os.environ.get("PYBASIC_NICE_PORT", "0") or 0)

    # The interpreter runs on a worker thread (RUN blocks there until quit);
    # NiceGUI/uvicorn owns the calling thread.
    th = threading.Thread(
        target=lambda: real._run_gui_common(source, filename), daemon=True)
    th.start()

    from nicegui import ui
    _mount(be, ui)
    try:
        import socket
        if port == 0:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.bind(("127.0.0.1", 0))
                port = s.getsockname()[1]
        url = "http://127.0.0.1:%d" % port
        be.url = url
        print("PyBASIC NiceGUI UI: %s  (backend=nice, script=%s)" % (url, filename))
        ui.run(host="127.0.0.1", port=port, title="PyBASIC",
               reload=False, show=False, favicon="*")
    finally:
        webgui.restore_gui_module(real)
        real._WEB = None
    return be


# ---------------------------------------------------------------------------
# page

def _mount(be, ui):
    """Build the NiceGUI page that mirrors the backend tree."""

    @ui.page("/")
    def index():
        mw = ui.column().classes("w-full min-h-screen p-2")
        state = {"struct": None, "els": {}, "dialog": None}

        def rebuild():
            mw.clear()
            state["els"] = {}
            for wid in be.win_order:
                if wid in be.nodes:
                    _build(mw, wid, state, ui, be)

        def apply_all():
            for wid, el in state["els"].items():
                n = be.nodes.get(wid)
                if n is not None:
                    _apply(ui, be, el, n, wid)

        def sync():
            try:
                sig = tuple((w, be.nodes[w]["kind"]) for w in be.win_order
                            if w in be.nodes)
                nsig = (sig, len(be.nodes))
                if nsig != state["struct"]:
                    state["struct"] = nsig
                    rebuild()
                apply_all()
                _sync_dialog(ui, be, state)
            except Exception:
                import traceback
                traceback.print_exc()

        ui.timer(0.2, sync)
        ui.keyboard(on_key=lambda e: _on_key(be, e))


# -- structural builders ----------------------------------------------------
# children of a node are widget-ID strings into be.nodes

def _build(parent_slot, wid, state, ui, be):
    n = be.nodes.get(wid)
    if n is None:
        return
    with parent_slot:
        _build_inner(wid, state, ui, be)


def _build_inner(wid, state, ui, be):
    n = be.nodes[wid]
    kind = n["kind"]
    els = state["els"]

    if kind == "WINDOW":
        card = ui.column().classes("w-full p-0 m-0").style(
            "border:1px solid #444; border-radius:8px; overflow:hidden;"
            "background:#252526; margin-bottom:12px")
        els[wid] = card
        title = n["props"].get("TITLE") or n["text"] or wid
        bar = ui.row().classes("w-full items-center justify-between px-3 py-1").style("background:#333")
        ui.label(str(title))
        ui.button(icon="close", on_click=lambda w=wid: be.run_event(w, "CLOSE", {})).props("flat dense")
        body = ui.column().classes("w-full p-2 gap-2")
        for cid in n["children"]:
            _build(body, cid, state, ui, be)
        return

    if kind in ("VBOX", "FORM", "GRID", "PANEL"):
        col = ui.column().classes("w-full gap-2")
        els[wid] = col
        for cid in n["children"]:
            _build(col, cid, state, ui, be)
        return

    if kind == "SCROLLFRAME":
        sc = ui.scroll_area().classes("w-full")
        els[wid] = sc
        for cid in n["children"]:
            _build(sc, cid, state, ui, be)
        return

    if kind == "HBOX":
        row = ui.row().classes("w-full items-center gap-2 flex-wrap")
        els[wid] = row
        for cid in n["children"]:
            _build(row, cid, state, ui, be)
        return

    if kind == "SPLITTER":
        kids = n["children"]
        sp = ui.splitter(value=int(n["props"].get("SASH") or 30)).classes("w-full")
        els[wid] = sp
        with sp.before:
            if kids:
                _build(sp.before, kids[0], state, ui, be)
        with sp.after:
            if len(kids) > 1:
                _build(sp.after, kids[1], state, ui, be)
        return

    if kind == "MENUBAR":
        els[wid] = None
        for cid in n["children"]:
            c = be.nodes.get(cid)
            if c is None:
                continue
            items = c["props"].get("items") or []
            label = c["props"].get("TITLE") or c["text"] or c["id"]
            with ui.button(str(label)).props("flat dense"):
                with ui.menu():
                    for it in items:
                        if it[0] == "-":
                            ui.separator()
                            continue
                        txt = it[0]
                        accel = (" (" + it[2] + ")") if len(it) > 2 and it[2] else ""
                        ui.menu_item(str(txt) + accel,
                                     on_click=lambda i=it, w=c["id"]: _menu_pick(be, w, i))
        return

    if kind == "TOOLBAR":
        row = ui.row().classes("w-full items-center gap-1 px-1 py-1").style(
            "border-bottom:1px solid #444")
        els[wid] = row
        for cid in n["children"]:
            _build(row, cid, state, ui, be)
        return

    if kind == "SEPARATOR":
        ui.separator()
        return

    if kind == "SPACER":
        ui.space()
        return

    if kind == "NOTEBOOK":
        pages = n["children"]
        tabs = ui.tabs().classes("w-full")
        panels = ui.tab_panels(tabs, value=0).classes("w-full")
        els[wid] = panels
        if pages:
            sel = int(n["props"].get("selected") or 0)
            sel = min(max(sel, 0), len(pages) - 1)
            tab_els = []
            with tabs:
                for i, pid in enumerate(pages):
                    p = be.nodes.get(pid) or {"props": {}, "text": ""}
                    name = p["props"].get("TITLE") or p["text"] or ("tab%d" % i)
                    tab_els.append(ui.tab(str(name)))
            panels.value = tab_els[sel]
            for i, pid in enumerate(pages):
                p = be.nodes.get(pid) or {"children": []}
                with panels:
                    with ui.tab_panel(tab_els[i]).classes("w-full"):
                        col = ui.column().classes("w-full gap-2")
                        for cid in p["children"]:
                            _build(col, cid, state, ui, be)
            tabs.on_value_change(lambda e, w=wid: be.run_event(
                w, "CHANGE", {"index": _tab_index(tab_els, e.value)}))
        return

    if kind == "STATUS_BAR":
        lab = ui.label("").classes("w-full text-sm opacity-70 px-2 py-1").style(
            "border-top:1px solid #444")
        els[wid] = lab
        return

    if kind == "LABEL":
        lab = ui.label("").classes("whitespace-pre-wrap")
        els[wid] = lab
        return

    if kind == "HYPERLINK":
        els[wid] = ui.link("", "https://example.com").classes("text-blue-400")
        return

    if kind == "IMAGE":
        els[wid] = ui.image("").classes("max-w-full")
        return

    if kind == "BUTTON":
        txt = n["text"] or n["props"].get("TITLE") or wid
        icon = n["props"].get("ICON")
        if icon:
            b = ui.button(str(txt), icon=_md_icon(icon),
                          on_click=lambda w=wid: be.run_event(w, "CLICK", {}))
        else:
            b = ui.button(str(txt),
                          on_click=lambda w=wid: be.run_event(w, "CLICK", {}))
        els[wid] = b
        return

    if kind in ("ENTRY", "SEARCH"):
        inp = ui.input(value="", on_change=lambda e, w=wid: _changed(be, w, e))
        inp.classes("w-64")
        els[wid] = inp
        return

    if kind in ("TEXTAREA", "EDITOR", "RICHTEXT"):
        ta = ui.textarea(value="", on_change=lambda e, w=wid: _changed(be, w, e))
        if kind == "EDITOR":
            ta.classes("font-mono")
        els[wid] = ta
        return

    if kind == "CHECKBOX":
        cb = ui.checkbox("", value=False,
                         on_change=lambda e, w=wid: be.run_event(
                             w, "CLICK", {"checked": bool(e.value)}))
        els[wid] = cb
        return

    if kind == "RADIO":
        rg = ui.radio([], value=None,
                      on_change=lambda e, w=wid: be.run_event(
                          w, "CLICK", {"checked": e.value}))
        els[wid] = rg
        return

    if kind in ("COMBOBOX", "CHOICE"):
        sel = ui.select(options=[], value=None,
                        on_change=lambda e, w=wid: be.run_event(
                            w, "CHANGE", {"sel": [_opt_index(e, e.value)]}))
        sel.classes("w-48")
        els[wid] = sel
        return

    if kind == "LISTBOX":
        lb = ui.select(options=[], value=None, multiple=False,
                       on_change=lambda e, w=wid: be.run_event(
                           w, "SELECT", {"sel": [_opt_index(e, e.value)]}))
        lb.classes("w-full min-w-64")
        els[wid] = lb
        return

    if kind == "SPINBOX":
        sp = ui.number(value=0, min=0, max=100,
                       on_change=lambda e, w=wid: _changed(be, w, e))
        els[wid] = sp
        return

    if kind == "SLIDER":
        sl = ui.slider(min=0, max=100, value=0,
                       on_change=lambda e, w=wid: _changed(be, w, e))
        els[wid] = sl
        return

    if kind == "PROGRESS":
        pg = ui.linear_progress(value=0).classes("w-64")
        els[wid] = pg
        return

    if kind in ("DATEPICKER", "CALENDAR"):
        dp = ui.date(value="", on_change=lambda e, w=wid: _changed(be, w, e))
        els[wid] = dp
        return

    if kind == "TIMEPICKER":
        tp = ui.time(value="", on_change=lambda e, w=wid: _changed(be, w, e))
        els[wid] = tp
        return

    if kind in ("TABLE", "DATAGRID"):
        tb = ui.table(columns=[], rows=[]).classes("w-full")
        els[wid] = tb
        return

    if kind in ("TREEVIEW", "FILETREE"):
        box = ui.column().classes("w-full")
        els[wid] = box
        return

    if kind == "WEBVIEW":
        els[wid] = ui.html("")
        return

    if kind == "CANVAS":
        els[wid] = ui.interactive_image("")
        return

    # unknown kind: labelled placeholder container
    box = ui.column().classes("w-full")
    ui.label("[%s]" % kind).classes("opacity-40 text-xs")
    els[wid] = box
    for cid in n["children"]:
        _build(box, cid, state, ui, be)


def _tab_index(tab_els, value):
    for i, t in enumerate(tab_els):
        if getattr(value, "id", None) == t.id:
            return i
    return 0


def _opt_index(e, value):
    opts = getattr(e, "options", None)
    if isinstance(opts, dict):
        for i, k in enumerate(opts.keys()):
            if k == value or opts[k] == value:
                return i
        return 0
    if isinstance(opts, list):
        try:
            return opts.index(value)
        except ValueError:
            return 0
    return 0


def _menu_pick(be, menu_wid, item):
    be.run_event(menu_wid, "MENUITEM", {"label": item[0]})


def _changed(be, wid, e):
    v = e.value
    if isinstance(v, float) and float(v).is_integer():
        v = int(v)
    be.run_event(wid, "CHANGE", {"text": "" if v is None else str(v),
                                 "value": v})


def _on_key(be, e):
    try:
        kd = e.action.keydown
    except Exception:
        return
    parts = []
    if kd.ctrl:
        parts.append("CTRL")
    if getattr(kd, "alt", False):
        parts.append("ALT")
    key = (kd.key or "").upper()
    if key.startswith("KEY_"):
        key = key[4:]
    combo = "+".join(parts + [key])
    for pat, cb in list(be.hotkeys.items()):
        if _combo_match(pat.upper(), combo):
            try:
                cb()
            except Exception:
                pass


def _combo_match(pat, combo):
    ps = [x for x in pat.split("+") if x]
    cs = [x for x in combo.split("+") if x]
    if not ps or not cs:
        return False
    return ps[-1] == cs[-1] and set(ps[:-1]).issubset(set(cs[:-1]))


def _md_icon(name):
    m = {"new": "note_add", "open": "folder_open", "save": "save",
         "find": "search", "goto": "arrow_forward", "refresh": "refresh",
         "check": "check_circle", "run": "play_arrow", "stop": "stop",
         "help": "help", "undo": "undo", "redo": "redo", "back": "arrow_back",
         "forward": "arrow_forward", "home": "home", "plus": "add",
         "minus": "remove", "info": "info", "warning": "warning",
         "error": "block", "print": "print", "copy": "content_copy",
         "cut": "content_cut", "paste": "content_paste", "up": "arrow_upward",
         "down": "arrow_downward", "left": "arrow_back", "right": "arrow_forward",
         "exit": "exit_to_app", "wrap": "sync"}
    return m.get(str(name), "circle")


# -- property application ---------------------------------------------------

def _apply(ui, be, el, n, wid):
    try:
        _apply_inner(ui, be, el, n, wid)
    except Exception:
        pass


def _win_of(be, wid):
    cur = be.nodes.get(wid)
    while cur is not None and cur["parent"]:
        cur = be.nodes.get(cur["parent"])
    return cur["id"] if cur is not None else None


def _apply_inner(ui, be, el, n, wid):
    kind = n["kind"]
    props = n["props"]
    w = _win_of(be, wid)
    vis = bool(n["visible"]) and (w is None or be.nodes[w]["visible"])
    if kind == "WINDOW":
        el.set_visibility(bool(n["visible"]))
        return
    try:
        el.set_visibility(vis)
    except Exception:
        pass

    if kind in ("LABEL",):
        txt = n["text"] or ""
        if el.text != txt:
            el.set_text(txt)
        if props.get("FG"):
            el.style("color:" + str(props["FG"]))
        return
    if kind == "STATUS_BAR":
        txt = n["text"] or ""
        if el.text != txt:
            el.set_text(txt)
        return
    if kind in ("ENTRY", "SEARCH"):
        txt = n["text"] or ""
        if str(el.value or "") != txt:
            el.set_value(txt)
        if props.get("PLACEHOLDER"):
            el.props(placeholder=str(props["PLACEHOLDER"]))
        return
    if kind in ("TEXTAREA", "EDITOR", "RICHTEXT"):
        txt = n["text"] or ""
        if str(el.value or "") != txt:
            el.set_value(txt)
        return
    if kind == "CHECKBOX":
        el.set_text(" " + (n["text"] or ""))
        if bool(el.value) != bool(n["checked"]):
            el.set_value(bool(n["checked"]))
        return
    if kind in ("COMBOBOX", "CHOICE", "LISTBOX"):
        items = props.get("items") or []
        labels = [it[0] if isinstance(it, list) else str(it) for it in items]
        if list(el.options or []) != labels:
            el.options = labels
            el.update()
        sel = n["sel"] or []
        if sel and isinstance(sel[0], int) and 0 <= sel[0] < len(labels):
            want = labels[sel[0]]
            if el.value != want:
                el.set_value(want)
        return
    if kind == "SPINBOX":
        want = props.get("VALUE", 0)
        try:
            want = float(want)
        except (TypeError, ValueError):
            want = 0
        if float(el.value or 0) != want:
            el.set_value(want)
        if "MIN" in props:
            el.props(min=props["MIN"])
        if "MAX" in props:
            el.props(max=props["MAX"])
        return
    if kind == "SLIDER":
        want = float(props.get("VALUE", 0) or 0)
        if float(el.value or 0) != want:
            el.set_value(want)
        if "MIN" in props:
            el.props(min=props["MIN"])
        if "MAX" in props:
            el.props(max=props["MAX"])
        return
    if kind == "PROGRESS":
        want = float(props.get("VALUE", 0) or 0)
        el.set_value(max(0.0, min(1.0, want / 100.0)))
        return
    if kind in ("DATEPICKER", "CALENDAR", "TIMEPICKER"):
        want = str(props.get("VALUE") or "")
        if str(el.value or "") != want:
            el.set_value(want)
        return
    if kind == "TABLE":
        cols = props.get("COLUMNS") or []
        rows = props.get("ROWS") or []
        qcols = [{"name": "c%d" % i, "label": str(c), "field": "c%d" % i}
                 for i, c in enumerate(cols)]
        qrows = [{"c%d" % i: (str(c) if i < len(r) else "")
                  for i, c in enumerate(r)} for r in rows]
        if el.columns != qcols or el.rows != qrows:
            el.columns = qcols
            el.rows = qrows
            el.update()
        return
    if kind == "DATAGRID":
        cells = props.get("CELLS") or []
        if cells:
            cols = [{"name": "c%d" % i, "label": str(c), "field": "c%d" % i}
                    for i, c in enumerate(cells[0])]
            rows = [{"c%d" % i: ("" if c is None else str(c))
                     for i, c in enumerate(r)} for r in cells[1:]]
            if el.columns != cols or el.rows != rows:
                el.columns = cols
                el.rows = rows
                el.update()
        return
    if kind == "HYPERLINK":
        el.set_text(n["text"] or "")
        u = props.get("URL") or "https://example.com"
        if el._props.get("href") != u:
            el._props["href"] = u
            el.update()
        return
    if kind == "IMAGE":
        src = props.get("SOURCE") or props.get("PATH") or ""
        if src and el._props.get("src") != src:
            el._props["src"] = src
            el.update()
        return
    if kind == "WEBVIEW":
        html = props.get("HTML")
        if html and el.content != html:
            el.content = html
            el.update()
        return


# ---------------------------------------------------------------------------
# dialogs (backend.pending -> NiceGUI overlay)

def _sync_dialog(ui, be, state):
    spec = be.pending
    if spec is None:
        if state["dialog"] is not None:
            try:
                state["dialog"].delete()
            except Exception:
                pass
            state["dialog"] = None
        return
    if state["dialog"] is not None:
        return
    state["dialog"] = _make_dialog(ui, be, spec)


def _make_dialog(ui, be, spec):
    t = spec.get("type")
    with ui.card().style("position:fixed; top:20%; left:50%; transform:translateX(-50%);"
                         " z-index:9999; min-width:340px; max-width:560px;"
                         " box-shadow:0 12px 40px rgba(0,0,0,.6)") as card:
        ui.label(str(spec.get("title") or "")).classes("font-bold text-lg")
        msg = spec.get("message")
        if msg:
            ui.label(str(msg)).classes("whitespace-pre-wrap")

        def done(v):
            be.resolve_dialog(v)
            try:
                card.delete()
            except Exception:
                pass

        if t in ("msg", "error"):
            ui.button("OK", on_click=lambda: done(True))
        elif t == "confirm":
            btns = spec.get("buttons") or ["ok", "cancel"]
            with ui.row():
                for b in btns:
                    ui.button(str(b).upper(), on_click=lambda b=b: done(str(b)))
        elif t == "prompt":
            val = ui.input(value=str(spec.get("value") or ""))
            ui.button("OK", on_click=lambda: done(val.value or ""))
            ui.button("Cancel", on_click=lambda: done(None))
        elif t == "choice":
            items = spec.get("items") or []
            pick = {"v": None}
            for it in items:
                ui.radio(str(it), val=None,
                         on_change=lambda e, i=it: pick.update(v=i)).classes("w-full")
            ui.button("OK", on_click=lambda: done(pick["v"]))
            ui.button("Cancel", on_click=lambda: done(None))
        elif t == "number":
            val = ui.number(value=float(spec.get("value") or 0),
                            min=spec.get("min"), max=spec.get("max"))
            ui.button("OK", on_click=lambda: done(val.value))
            ui.button("Cancel", on_click=lambda: done(None))
        elif t == "color":
            val = ui.input(value=str(spec.get("value") or "#ffffff"))
            ui.button("OK", on_click=lambda: done(val.value))
            ui.button("Cancel", on_click=lambda: done(None))
        elif t == "font":
            name = ui.input(value=str(spec.get("value") or "Consolas,12").split(",")[0])
            size = ui.number(value=12)
            ui.button("OK", on_click=lambda: done({"name": name.value or "Consolas",
                                                   "size": size.value or 12,
                                                   "bold": False, "italic": False,
                                                   "underline": False}))
            ui.button("Cancel", on_click=lambda: done(None))
        elif t == "date":
            val = ui.date(value=str(spec.get("value") or ""))
            ui.button("OK", on_click=lambda: done(val.value or ""))
            ui.button("Cancel", on_click=lambda: done(None))
        elif t == "file":
            ui.label("Type a file path below.")
            val = ui.input(value=str(spec.get("value") or ""))
            ui.button("OK", on_click=lambda: done(val.value or ""))
            ui.button("Cancel", on_click=lambda: done(None))
        else:
            ui.button("OK", on_click=lambda: done(True))
    return card
