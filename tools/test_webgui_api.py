"""API-surface test for the web backend: every widget kind, method,
property getter/setter, event and dialog is exercised in-process against
the live HTTP bridge.

    python tools/test_webgui_api.py
"""
import os
import sys
import threading
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))

try:
    import mockwx  # noqa: F401
except ImportError:
    pass

GUI_SOURCE = 'CREATE WINDOW main\n    TITLE = "API sweep"\n    WIDTH = 900\n    HEIGHT = 650\n    CREATE MENUBAR mb\n        CREATE MENU mfile\n            TITLE = "File"\n            ITEMS = [["New", m_new], ["Save", m_save, "CTRL+S"]]\n        END CREATE\n        CREATE MENU mhelp\n            TITLE = "Help"\n            ITEMS = [["About", m_about]]\n        END CREATE\n    END CREATE\n    CREATE TOOLBAR tb\n        CREATE BUTTON tb1\n            TEXT = "T1"\n            ICON = "new"\n        END CREATE\n        CREATE SEARCH tsearch\n        END CREATE\n    END CREATE\n    CREATE VBOX root\n        CREATE HBOX row1\n            CREATE LABEL lab\n                TEXT = "Label"\n            END CREATE\n            CREATE ENTRY ent\n                TEXT = "hello"\n            END CREATE\n            CREATE CHECKBOX chk\n                TEXT = "Check"\n            END CREATE\n            CREATE RADIO rad1\n                TEXT = "R1"\n                GROUP = "g"\n            END CREATE\n            CREATE RADIO rad2\n                TEXT = "R2"\n                GROUP = "g"\n            END CREATE\n        END CREATE\n        CREATE HBOX row2\n            CREATE SLIDER sld\n                MIN = 0\n                MAX = 100\n                VALUE = 25\n            END CREATE\n            CREATE PROGRESS prg\n                VALUE = 40\n            END CREATE\n            CREATE SPINBOX spn\n                MIN = 0\n                MAX = 10\n                VALUE = 3\n            END CREATE\n            CREATE TOGGLEBUTTON tog\n                TEXT = "Toggle"\n            END CREATE\n        END CREATE\n        CREATE HBOX row3\n            CREATE COMBOBOX combo\n                ITEMS = ["a", "b", "c"]\n            END CREATE\n            CREATE CHOICE cho\n                ITEMS = ["x", "y"]\n            END CREATE\n            CREATE LISTBOX lst\n                ITEMS = ["l1", "l2", "l3"]\n            END CREATE\n            CREATE HYPERLINK link\n                TEXT = "Link"\n                URL = "https://x"\n            END CREATE\n            CREATE SEARCH srch\n            END CREATE\n        END CREATE\n        CREATE HBOX row4\n            CREATE TABLE tab\n                COLUMNS = ["A", "B"]\n                ROWS = [["1", "2"]]\n            END CREATE\n            CREATE TREEVIEW tree\n                NODES = [["Root", ["Kid1", "Kid2"]]]\n            END CREATE\n            CREATE CANVAS cnv\n                WIDTH = 200\n                HEIGHT = 100\n            END CREATE\n        END CREATE\n        CREATE HBOX row5\n            CREATE EDITOR ed\n                TEXT = "line1\\nline2"\n            END CREATE\n            CREATE TEXTAREA ta\n                TEXT = "ta"\n            END CREATE\n            CREATE RICHTEXT rich\n                VALUE = "<b>rich</b>"\n            END CREATE\n            CREATE DATAGRID grid\n                CELLS = [["A", "B"], [1, 2]]\n                FORMULAS = [[2, 0, "Sum"], [2, 1, "=SUM(A2:A3)"]]\n            END CREATE\n        END CREATE\n        CREATE NOTEBOOK nb\n            CREATE TAB t1\n                TITLE = "Tab1"\n                CREATE LABEL l1\n                    TEXT = "inside"\n                END CREATE\n            END CREATE\n            CREATE TAB t2\n                TITLE = "Tab2"\n                CREATE LABEL l2\n                    TEXT = "inside2"\n                END CREATE\n            END CREATE\n        END CREATE\n        CREATE GROUPBOX grp\n            TITLE = "Group"\n            CREATE FORM fm\n                CREATE ENTRY fe\n                    TEXT = "f"\n                END CREATE\n            END CREATE\n        END CREATE\n        CREATE SPLITTER spl\n            SPLIT = "horizontal"\n            SASH = 150\n            CREATE PANEL sp1\n                CREATE FILETREE ft\n                    PATH = "."\n                END CREATE\n            END CREATE\n            CREATE PANEL sp2\n                CREATE WEBVIEW web\n                END CREATE\n            END CREATE\n        END CREATE\n        CREATE SCROLLFRAME scf\n            HEIGHT = 60\n            CREATE LABEL scl\n                TEXT = "scroll"\n            END CREATE\n        END CREATE\n        CREATE GRID grid2\n            CREATE BUTTON g1\n                TEXT = "G"\n                ROW = 1\n                COL = 1\n            END CREATE\n        END CREATE\n        CREATE BUTTON btn\n            TEXT = "Click"\n            ON CLICK DO\n                clicked = TRUE\n            END ON\n        END CREATE\n        CREATE DATEPICKER dp\n        END CREATE\n        CREATE TIMEPICKER tp\n        END CREATE\n        CREATE CALENDAR cal\n        END CREATE\n        CREATE IMAGE img\n        END CREATE\n    END CREATE\n    CREATE STATUS_BAR sb\n        TEXT = "ready"\n    END CREATE\nEND CREATE\nCREATE WINDOW second\n    TITLE = "Second"\n    WIDTH = 300\n    HEIGHT = 200\nEND CREATE\n\nSUB m_new()\nEND SUB\nSUB m_save()\nEND SUB\nSUB m_about()\nEND SUB\n\nSHOW main\nSHOW second\nRUN\n'

def main():
    os.environ["PYBASIC_GUI"] = "web"
    os.environ["PYBASIC_WEB_OPEN"] = "0"
    os.environ["PYBASIC_WEB_BLOCK"] = "0"
    sys.path.insert(0, ".")
    import gui

    gui.run_gui(GUI_SOURCE, filename="<webgui api test>")
    be = gui._WEB
    V = {}
    for src_env in (getattr(gui, "_env", None), getattr(gui, "_evaluator", None) and gui._evaluator.global_env):
        if src_env is not None:
            V.update(src_env.variables)

    results = []
    def rec(kind, call, fn):
        try:
            r = fn()
            results.append((kind, call, "ok", r))
        except NotImplementedError as e:
            results.append((kind, call, "UNSUPPORTED", str(e)[:80]))
        except Exception as e:
            results.append((kind, call, "ERROR", f"{type(e).__name__}: {e}"[:120]))

    H = {name: V[name] for name in
         ["main","second","mb","mfile","mhelp","tb","tb1","tsearch","root","lab","ent",
          "chk","rad1","rad2","sld","prg","spn","tog","combo","cho","lst","link","srch",
          "tab","tree","cnv","ed","ta","rich","grid","nb","grp","fm","spl","sp1","sp2",
          "ft","web","scf","grid2","g1","btn","dp","tp","cal","img","sb"]}

    EDITOR_METHODS = [
        ("GET_TEXT", ()), ("SET_TEXT", ("xyz",)), ("UNDO", ()), ("COPY", ()),
        ("CUT", ()), ("PASTE", ()), ("SELECT_ALL", ()), ("SELECT_POS", (2, 0)),
        ("GET_SEL_RANGE", ()), ("GET_SELECTION", ()), ("GET_INSERT_POS", ()),
        ("GET_INSERTION_POINT", ()), ("INSERT_TEXT", (1, "AB")),
        ("CLEAR_SELECTION", ()), ("DELETE_SELECTION", ()), ("DELETE", (0, 1)),
        ("MARK_ALL", ("a",)), ("REPLACE_ALL", ("a", "b", False)),
        ("REPLACE_SELECTION", ("xy",)), ("SET_FONT", ("Courier New", 12)),
        ("SET_WRAP", (False,)), ("SET_LINE_NUMBERS", (True,)),
        ("SET_READ_ONLY", (False,)), ("GOTO_LINE", (1,)), ("SET_BOOKMARK", (1,)),
        ("CLEAR_BOOKMARKS", ()), ("SET_CARET", (0,)), ("SET_CURRENT_LINE", (1,)),
    ]
    for kind in ("ed", "ta"):
        for m, a in EDITOR_METHODS:
            rec(kind, m, lambda k=kind, m=m, a=a: getattr(H[k], m)(*a))

    for m, a in [("LOAD_HTML", ("<b>x</b>",)), ("LOAD_URL", ("about:blank",)),
                 ("GET_URL", ()), ("ROUTE_SCHEME", ()), ("RELOAD", ()), ("STOP", ()),
                 ("BACK", ()), ("FORWARD", ()), ("PRINT", ()), ("FIND", ("x",)),
                 ("SET_USER_AGENT", ("ua",)), ("SET_EDITABLE", (False,)),
                 ("CLEAR_CACHE", ()), ("CLEAR_HISTORY", ()), ("SET_ZOOM", (1.5,)),
                 ("GET_ZOOM", ()), ("CAN_GO_BACK", ()), ("CAN_GO_FORWARD", ()),
                 ("RUN_SCRIPT", ("1+1",))]:
        rec("web", m, lambda m=m, a=a: getattr(H["web"], m)(*a))

    for m, a in [("CLEAR", ()), ("RECT", (0, 0, 10, 10)), ("CIRCLE", (5, 5, 2)),
                 ("LINE", (0, 0, 5, 5)), ("TEXT", (1, 1, "hi")), ("POINT", (1, 2))]:
        rec("cnv", m, lambda m=m, a=a: getattr(H["cnv"], m)(*a))

    m_new = V["m_new"]
    for m, a in [("ADD", ("Extra", m_new, "CTRL+E")), ("ADD_SEPARATOR", ()),
                 ("ITEM_DISABLE", (0,)), ("ITEM_ENABLE", (0,)), ("ITEM_REMOVE", (0,)),
                 ("CLEAR", ()), ("ADD", ("New2", m_new, None))]:
        rec("mfile", m, lambda m=m, a=a: getattr(H["mfile"], m)(*a))
    rec("mb", "ADD", lambda: H["mb"].ADD(None, H["mhelp"]))

    for m, a in [("SELECT", (0,)), ("SELECTED", ()), ("COUNT", ()),
                 ("SET_TITLE", (0, "T9")), ("ADD_EDITOR", ("Extra page",)),
                 ("REMOVE", (2,))]:
        rec("nb", m, lambda m=m, a=a: getattr(H["nb"], m)(*a))

    for m, a in [("APPEND", (["x", "2"],)), ("CLEAR", ())]:
        rec("tab", m, lambda m=m, a=a: getattr(H["tab"], m)(*a))
    for m in ("BOLD", "ITALIC", "UNDERLINE"):
        rec("rich", m, lambda m=m: getattr(H["rich"], m)())

    GENERIC = [("SET_TEXT", ("t",)), ("SET_LABEL", ("l",)), ("LABEL_TEXT", ("lt",)),
               ("WIDGET_SHOW", ()), ("WIDGET_HIDE", ()), ("WIDGET_SHOW", ()),
               ("WIDGET_FOCUS", ()), ("SET_FOCUS", ()), ("WIDGET_DISABLE", ()),
               ("WIDGET_ENABLE", ()), ("WIDGET_TOOLTIP", ("tip",))]
    for kind in ("lab", "btn", "sb"):
        for m, a in GENERIC:
            rec(kind, m, lambda k=kind, m=m, a=a: getattr(H[k], m)(*a))
    rec("sb", "SET_TEXT", lambda: H["sb"].SET_TEXT("status"))
    rec("main", "WINDOW_TITLE", lambda: H["main"].WINDOW_TITLE("API sweep 2"))
    rec("main", "WINDOW_CENTER", lambda: H["main"].WINDOW_CENTER())

    # --- properties ---
    PROP_SETS = [
        ("lab", "TEXT", "T2"), ("ent", "TEXT", "T3"), ("ent", "VALUE", "T4"),
        ("ent", "PLACEHOLDER", "ph"), ("chk", "CHECKED", True),
        ("chk", "TEXT", "CT"), ("sld", "VALUE", 60), ("sld", "MIN", 0),
        ("sld", "MAX", 200), ("prg", "VALUE", 70), ("spn", "VALUE", 5),
        ("spn", "MIN", 0), ("spn", "MAX", 20), ("tog", "CHECKED", True),
        ("combo", "ITEMS", ["p", "q"]), ("combo", "SEL", 1),
        ("cho", "SEL", 1), ("lst", "SEL", 2), ("lst", "ITEMS", ["x", "y", "z"]),
        ("tab", "COLUMNS", ["C1", "C2"]), ("tab", "ROWS", [["r1", "r2"]]),
        ("tree", "NODES", [["N", ["K"]]]), ("cnv", "WIDTH", 220),
        ("grid", "CELLS", [["a"]]), ("ft", "PATH", "."),
        ("web", "WIDTH", 300), ("main", "TITLE", "Titled"),
        ("main", "WIDTH", 880), ("main", "HEIGHT", 640),
        ("btn", "ICON", "save"), ("btn", "DISABLED", False),
        ("sb", "TEXT", "S2"),
    ]
    for kind, prop, val in PROP_SETS:
        rec(kind, "SET " + prop, lambda k=kind, p=prop, v=val: setattr(H[k], p, v))

    PROP_GETS = [
        ("lab", "TEXT"), ("ent", "VALUE"), ("ent", "TEXT"), ("chk", "CHECKED"),
        ("sld", "VALUE"), ("prg", "VALUE"), ("spn", "VALUE"), ("tog", "CHECKED"),
        ("combo", "VALUE"), ("combo", "ITEMS"), ("cho", "VALUE"),
        ("lst", "VALUE"), ("lst", "SEL"), ("lst", "SELECTION"),
        ("lst", "SELECTIONS"), ("lst", "ITEMS"), ("tab", "ITEM_COUNT"),
        ("ed", "VALUE"), ("ta", "VALUE"), ("main", "TITLE"), ("sb", "TEXT"),
        ("ft", "ITEMS"),
    ]
    for kind, prop in PROP_GETS:
        rec(kind, "GET " + prop, lambda k=kind, p=prop: getattr(H[k], p))

    # --- events ---
    rec("evt", "CLICK(btn)", lambda: be.run_event("btn", "CLICK", {}))
    rec("evt", "CHANGE(ent)", lambda: be.run_event("ent", "CHANGE", {"text": "abc"}))
    rec("evt", "CURSOR(ed)", lambda: be.run_event("ed", "CURSOR",
        {"args": [1, 1], "sel": [0, 0]}))
    rec("evt", "SELECT(lst)", lambda: be.run_event("lst", "SELECT", {"sel": [1]}))
    rec("evt", "CLICK(chk)", lambda: be.run_event("chk", "CLICK", {"checked": True}))
    rec("evt", "CHANGE(sld)", lambda: be.run_event("sld", "CHANGE", {"value": 55}))
    rec("evt", "CHANGE(nb)", lambda: be.run_event("nb", "CHANGE", {"index": 1}))

    # hotkey via backend + event
    got = []
    be.hotkey("CTRL+SHIFT+T", lambda: got.append(1))
    rec("evt", "HOTKEY(CTRL+SHIFT+T)", lambda: be.run_event(None, "HOTKEY",
        {"combo": "CTRL+SHIFT+T"}))
    rec("evt", "MENUITEM(mfile)", lambda: be.run_event("mfile", "MENUITEM",
        {"label": "New2"}))
    # CLOSE with veto on second window
    def on_close():
        return False
    be.on("second", "CLOSE", on_close)
    r = be.run_event("second", "CLOSE", {})
    results.append(("evt", "CLOSE(veto)", "ok" if r.get("veto") else "FAIL", r))

    # --- dialogs (thread + resolve via HTTP) ---
    import urllib.request, json as _json
    port = be.srv.server_address[1]
    def resolve_dialog(val):
        def _go():
            for _ in range(40):
                time.sleep(0.1)
                if be.pending is not None:
                    req = urllib.request.Request(
                        f"http://127.0.0.1:{port}/rpc",
                        data=_json.dumps({"op": "dialog", "value": val}).encode(),
                        headers={"Content-Type": "application/json"})
                    urllib.request.urlopen(req)
                    return
        threading.Thread(target=_go, daemon=True).start()

    DIALOGS = [
        ("MSG", lambda: V["MSG"]("hello", "T")),
        ("ASK", lambda: V["ASK"]("sure?", "T")),
        ("ERROR", lambda: V["ERROR"]("bad", "T")),
        ("ASK_INPUT", lambda: V["ASK_INPUT"]("name?", "T")),
        ("YES_NO", lambda: V["YES_NO"]("save?", "T")),
        ("MULTILINE_INPUT", lambda: V["MULTILINE_INPUT"]("m", "T", "x")),
        ("PASSWORD_INPUT", lambda: V["PASSWORD_INPUT"]("p", "T")),
        ("CHOICE_DIALOG", lambda: V["CHOICE_DIALOG"]("pick", "T", ["a", "b"])),
        ("NUMBER_INPUT", lambda: V["NUMBER_INPUT"]("n", "T", 5, 0, 10)),
        ("OPENFILE", lambda: V["OPENFILE"]("open")),
        ("SAVEFILE", lambda: V["SAVEFILE"]("save")),
        ("DIR_DIALOG", lambda: V["DIR_DIALOG"]("dir")),
        ("FONT_DIALOG", lambda: V["FONT_DIALOG"]("font")),
        ("DATE_DIALOG", lambda: V["DATE_DIALOG"]("date")),
        ("COLOR_DIALOG", lambda: V["COLOR_DIALOG"]("color")),
    ]
    DIALOG_VALUES = [None, True, None, "answered", "yes", "multi", "pw", "b", "7",
                     "/tmp/f.txt", "/tmp/g.txt", "/tmp", "Consolas,12", "2025-01-15",
                     "#ff0000"]
    for (name, fn), val in zip(DIALOGS, DIALOG_VALUES):
        out = {}
        def run(fn=fn, out=out):
            try:
                out["r"] = fn()
            except Exception as e:
                out["r"] = f"{type(e).__name__}: {e}"
        t = threading.Thread(target=run, daemon=True)
        t.start()
        resolve_dialog(val)
        t.join(timeout=15)
        r = out.get("r", "TIMEOUT")
        ok = "ok" if not (isinstance(r, str) and ("Error" in r or "Traceback" in r)) else "ERROR"
        results.append(("dialog", name, ok, repr(r)[:60]))

    # report
    if "--all" in sys.argv:
        for kind, call, status, info in results:
            print(f"  [{status}] {kind}.{call}: {repr(info)[:60]}")
    bad = [r for r in results if r[2] != "ok"]
    print("TOTAL: %d  OK: %d  PROBLEMS: %d" % (len(results), len(results)-len(bad), len(bad)))
    for kind, call, status, info in bad:
        print("  [%s] %s.%s: %s" % (status, kind, call, info))
    if bad:
        raise SystemExit(1)
    print("WEBGUI_API_OK")


if __name__ == "__main__":
    main()

