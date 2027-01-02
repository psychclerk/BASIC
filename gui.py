#!/usr/bin/env python3
"""gui.py — declarative GUI dialect for PyBASIC, built on DPI-aware wxPython.

This is a drop-in replacement for the original tkinter-based gui.py.  The
PUBLIC API is preserved exactly so existing .pyb scripts and basic.py's
``run_source`` delegation keep working:

    IMPORT gui
    CREATE WINDOW main
        TITLE = "Hello"
        WIDTH = 300
        HEIGHT = 150
        CREATE VBOX root
            PADDING = 12
            CREATE LABEL greeting
                TEXT = "Hello, world!"
            END CREATE
            CREATE BUTTON close_btn
                TEXT = "Close"
                ON CLICK DO
                    gui.CLOSE(main)
                END ON
            END CREATE
        END CREATE
    END CREATE
    gui.SHOW(main)
    gui.RUN()

Implementation notes
--------------------
* Toolkit: wxPython (Phoenix) 4.x.  DPI awareness follows the working pattern
  from the pylua reference implementation — ctypes SetProcessDpiAwareness on
  Windows before the wx.App exists, then a per-window DPI scale factor read
  after the app is created.  All geometry goes through ``_scale``.
* Layout: the declarative VBOX/HBOX/GRID/FORM/FRAME/NOTEBOOK/TAB/SCROLLFRAME
  containers are realised with wx sizers (BoxSizer / StaticBoxSizer /
  GridBagSizer / Notebook / ScrolledPanel), built lazily at SHOW time just
  like the original deferred pack/grid model.
* Defence: every widget touch is guarded by ``_is_alive`` + ``_safe`` so a
  destroyed peer never crashes the interpreter (the "errorless" contract from
  the pylua library).
* New widget kinds and their lifecycle helpers are added from the pylua
  codebase: RICHTEXT, EDITOR (Scintilla), DATAGRID (wx.grid), TABLE (ListCtrl),
  TREE (TreeCtrl), MENUBAR, MENU, TOOLBAR, SPLITTER, SCROLLAREA, WEBVIEW,
  FILETREE, CHOICE, DATEPICKER, GROUPBOX, PANEL, SPACER — plus the full
  ``label_text`` / ``button_on_click`` / ``entry_get`` / ``editor_set_text``
  / ``richtext_bold`` / ``datagrid_get_cell`` / ... helper families.
* Gap coverage (the remaining pylua_gui.py surface): window state helpers
  (window_minimize/maximize/fullscreen/always_on_top/icon/raise/lower/...),
  system utilities (clipboard, bell, busy_cursor, screen/cursor, notify/toast,
  openfiles, message_custom, app_about, bind_timer), editor deep features
  (selection/line ops, bookmarks/breakpoints, EOL modes, lexer/language,
  fold, zoom state), image transforms (rotate/flip/save/opacity/scale),
  canvas polygon/clear_rect/line_width, the webview navigation suite, and
  fine-grained accessors for table/tree/tabs/menu/statusbar/splitter/
  progress/layout/scrollarea — also reachable as method-style calls on the
  widget handles (t.SORT(0), tree.EXPAND_ALL(), wv.BACK(), ...) via the
  ``_HANDLE_METHODS`` registry.

Run directly:
    python gui.py script.pyb
"""

import os
import re
import sys
import inspect
import traceback
import logging
import threading
import weakref
from collections import defaultdict


def _env_get(name, default=None):
    """os.environ.get, tolerant of cmd's `SET NAME = value` footgun: that
    sets a variable whose NAME has a trailing space, so read keys by their
    stripped names (first hit wins)."""
    for k, v in os.environ.items():
        if k.strip().upper() == name:
            return v
    return default


# ==================== TOOLKIT IMPORT ====================
try:
    import wx
    import wx.grid as _gridmod
    import wx.adv as _adv
except ImportError:
    if (_env_get("PYBASIC_GUI", "") or "").strip().lower() not in ("web", "webview", "html", "nice"):
        print("ERROR: wxPython not available. Install with 'pip install wxPython'.",
              file=sys.stderr)
        sys.exit(1)

    class _WxShimBase:
        """Stand-in base for `class X(wx.Panel)` definitions (never used in web mode)."""

    class _AnyAttr:
        """Permissive shim: web mode never touches wx objects."""

        def __init__(self, name="wx"):
            object.__setattr__(self, "_n", name)

        def __getattr__(self, name):
            v = _AnyAttr(self._n + "." + name)
            object.__setattr__(self, name, v)
            return v

        def __call__(self, *a, **k):
            return _AnyAttr(self._n + "()")

        def __mro_entries__(self, bases):
            return (_WxShimBase,)

    wx = _AnyAttr()
    _gridmod = wx
    _adv = wx

try:
    import wx.stc as stc
except Exception:
    stc = None

try:
    import wx.richtext as _rt
    _HAS_RICHTEXT = True
except Exception:
    _rt = None
    _HAS_RICHTEXT = False

try:
    import wx.html2 as _wx_html2
    _HAS_WEBVIEW = True
except Exception:
    _wx_html2 = None
    _HAS_WEBVIEW = False

try:
    import wx.lib.scrolledpanel as _scrolledpanel
except Exception:
    _scrolledpanel = None

try:
    import basic
except ImportError:
    print("ERROR: basic.py not found next to gui.py or on PYTHONPATH.",
          file=sys.stderr)
    sys.exit(1)


# ==================== LOGGING + EXCEPTION HOOK ====================
_log = logging.getLogger("gui")
if not _log.handlers:
    _h = logging.StreamHandler(sys.stderr)
    _h.setFormatter(logging.Formatter("[gui %(levelname)s] %(message)s"))
    _log.addHandler(_h)
    _log.setLevel(logging.WARNING)


def _install_excepthook():
    prev = sys.excepthook

    def hook(exc_type, exc_val, exc_tb):
        _log.error("Uncaught exception:\n%s",
                   "".join(traceback.format_exception(exc_type, exc_val, exc_tb)))
        try:
            prev(exc_type, exc_val, exc_tb)
        except Exception:
            pass

    sys.excepthook = hook


_install_excepthook()


# ==================== DPI AWARENESS ====================
def _enable_dpi_awareness():
    """Ask the OS for per-monitor DPI awareness before the wx.App exists.

    Windows-only via ctypes (mirrors the pylua library).  On macOS/Linux the
    toolkit / window manager handles scaling; we still read the factor after
    the app is up via ``wx.Window.GetDPIScaleFactor``.
    """
    if sys.platform.startswith("win"):
        try:
            import ctypes
            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(2)
                return
            except Exception:
                pass
            try:
                ctypes.windll.user32.SetProcessDPIAware()
                return
            except Exception:
                pass
        except Exception:
            pass


# ==================== GLOBAL STATE ====================
_wx_app = None            # the wx.App instance
_main_window = None      # most recently created top-level wx.Frame
_dpi_scale = 1.0         # global DPI scale factor (96 => 1.0)

_windows = {}            # id -> _WindowHandle
_widgets = {}            # id -> _WidgetHandle
_handlers = {}           # handler id -> callable
_evaluator = None        # set on first gui.RUN; used to call PyBASIC functions
_env = None              # module env of the calling script
_WEB = None             # web backend (webgui.WebBackend) when PYBASIC_GUI=web

_radio_groups = {}       # group name -> {"value":..., "buttons":[...}
_radio_group_parents = set()  # id(parent wx.Window) that already started a radio group
_LAYOUT_TOP_SIZERS = {}  # id(parent wx.Window) -> top sizer (avoid double-install)
_EVLOOP_LOOPS = []       # stack of active RUN loops (nested-loop window ownership)
_FIRST_SHOWN_WINDOW = None  # first top-level frame ever shown (app primary window)
_DESTROY_PENDING = weakref.WeakSet()  # frames whose destruction has started

# Container / leaf kind registries (kept identical to the original API).
_CONTAINER_KINDS = {"VBOX", "HBOX", "GRID", "FORM", "FRAME", "GROUPBOX",
                    "NOTEBOOK", "TAB", "SCROLLFRAME", "SCROLLAREA", "PANEL",
                    "SPLITTER"}
# Kinds that fill the available space of their parent sizer by default.  The
# original tkinter engine relied on Tk geometry propagation (a container's
# requested size grows to fit its content), which wx sizers do NOT do — a wx
# panel added with proportion 0 collapses to ~20x20.  So these kinds expand
# by default unless the script sets FILL / EXPAND / WEIGHT explicitly.
_FILL_BY_DEFAULT = {"VBOX", "HBOX", "GRID", "FORM", "FRAME", "GROUPBOX",
                    "NOTEBOOK", "TAB", "SCROLLFRAME", "SCROLLAREA", "PANEL",
                    "SPLITTER",
                    "TABLE", "TREEVIEW", "FILETREE", "LISTBOX", "DATAGRID",
                    "TEXTAREA", "RICHTEXT", "EDITOR", "IMAGE", "HTML",
                    "WEBVIEW"}
# Frame chrome attaches to the top-level frame directly (SetMenuBar /
# CreateStatusBar / CreateToolBar) and must NEVER enter a container's
# CHILDREN list — otherwise the layout engine may try to sizer-manage it,
# which trips wx's cross-parent "CheckExpectedParentIs" assertion on
# Windows (wxMSW), where a menubar is a real child window of the frame.
_CHROME_FRAME_KINDS = {"MENUBAR", "TOOLBAR"}
_LEAF_KINDS = {"LABEL", "BUTTON", "ENTRY", "TEXTAREA", "CHECKBOX", "RADIO",
               "COMBOBOX", "CHOICE", "LISTBOX", "SPINBOX", "SLIDER", "PROGRESS",
               "TREEVIEW", "CANVAS", "IMAGE", "SEPARATOR", "STATUS_BAR",
               "RICHTEXT", "EDITOR", "DATAGRID", "TABLE", "FILETREE",
               "WEBVIEW", "DATEPICKER", "SPACER", "HYPERLINK", "SEARCH",
               "TIMEPICKER", "CALENDAR", "TOGGLEBUTTON"}

# Widgets whose content is taller than one line: inside a vertical stack these
# take a share of the extra height (the browser, editors, grids, trees ...).
_TALL_KINDS = {"TABLE", "TREEVIEW", "FILETREE", "LISTBOX", "DATAGRID",
               "TEXTAREA", "RICHTEXT", "EDITOR", "IMAGE", "HTML",
               "WEBVIEW", "CANVAS", "CALENDAR"}
# Single-line controls: they may widen with EXPAND/WEIGHT but must never grow
# in height in a VBOX (SPACER is exempt — absorbing space is its purpose).
_SHORT_LEAF_KINDS = _LEAF_KINDS - _TALL_KINDS - {"SPACER"}


# ==================== THEME ====================
# wx resolves SystemSettings colours to the native platform theme, so we keep
# only the font defaults here; widget colours come from wx defaults.
_THEME = {
    "bg": None,                 # None => use wx default (SystemSettings)
    "fg": None,
    "field_bg": None,
    "field_fg": None,
    "button_bg": None,
    "button_fg": None,
    "select_bg": None,
    "font_family": "Segoe UI",
    "font_size": 10,
    "font_large_size": 14,
    "muted": wx.Colour(133, 133, 133),
}


# ==================== WIDGET REGISTRY (weakref) ====================
class _WidgetRegistry:
    """Thread-safe weakref registry of every widget we create, keyed by kind.

    Lets ``widget_count`` / ``widget_kinds`` introspect live peers without
    keeping them alive after wx destroys them.
    """

    def __init__(self):
        self._by_kind = defaultdict(weakref.WeakSet)
        self._lock = threading.RLock()

    def register(self, kind, widget):
        try:
            with self._lock:
                self._by_kind[str(kind)].add(widget)
        except TypeError:
            pass

    def count(self, kind=None):
        with self._lock:
            if kind is None:
                return sum(len(s) for s in self._by_kind.values())
            return len(self._by_kind.get(str(kind), ()))

    def kinds(self):
        with self._lock:
            return sorted(self._by_kind.keys())

    def clear(self):
        with self._lock:
            self._by_kind.clear()


_registry = _WidgetRegistry()


# ==================== APP / DPI LIFECYCLE ====================
def _ensure_app():
    """Lazily create the single wx.App and read the DPI scale factor."""
    global _wx_app, _dpi_scale, _main_window
    if _wx_app is None:
        _enable_dpi_awareness()
        _wx_app = wx.App(False)
        try:
            # Read a real scale factor.  Prefer a live window; fall back to the
            # primary display's PPI.  All guarded — never crash on import.
            probe = _main_window
            if probe is not None and _is_alive(probe):
                _dpi_scale = float(probe.GetDPIScaleFactor())
            elif wx.Display.GetCount() > 0:
                _dpi_scale = float(wx.Display(0).GetPPI()[1]) / 96.0
            else:
                _dpi_scale = 1.0
        except Exception:
            _dpi_scale = 1.0
    return _wx_app


def _get_dpi_scale():
    """Return the cached DPI scale, refreshing it from the main window."""
    global _dpi_scale
    try:
        if _main_window is not None and _is_alive(_main_window):
            _dpi_scale = float(_main_window.GetDPIScaleFactor())
    except Exception:
        pass
    return _dpi_scale


def _scale(value):
    """Scale a device-independent length by the DPI factor."""
    if value is None:
        return None
    try:
        return int(round(float(value) * _get_dpi_scale()))
    except (TypeError, ValueError):
        return value


def _safe_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        try:
            return int(round(float(value)))
        except (TypeError, ValueError):
            return default


# Public aliases for the DPI helpers (used by scripts and the snapshot).
def dpi_scale():
    return _get_dpi_scale()


def scale(value):
    return _scale(value)


# ==================== LIVENESS / SAFE WRAPPERS ====================
def _is_alive(w):
    """Return True if a wx object's C++ peer is still alive.

    Type-dispatched (wx.Window, wx.Sizer, wx.Menu/MenuBar, wx.Bitmap) so it
    works for every kind of object the rest of the module touches.
    """
    if w is None:
        return False
    try:
        if isinstance(w, wx.Window):
            return w.IsShown() or True  # IsShown touches the peer; always True if no raise
        if isinstance(w, wx.Sizer):
            w.GetItemCount()
            return True
        if isinstance(w, (wx.MenuBar, wx.Menu)):
            return w.GetMenuCount() if isinstance(w, wx.MenuBar) else True
        if isinstance(w, wx.MenuItem):
            w.GetId()
            return True
        if isinstance(w, wx.ToolBar):
            w.GetToolsCount()
            return True
        if isinstance(w, wx.StatusBar):
            w.GetFieldsCount()
            return True
        if isinstance(w, (wx.Bitmap, wx.Image)):
            return w.IsOk()
        w.GetId()
        return True
    except (RuntimeError, AttributeError, TypeError, ValueError):
        return False


def _safe(fn, *args, **kwargs):
    """Call fn(*args, **kwargs); swallow the peer-dead exceptions wx raises."""
    try:
        return fn(*args, **kwargs)
    except (RuntimeError, AttributeError, TypeError, ValueError) as e:
        _log.debug("safe call failed: %s", e)
        return None


def _safe_callback(cb, *args):
    """Invoke a user callback with full exception isolation + logging."""
    if not callable(cb):
        return
    try:
        cb(*args)
    except Exception:
        _log.exception("callback raised")


def _safe_parent():
    """Return the current main window if alive, else None (and clear it)."""
    global _main_window
    if _main_window is not None and _is_alive(_main_window):
        return _main_window
    _main_window = None
    return None


# ==================== THREAD-SAFE DISPATCH ====================
def call_after(fn, *args, **kwargs):
    """Thread-safe: run fn(*args, **kwargs) on the GUI thread."""
    if not callable(fn):
        return

    def _invoke():
        try:
            fn(*args, **kwargs)
        except Exception:
            _log.exception("call_after callback raised")

    if _wx_app is None:
        _invoke()
        return
    try:
        wx.CallAfter(_invoke)
    except Exception:
        _invoke()


def call_later(delay_ms, fn):
    """Run fn once after delay_ms milliseconds.  Returns the wx.CallLater."""
    if not callable(fn):
        return None
    try:
        return wx.CallLater(max(1, _safe_int(delay_ms, 100)), fn)
    except Exception:
        return None


def call_later_cancel(timer):
    try:
        if timer is not None:
            timer.Stop()
    except Exception:
        pass


def run_on_idle(fn):
    if callable(fn):
        try:
            wx.CallAfter(fn)
        except Exception:
            pass


def gui_yield():
    """Process pending GUI events once (the wx equivalent of tk update)."""
    try:
        if _wx_app is not None:
            wx.Yield()
    except Exception:
        pass


# ==================== COLOUR PARSING (strict) ====================
_WX_NAMED_COLORS = {
    "black", "white", "red", "green", "blue", "yellow", "cyan", "magenta",
    "gray", "grey", "light gray", "light grey", "dark gray", "dark grey",
    "orange", "pink", "purple", "brown", "navy", "teal", "olive", "maroon",
    "silver", "lime", "aqua", "fuchsia", "transparent",
}


def _to_wx_color(color_str):
    """Strictly parse a colour string -> wx.Colour or None.

    Accepted: "#rrggbb", "#rgb", "rrggbb", named wx colours.  Anything else
    (including an int) returns None so callers can reject it cleanly instead
    of being silently coerced to black by ``wx.Colour``.
    """
    if color_str is None:
        return None
    if isinstance(color_str, wx.Colour):
        return color_str if color_str.IsOk() else None
    if isinstance(color_str, int):
        return None
    s = str(color_str).strip()
    if not s:
        return None
    body = s[1:] if s.startswith("#") else s
    bl = body.lower()
    if bl in _WX_NAMED_COLORS:
        try:
            c = wx.Colour(s)
            return c if c.IsOk() else None
        except Exception:
            return None
    try:
        if len(body) == 6 and all(ch in "0123456789abcdefABCDEF" for ch in body):
            return wx.Colour(int(body[0:2], 16), int(body[2:4], 16), int(body[4:6], 16))
        if len(body) == 3 and all(ch in "0123456789abcdefABCDEF" for ch in body):
            return wx.Colour(int(body[0] * 2, 16), int(body[1] * 2, 16), int(body[2] * 2, 16))
    except (ValueError, TypeError):
        return None
    return None


def _resolve_color(color):
    """Compatibility shim: returns a wx.Colour or None (was a tk colour name)."""
    return _to_wx_color(color)


# ==================== FONT / GEOMETRY SETTERS ====================
def _parse_font(spec, default_family=None, default_size=None):
    """Parse 'Segoe UI 12 bold' / 'Arial 14' / 'Consolas 9 italic' into
    (family, size, weight, italic).  Mirrors the original gui._parse_font but
    yields wx weight/style constants."""
    dfam = default_family or _THEME["font_family"]
    dsize = default_size or _THEME["font_size"]
    if isinstance(spec, (list, tuple)):
        fam = spec[0] if len(spec) > 0 else dfam
        size = spec[1] if len(spec) > 1 else dsize
        weight = wx.FONTWEIGHT_BOLD if (len(spec) > 2 and "bold" in str(spec[2]).lower()) else wx.FONTWEIGHT_NORMAL
        italic = wx.FONTSTYLE_ITALIC if (len(spec) > 2 and "italic" in str(spec[2]).lower()) else wx.FONTSTYLE_NORMAL
        return (str(fam), _safe_int(size, dsize), weight, italic)
    if not spec:
        return (dfam, dsize, wx.FONTWEIGHT_NORMAL, wx.FONTSTYLE_NORMAL)
    parts = str(spec).split()
    family_parts = []
    size = dsize
    style_tokens = []
    found_size = False
    for p in parts:
        if not found_size:
            try:
                size = int(p)
                found_size = True
                continue
            except ValueError:
                family_parts.append(p)
        else:
            style_tokens.append(p.lower())
    family = " ".join(family_parts) if family_parts else dfam
    bold = "bold" in style_tokens
    italic = "italic" in style_tokens
    weight = wx.FONTWEIGHT_BOLD if bold else wx.FONTWEIGHT_NORMAL
    style = wx.FONTSTYLE_ITALIC if italic else wx.FONTSTYLE_NORMAL
    return (family, size, weight, style)


def _set_font(w, name, size, family=wx.FONTFAMILY_DEFAULT, weight=wx.FONTWEIGHT_NORMAL, style=wx.FONTSTYLE_NORMAL):
    if isinstance(w, wx.Window) and _is_alive(w):
        try:
            f = wx.Font(_scale(_safe_int(size, 10)), family, style, weight,
                        faceName=str(name) if name else wx.EmptyString)
            w.SetFont(f)
            w.Refresh()
        except RuntimeError:
            pass


def _set_bg(w, color_str):
    c = _to_wx_color(color_str)
    if isinstance(w, wx.Window) and c and _is_alive(w):
        _safe(w.SetBackgroundColour, c)
        _safe(w.Refresh)


def _set_fg(w, color_str):
    c = _to_wx_color(color_str)
    if isinstance(w, wx.Window) and c and _is_alive(w):
        _safe(w.SetForegroundColour, c)
        _safe(w.Refresh)


def _set_tooltip(w, text):
    if isinstance(w, wx.Window) and _is_alive(w) and text:
        _safe(w.SetToolTip, str(text))


def _set_position(w, x, y):
    if isinstance(w, wx.Window) and _is_alive(w):
        _safe(w.SetPosition, wx.Point(_scale(x), _scale(y)))


def _set_size(w, w_, h):
    if isinstance(w, wx.Window) and _is_alive(w):
        _safe(w.SetSize, wx.Size(_scale(w_), _scale(h)))
        _safe(w.SetMinSize, wx.Size(_scale(w_), _scale(h)))


def _show(w):
    if isinstance(w, wx.Window) and _is_alive(w):
        _safe(w.Show, True)


def _hide(w):
    if isinstance(w, wx.Window) and _is_alive(w):
        _safe(w.Show, False)


def _enable(w, flag=True):
    if isinstance(w, wx.Window) and _is_alive(w):
        _safe(w.Enable, bool(flag))


def _disable(w):
    _enable(w, False)


def _destroy(w):
    if isinstance(w, wx.Window) and _is_alive(w):
        _safe(w.Hide)
        _safe(w.Destroy)
    elif isinstance(w, wx.Sizer) and _is_alive(w):
        _safe(w.Clear, True)


def _is_visible(w):
    if isinstance(w, wx.Window) and _is_alive(w):
        try:
            return bool(w.IsShown())
        except RuntimeError:
            return False
    return False


def _is_enabled(w):
    if isinstance(w, wx.Window) and _is_alive(w):
        try:
            return bool(w.IsEnabled())
        except RuntimeError:
            return False
    return False


# ==================== LAYOUT (SIZER) HELPERS ====================
def _parent_has_top_sizer(parent):
    if not (isinstance(parent, wx.Window) and _is_alive(parent)):
        return False
    try:
        existing = parent.GetSizer()
        return existing is not None and _is_alive(existing)
    except RuntimeError:
        return False


def layout_vertical(parent=None):
    s = wx.BoxSizer(wx.VERTICAL)
    if isinstance(parent, wx.Window) and _is_alive(parent):
        if not _parent_has_top_sizer(parent):
            try:
                parent.SetSizer(s)
                _LAYOUT_TOP_SIZERS[id(parent)] = s
                parent.Layout()
            except RuntimeError:
                pass
    return s


def layout_horizontal(parent=None):
    s = wx.BoxSizer(wx.HORIZONTAL)
    if isinstance(parent, wx.Window) and _is_alive(parent):
        if not _parent_has_top_sizer(parent):
            try:
                parent.SetSizer(s)
                _LAYOUT_TOP_SIZERS[id(parent)] = s
                parent.Layout()
            except RuntimeError:
                pass
    return s


def layout_grid(parent=None, rows=1, cols=1):
    s = wx.GridSizer(_safe_int(rows, 1), _safe_int(cols, 1), _scale(5), _scale(5))
    if isinstance(parent, wx.Window) and _is_alive(parent):
        if not _parent_has_top_sizer(parent):
            try:
                parent.SetSizer(s)
                _LAYOUT_TOP_SIZERS[id(parent)] = s
                parent.Layout()
            except RuntimeError:
                pass
    return s


def layout_set_top(parent, sizer):
    if not (isinstance(parent, wx.Window) and _is_alive(parent)):
        return
    if not (isinstance(sizer, wx.Sizer) and _is_alive(sizer)):
        return
    try:
        parent.SetSizer(sizer)
        _LAYOUT_TOP_SIZERS[id(parent)] = sizer
        parent.Layout()
    except RuntimeError:
        pass


def layout_add(sizer, widget, padding=5, expand=True, proportion=0):
    """Add a widget or sub-sizer to a sizer; never raises on a cross-parent
    assertion (logs + skips)."""
    if not (_is_alive(sizer) and isinstance(sizer, wx.Sizer)):
        return
    is_sub = isinstance(widget, wx.Sizer)
    if is_sub:
        if not _is_alive(widget):
            return
    else:
        if not (isinstance(widget, wx.Window) and _is_alive(widget)):
            return
    pad = _scale(_safe_int(padding, 5))
    flags = wx.ALL
    if expand:
        flags |= wx.EXPAND
    try:
        sizer.Add(widget, _safe_int(proportion, 0), flags, pad)
    except (RuntimeError, Exception) as e:
        _log.warning("layout_add: sizer.Add rejected: %s", e)
        return
    try:
        win = sizer.GetContainingWindow() if is_sub else widget.GetParent()
        if win is not None and _is_alive(win):
            win.Layout()
    except RuntimeError:
        pass


def layout_remove(sizer, widget):
    if _is_alive(sizer) and isinstance(sizer, wx.Sizer):
        try:
            sizer.Detach(widget)
            win = sizer.GetContainingWindow()
            if win is not None and _is_alive(win):
                win.Layout()
        except RuntimeError:
            pass


def layout_clear(sizer):
    if _is_alive(sizer) and isinstance(sizer, wx.Sizer):
        try:
            sizer.Clear(True)
        except RuntimeError:
            pass


def layout_spacer(sizer, size):
    if _is_alive(sizer) and isinstance(sizer, wx.Sizer):
        try:
            sizer.AddSpacer(_scale(_safe_int(size, 5)))
        except RuntimeError:
            pass


def layout_stretch_spacer(sizer, proportion=1):
    if _is_alive(sizer) and isinstance(sizer, wx.Sizer):
        try:
            sizer.AddStretchSpacer(_safe_int(proportion, 1))
        except RuntimeError:
            pass


def layout_apply(parent):
    if isinstance(parent, wx.Window) and _is_alive(parent):
        _safe(parent.Layout)
        _safe(parent.Refresh)


def layout_row(parent=None, *widgets, padding=5, expand=False):
    s = layout_horizontal(parent)
    for w in widgets:
        layout_add(s, w, padding=padding, expand=expand)
    return s


def layout_column(parent=None, *widgets, padding=5, expand=True):
    s = layout_vertical(parent)
    for w in widgets:
        layout_add(s, w, padding=padding, expand=expand)
    return s


# ==================== EVENT DISPATCH ====================
def _call_handler(handler_id, *args):
    """Invoke a PyBASIC callback registered via ON ... DO."""
    cb = _handlers.get(handler_id)
    if cb is None:
        return
    try:
        cb(*args)
    except Exception as e:
        _log.error("handler error: %s", e)
        traceback.print_exc()


def _make_pybasic_callback(body_node, env):
    """Wrap a parsed PyBASIC statement list as a Python callable."""
    def cb(*args):
        local_env = basic.Environment(parent=env)
        try:
            _evaluator._execute_block(body_node, local_env)
        except basic.ReturnSignal as rs:
            return rs.value
    return cb


# wx key code -> tk-style keysym name (so ON KEYDOWN DO key = "Return" still
# feels the same to .pyb scripts).
_KEY_NAMES = {
    wx.WXK_RETURN: "Return", wx.WXK_NUMPAD_ENTER: "Return",
    wx.WXK_BACK: "BackSpace", wx.WXK_ESCAPE: "Escape", wx.WXK_TAB: "Tab",
    wx.WXK_SPACE: "space", wx.WXK_LEFT: "Left", wx.WXK_RIGHT: "Right",
    wx.WXK_UP: "Up", wx.WXK_DOWN: "Down", wx.WXK_DELETE: "Delete",
    wx.WXK_HOME: "Home", wx.WXK_END: "End", wx.WXK_SHIFT: "Shift",
    wx.WXK_CONTROL: "Control", wx.WXK_ALT: "Alt", wx.WXK_CAPITAL: "Caps_Lock",
    wx.WXK_INSERT: "Insert", wx.WXK_PAGEUP: "Prior", wx.WXK_PAGEDOWN: "Next",
}
for _i in range(1, 13):
    _KEY_NAMES[getattr(wx, "WXK_F%d" % _i)] = "F%d" % _i


def _key_name(evt):
    code = evt.GetKeyCode()
    if code in _KEY_NAMES:
        return _KEY_NAMES[code]
    if 32 <= code <= 126:
        return chr(code)
    return str(code)


# Generic event map for bind_event (low-level mouse/keyboard/window events).
_EVENT_MAP = {
    "click": wx.EVT_LEFT_UP, "double_click": wx.EVT_LEFT_DCLICK,
    "right_click": wx.EVT_RIGHT_UP, "middle_click": wx.EVT_MIDDLE_UP,
    "motion": wx.EVT_MOTION, "mouse_wheel": wx.EVT_MOUSEWHEEL,
    "enter_window": wx.EVT_ENTER_WINDOW, "leave_window": wx.EVT_LEAVE_WINDOW,
    "focus": wx.EVT_SET_FOCUS, "kill_focus": wx.EVT_KILL_FOCUS,
    "key_down": wx.EVT_KEY_DOWN, "key_up": wx.EVT_KEY_UP,
    "char": wx.EVT_CHAR, "char_hook": wx.EVT_CHAR_HOOK,
    "size": wx.EVT_SIZE, "move": wx.EVT_MOVE, "close": wx.EVT_CLOSE,
    "idle": wx.EVT_IDLE,
}


def bind_event(widget, event_name, callback):
    """Bind a generic low-level event by name.  callback receives (widget, evt)."""
    if not (_is_alive(widget) and callable(callback)):
        return
    evt = _EVENT_MAP.get(str(event_name).lower())
    if evt is None:
        _log.warning("bind_event: unknown event '%s'", event_name)
        return

    def handler(evt_obj, _w=widget, _cb=callback):
        if _is_alive(_w):
            _safe_callback(_cb, _w, evt_obj)
        try:
            evt_obj.Skip()
        except Exception:
            pass

    _safe(widget.Bind, evt, handler)


def unbind_event(widget, event_name):
    if not _is_alive(widget):
        return
    evt = _EVENT_MAP.get(str(event_name).lower())
    if evt is None:
        return
    try:
        widget.Unbind(evt)
    except (AttributeError, RuntimeError):
        pass


# ==================== PARENT RESOLUTION ====================
def _get_parent(parent_id):
    if parent_id is None:
        return None
    h = _widgets.get(parent_id)
    if h is not None:
        return h
    if parent_id in _windows:
        return _windows[parent_id]
    return None


def _wx_parent(parent):
    """Return the wx.Window that newly-created children should be parented to."""
    if parent is None:
        return _hidden_root_panel()
    if isinstance(parent, _WindowHandle):
        panel = parent._props.get("_CONTENT_PANEL")
        if panel is None or not _is_alive(panel):
            _ensure_app()
            panel = wx.Panel(parent._tk)
            parent._props["_CONTENT_PANEL"] = panel
        return panel
    # _WidgetHandle container
    if parent._kind == "NOTEBOOK":
        return parent._tk
    if parent._kind == "TAB":
        # children live on the tab page's inner ScrolledPanel (see _CREATE TAB)
        scroll = parent._props.get("_SCROLL")
        if scroll is not None and _is_alive(scroll):
            return scroll
    return parent._tk


def _hidden_root_panel():
    """Fallback parent for orphan widgets (mirrors the original hidden root)."""
    win = _windows.get("_hidden_root")
    if win is None or not _is_alive(win._tk):
        _ensure_app()
        frame = wx.Frame(None, title="_hidden_root")
        frame.Hide()
        h = _WindowHandle(frame, "_hidden_root")
        _windows["_hidden_root"] = h
        panel = wx.Panel(frame)
        h._props["_CONTENT_PANEL"] = panel
        return panel
    panel = win._props.get("_CONTENT_PANEL")
    if panel is None or not _is_alive(panel):
        panel = wx.Panel(win._tk)
        win._props["_CONTENT_PANEL"] = panel
    return panel


def _resolve_id(wid):
    """Accept either a string id or a widget/window handle."""
    if isinstance(wid, str):
        return wid
    if hasattr(wid, "_id"):
        return wid._id
    return wid


def kind_matches(handle, kinds):
    return handle._kind in kinds


# ==================== WIDGET HANDLES ====================
# Style-3 fallback: any module-level function whose first parameter takes a
# handle ("h", "w", "win", "handle", "owner", "parent", "widget") can be
# called as a method on a handle -- ed.editor_set_font("Courier New", 8) is
# exactly gui.editor_set_font(ed, "Courier New", 8).  Programs therefore
# never need the gui.<function>(handle, ...) prefix form.
_factory_count = [0]


def _factory_seq():
    _factory_count[0] += 1
    return _factory_count[0]


_HANDLE_PARAM_NAMES = {"h", "w", "win", "handle", "owner", "parent", "widget"}
_handle_fn_cache = {}


def _attr_upper(name):
    """Uppercase an attribute name, splitting camelCase humps into
    underscores so `tabsSelect` resolves like `TABS_SELECT` (PyBASIC
    code uses camelCase naming by convention)."""
    s = str(name)
    if "_" not in s and s != s.upper() and s != s.lower():
        s = re.sub(r"(?<!^)(?=[A-Z])", "_", s)
    return s.upper()


def _handle_module_fn(name):
    """Module function taking a handle first, for `handle.fn(...)` access."""
    mod = sys.modules.get(__name__)
    if mod is None:
        return None
    fn = getattr(mod, name, None)
    if fn is None:
        fn = getattr(mod, name.lower(), None)
    if fn is None and any(c.isupper() for c in name[1:]):
        snake = _attr_upper(name).lower()
        fn = getattr(mod, snake, None)
    if fn is None or not callable(fn) or isinstance(fn, type):
        return None
    key = getattr(fn, "__name__", name)
    ok = _handle_fn_cache.get(key)
    if ok is None:
        try:
            params = list(inspect.signature(fn).parameters)
            ok = bool(params) and params[0] in _HANDLE_PARAM_NAMES
        except (TypeError, ValueError):
            ok = False
        _handle_fn_cache[key] = ok
    return fn if ok else None


class _WidgetHandle:
    """Proxy for a created widget.  Attribute get/set maps to widget properties.

    This is the heart of the declarative API: every ``widget.PROP = value`` and
    ``x = widget.PROP`` in a .pyb script routes through here.  Property names are
    case-insensitive and preserved identically to the original tkinter version
    (TEXT, VALUE, ITEMS, SEL, CHECKED, ENABLED, VISIBLE, WIDTH, HEIGHT, ...).
    """

    def __init__(self, wx_widget, kind, wid):
        object.__setattr__(self, "_tk", wx_widget)
        object.__setattr__(self, "_kind", kind)
        object.__setattr__(self, "_id", wid)
        object.__setattr__(self, "_props", {})

    # --- property reads ---
    def __getattr__(self, name):
        if name.startswith("_"):
            return object.__getattribute__(self, name)
        wx_w = object.__getattribute__(self, "_tk")
        kind = object.__getattribute__(self, "_kind")
        props = object.__getattribute__(self, "_props")
        name_up = _attr_upper(name)
        try:
            if name_up == "VALUE":
                if kind == "ENTRY":
                    return _safe(wx_w.GetValue) or ""
                if kind == "TEXTAREA":
                    return _safe(wx_w.GetValue) or ""
                if kind == "RICHTEXT":
                    return _safe(wx_w.GetValue) or ""
                if kind == "EDITOR":
                    return _safe(wx_w.GetText) or ""
                if kind in ("CHECKBOX", "RADIO"):
                    return bool(_safe(wx_w.GetValue))
                if kind == "COMBOBOX":
                    return _safe(wx_w.GetValue) or ""
                if kind == "CHOICE":
                    sel = _safe(wx_w.GetSelection)
                    return _safe(wx_w.GetString, sel) if sel is not None and sel >= 0 else ""
                if kind == "LISTBOX":
                    sels = _safe(wx_w.GetSelections) or []
                    return list(sels) if props.get("MULTI") else (sels[0] if sels else -1)
                if kind in ("SPINBOX", "SLIDER", "PROGRESS"):
                    return _safe(wx_w.GetValue)
                if kind == "DATEPICKER":
                    return calendar_value(wx_w)
                if kind == "TIMEPICKER":
                    return timepicker_value(wx_w)
                if kind == "CALENDAR":
                    return calendar_value(wx_w)
                if kind == "TOGGLEBUTTON":
                    return bool(_safe(wx_w.GetValue))
            if name_up == "TEXT":
                if kind in ("LABEL", "BUTTON", "CHECKBOX", "RADIO", "STATUS_BAR", "HYPERLINK"):
                    return _safe(wx_w.GetLabel) or ""
                if kind == "TOGGLEBUTTON":
                    return _safe(wx_w.GetLabel) or ""
                if kind == "WINDOW":
                    return _safe(wx_w.GetTitle) or ""
            if name_up == "TITLE":
                if kind in ("FRAME", "GROUPBOX"):
                    box = props.get("_STATICBOX")
                    return _safe(box.GetLabel) if box is not None else ""
                if kind == "TAB":
                    nb = props.get("_NOTEBOOK")
                    if nb is not None and _is_alive(nb):
                        idx = props.get("_PAGE_INDEX")
                        return _safe(nb.GetPageText, idx) or ""
                if kind == "WINDOW":
                    return _safe(wx_w.GetTitle) or ""
            if name_up == "ITEMS":
                if kind in ("COMBOBOX", "CHOICE", "LISTBOX"):
                    return _safe(wx_w.GetStrings) or []
            if name_up == "SEL":
                if kind == "LISTBOX":
                    sels = _safe(wx_w.GetSelections) or []
                    return sels[0] if sels else -1
                if kind in ("COMBOBOX", "CHOICE"):
                    return _safe(wx_w.GetSelection) or -1
                if kind == "TABLE":
                    return _safe(wx_w.GetFirstSelected)
                if kind == "TREEVIEW":
                    return _tree_selected(wx_w)
            if name_up == "CHECKED":
                if kind in ("CHECKBOX", "RADIO"):
                    return bool(_safe(wx_w.GetValue))
            if name_up == "ENABLED":
                return _is_enabled(wx_w)
            if name_up == "VISIBLE":
                return _is_visible(wx_w)
            if name_up == "WIDTH" and kind == "WINDOW":
                return _safe(wx_w.GetSize).width
            if name_up == "HEIGHT" and kind == "WINDOW":
                return _safe(wx_w.GetSize).height
            if name_up == "ITEM_COUNT":
                if kind == "LISTBOX":
                    return _safe(wx_w.GetCount) or 0
                if kind in ("COMBOBOX", "CHOICE"):
                    return _safe(wx_w.GetCount) or 0
                if kind == "TABLE":
                    return _safe(wx_w.GetItemCount) or 0
            if name_up == "DROPPED_FILES":
                return props.get("_DROPPED_FILES", [])
            if name_up == "ROWS":
                if kind == "DATAGRID":
                    return _safe(wx_w.GetNumberRows) or 0
            if name_up == "COLS":
                if kind == "DATAGRID":
                    return _safe(wx_w.GetNumberCols) or 0
            # --- kind-specific member methods / properties (no gui. prefix) ---
            # These let event handlers read/act on a widget through the handle
            # itself (e.g. fruits.SELECTION, people.APPEND([...]), note.BOLD())
            # instead of calling gui.listbox_get / gui.table_add_row / ... .
            if name_up == "SELECTION" and kind == "LISTBOX":
                return listbox_get(self)
            if name_up == "APPEND" and kind == "TABLE":
                return lambda values: table_add_row(self, values)
            if name_up == "BOLD" and kind == "RICHTEXT":
                return lambda: richtext_bold(self)
            # Canvas method-style drawing: cv.CIRCLE(...) returns a callable
            # that draws on the canvas (same signature as gui.CANVAS_*).
            if kind == "CANVAS":
                cid = object.__getattribute__(self, "_id")
                if name_up == "CIRCLE":
                    return lambda x, y, r, fill=None, outline="#d4d4d4": \
                        _CANVAS_OVAL(cid, x - r, y - r, x + r, y + r, fill, outline)
                if name_up == "OVAL":
                    return lambda x1, y1, x2, y2, fill=None, outline="#d4d4d4": \
                        _CANVAS_OVAL(cid, x1, y1, x2, y2, fill, outline)
                if name_up == "LINE":
                    return lambda x1, y1, x2, y2, color="#d4d4d4": \
                        _CANVAS_LINE(cid, x1, y1, x2, y2, color)
                if name_up == "RECT":
                    return lambda x1, y1, x2, y2, fill=None, outline="#d4d4d4": \
                        _CANVAS_RECT(cid, x1, y1, x2, y2, fill, outline)
                if name_up == "TEXT":
                    return lambda x, y, text, color="#d4d4d4": \
                        _CANVAS_TEXT(cid, x, y, text, color)
                if name_up == "CLEAR":
                    return lambda: _CANVAS_CLEAR(cid)
                if name_up == "LINE_WIDTH":
                    return lambda wpx: canvas_line_width(self, wpx)
            # Generic kind-method registry (see _HANDLE_METHODS below): maps
            # (KIND, METHOD) -> module function; handle passed as first arg.
            fn = _HANDLE_METHODS.get((kind, name_up))
            if fn is not None:
                return lambda *a, **k: fn(self, *a, **k)
            # Style-3 fallback: any module function taking a handle first
            # is callable as a method (see _handle_module_fn above).
            mfn = _handle_module_fn(name)
            if mfn is not None:
                return lambda *a, **k: mfn(self, *a, **k)
        except Exception as e:
            _log.error("read error %s.%s: %s", kind, name_up, e)
            return None
        if name_up in props:
            return props[name_up]
        raw_attr = getattr(wx_w, name, None)
        if raw_attr is not None:
            return raw_attr
        return None

    # --- property writes ---
    def __setattr__(self, name, value):
        if name.startswith("_"):
            object.__setattr__(self, name, value)
            return
        wx_w = object.__getattribute__(self, "_tk")
        kind = object.__getattribute__(self, "_kind")
        props = object.__getattribute__(self, "_props")
        name_up = _attr_upper(name)
        props[name_up] = value
        try:
            _apply_widget_prop(self, wx_w, kind, props, name_up, value)
        except Exception as e:
            _log.error("write error %s.%s = %r: %s", kind, name_up, value, e)

    def __repr__(self):
        return f"<gui.{object.__getattribute__(self, '_kind')} id={object.__getattribute__(self, '_id')}>"


class _WindowHandle:
    """Wrapper for a top-level wx window (Frame or Dialog)."""

    def __init__(self, wx_window, wid, kind=None):
        object.__setattr__(self, "_tk", wx_window)
        object.__setattr__(self, "_id", wid)
        object.__setattr__(self, "_kind", kind or "WINDOW")
        object.__setattr__(self, "_props", {})

    def __getattr__(self, name):
        if name.startswith("_"):
            return object.__getattribute__(self, name)
        wx_w = object.__getattribute__(self, "_tk")
        props = object.__getattribute__(self, "_props")
        name_up = _attr_upper(name)
        if name_up == "TITLE":
            return _safe(wx_w.GetTitle) or ""
        if name_up == "WIDTH":
            return _safe(wx_w.GetSize).width
        if name_up == "HEIGHT":
            return _safe(wx_w.GetSize).height
        if name_up == "DROPPED_FILES":
            return props.get("_DROPPED_FILES", [])
        mfn = _handle_module_fn(name)
        if mfn is not None:
            return lambda *a, **k: mfn(self, *a, **k)
        return props.get(name_up)

    def __setattr__(self, name, value):
        if name.startswith("_"):
            object.__setattr__(self, name, value)
            return
        wx_w = object.__getattribute__(self, "_tk")
        props = object.__getattribute__(self, "_props")
        name_up = _attr_upper(name)
        props[name_up] = value
        try:
            _apply_window_prop(self, wx_w, props, name_up, value)
        except Exception as e:
            _log.error("window write error %s: %s", name_up, e)

    def __repr__(self):
        return f"<gui.{object.__getattribute__(self, '_kind')} id={object.__getattribute__(self, '_id')}>"


# ==================== PROPERTY APPLICATION ====================
def _apply_window_prop(handle, wx_w, props, name_up, value):
    """Apply a property write to a top-level window handle."""
    if name_up == "TITLE":
        _safe(wx_w.SetTitle, str(value))
        return
    if name_up == "WIDTH":
        props["WIDTH"] = _safe_int(value)
        h = _safe_int(props.get("HEIGHT", 400))
        _safe(wx_w.SetSize, wx.Size(_scale(props["WIDTH"]), _scale(h)))
        return
    if name_up == "HEIGHT":
        props["HEIGHT"] = _safe_int(value)
        w = _safe_int(props.get("WIDTH", 600))
        _safe(wx_w.SetSize, wx.Size(_scale(w), _scale(props["HEIGHT"])))
        return
    if name_up == "RESIZABLE":
        _safe(wx_w.SetResizable, bool(value) and bool(value))
        try:
            wx_w.EnableMaximizeButton(bool(value))
        except Exception:
            pass
        return
    if name_up == "BG":
        _set_bg(wx_w, value)
        return
    if name_up == "MODAL":
        props["MODAL"] = bool(value)
        return
    if name_up == "CENTER":
        props["CENTER"] = bool(value)
        try:
            if isinstance(wx_w, wx.Dialog):
                _safe(wx_w.CenterOnParent)
            else:
                _safe(wx_w.CenterOnScreen)
        except Exception:
            pass
        return
    if name_up == "AUTOFIT":
        props["AUTOFIT"] = bool(value)
        if bool(value):
            panel = props.get("_CONTENT_PANEL")
            _window_autofit(wx_w, panel if _is_alive(panel) else None)
        return
    if name_up == "TOPLEVEL":
        return


def _window_autofit(frame, panel):
    """Grow a frame if its content needs more room than the frame provides.

    Never shrinks: a window already large enough keeps its size, and the
    result is capped at the work area of the primary display.
    """
    try:
        target = panel if (panel is not None and _is_alive(panel)) else frame
        need = None
        for getter in ("GetEffectiveMinSize", "GetBestSize"):
            fn = getattr(target, getter, None)
            if fn is None:
                continue
            try:
                cand = fn()
            except Exception:
                cand = None
            if cand is not None and hasattr(cand, "width"):
                need = cand
                break
        if need is None or not hasattr(need, "width"):
            sizer = getattr(target, "GetSizer", None)
            if sizer is None:
                return
            need = sizer().GetMinSize()
            if not hasattr(need, "width"):
                return
        cur = frame.GetClientSize()
        w2 = max(cur.width, _scale(_safe_int(need.width)))
        h2 = max(cur.height, _scale(_safe_int(need.height)))
        try:
            wa = wx.ClientDisplayRect()
            w2 = min(w2, _safe_int(wa[2]))
            h2 = min(h2, _safe_int(wa[3]))
        except Exception:
            pass
        if w2 > cur.width or h2 > cur.height:
            frame.SetClientSize(wx.Size(w2, h2))
            frame.Layout()
    except Exception as e:
        _log.warning("_window_autofit: %s", e)


def _apply_widget_prop(handle, wx_w, kind, props, name_up, value):
    """Apply a property write to a leaf/container widget handle (wx-backed)."""
    # ---- text / title / caption ----
    if name_up == "TEXT":
        if kind in ("LABEL", "BUTTON", "CHECKBOX", "RADIO", "STATUS_BAR", "HYPERLINK"):
            _safe(wx_w.SetLabel, str(value))
            return
        if kind == "TOGGLEBUTTON":
            _safe(wx_w.SetLabel, str(value))
            return
        if kind == "TOOLBUTTON":
            mid = props.get("_TOOL_ID")
            if not props.get("_SEPARATOR") and mid is not None:
                label = str(value)
                setter = getattr(wx_w, "SetToolLongLabel", None) or getattr(wx_w, "SetToolShortLabel", None)
                if setter is not None:
                    _safe(setter, mid, label)
                else:
                    ctrl = _safe(wx_w.FindControl, mid)
                    if ctrl is not None:
                        _safe(ctrl.SetLabel, label)
            return
        if kind == "ENTRY":
            _safe(wx_w.ChangeValue, str(value))
            return
        if kind in ("TEXTAREA", "RICHTEXT"):
            _safe(wx_w.SetValue, str(value))
            return
        if kind == "EDITOR":
            _safe(wx_w.SetText, str(value))
            return
        if kind == "SEARCH":
            _safe(wx_w.SetValue, str(value))
            return
    if name_up == "ICON" and kind == "TOOLBUTTON":
        mid = props.get("_TOOL_ID")
        if mid is not None and not props.get("_SEPARATOR"):
            bmp = _toolbar_icon_bitmap(value) if value else _toolbar_default_bitmap()
            if not getattr(bmp, "IsOk", lambda: False)():
                bmp = _toolbar_default_bitmap()
            _safe(wx_w.SetToolNormalBitmap, mid, bmp)
            _safe(wx_w.Realize)
        return
    if name_up == "TITLE":
        if kind in ("FRAME", "GROUPBOX"):
            box = props.get("_STATICBOX")
            if box is not None and _is_alive(box):
                _safe(box.SetLabel, str(value))
            props["TITLE"] = str(value)
            return
        if kind == "TAB":
            nb = props.get("_NOTEBOOK")
            if nb is not None and _is_alive(nb):
                _safe(nb.SetPageText, props.get("_PAGE_INDEX", 0), str(value))
            return
        if kind == "MENU":
            mb = props.get("_MENUBAR")
            idx = props.get("_MENU_INDEX")
            if mb is not None and _is_alive(mb) and idx is not None:
                _safe(mb.SetMenuLabel, idx, str(value))
            return
    if name_up == "CAPTION" and kind in ("FRAME", "GROUPBOX"):
        box = props.get("_STATICBOX")
        if box is not None and _is_alive(box):
            _safe(box.SetLabel, str(value))
        return

    # ---- value ----
    if name_up == "VALUE":
        if kind == "ENTRY":
            _safe(wx_w.ChangeValue, str(value))
            return
        if kind in ("TEXTAREA", "RICHTEXT"):
            _safe(wx_w.SetValue, str(value))
            return
        if kind == "EDITOR":
            _safe(wx_w.SetText, str(value))
            return
        if kind in ("CHECKBOX", "RADIO"):
            _safe(wx_w.SetValue, bool(value))
            return
        if kind == "COMBOBOX":
            _safe(wx_w.SetValue, str(value))
            return
        if kind == "CHOICE":
            try:
                _safe(wx_w.SetSelection, int(value))
            except Exception:
                _safe(wx_w.SetStringSelection, str(value))
            return
        if kind == "LISTBOX":
            _safe(wx_w.SetSelection, int(value))
            return
        if kind in ("SPINBOX", "SLIDER"):
            _safe(wx_w.SetValue, _safe_int(value))
            return
        if kind == "PROGRESS":
            _safe(wx_w.SetValue, _safe_int(value))
            return
        if kind == "DATEPICKER":
            if isinstance(value, str):
                _set_calendar_date(wx_w, value)
            else:
                _safe(wx_w.SetValue, value)
            return
        if kind == "TIMEPICKER":
            _set_time_value(wx_w, value)
            return
        if kind == "CALENDAR":
            _set_calendar_date(wx_w, value)
            return
        if kind == "TOGGLEBUTTON":
            _safe(wx_w.SetValue, bool(value))
            return
        if kind == "SEARCH":
            _safe(wx_w.SetValue, str(value))
            return

    # ---- items ----
    # ---- declarative data-population properties ----
    # These let a .pyb script populate menus / tables / trees / grids inside the
    # CREATE block instead of calling gui.menu_add / gui.table_add_row / ... at
    # the top level.  Each is applied at SET time, in source order.
    if name_up == "ITEMS" and kind == "MENU":
        # ITEMS = [[label, handler], ...]  (handler is a SUB reference)
        for spec in (value or []):
            if isinstance(spec, (list, tuple)) and len(spec) >= 2:
                accel = str(spec[2]) if len(spec) >= 3 and spec[2] else None
                menu_add(handle, str(spec[0]), spec[1], accel=accel)
            else:
                menu_add(handle, str(spec), None)
        return
    if name_up == "ROWS" and kind == "TABLE":
        for row in (value or []):
            table_add_row(handle, list(row) if isinstance(row, (list, tuple)) else [row])
        return
    if name_up == "NODES" and kind == "TREEVIEW":
        _populate_tree(handle, value)
        return
    if name_up == "CELLS" and kind == "DATAGRID":
        for r, row in enumerate(value or []):
            cells = row if isinstance(row, (list, tuple)) else [row]
            for c, v in enumerate(cells):
                datagrid_set_cell(handle, r, c, v)
        _grid_autosize(wx_w)
        return
    if name_up == "FORMULAS" and kind == "DATAGRID":
        for spec in (value or []):
            if isinstance(spec, (list, tuple)) and len(spec) >= 3:
                datagrid_set_formula(handle, _safe_int(spec[0]), _safe_int(spec[1]), str(spec[2]))
        return

    if name_up == "ITEMS":
        items = [str(x) for x in (value or [])]
        if kind in ("COMBOBOX", "CHOICE", "LISTBOX"):
            _safe(wx_w.Clear)
            if items:
                _safe(wx_w.Append, items)
        return
    if name_up == "SEL":
        if kind in ("LISTBOX", "COMBOBOX", "CHOICE"):
            _safe(wx_w.SetSelection, _safe_int(value, wx.NOT_FOUND))
            return
        if kind == "TABLE":
            _safe(wx_w.Select, _safe_int(value), True)
            return

    # ---- checked / enabled / visible ----
    if name_up == "CHECKED" and kind in ("CHECKBOX", "RADIO"):
        _safe(wx_w.SetValue, bool(value))
        return
    if name_up == "ENABLED":
        _enable(wx_w, bool(value))
        return
    if name_up == "VISIBLE":
        if bool(value):
            _show(wx_w)
        else:
            _hide(wx_w)
        return
    if name_up == "FOCUS":
        if bool(value):
            _safe(wx_w.SetFocus)
        return

    # ---- geometry ----
    if name_up == "WIDTH":
        if kind == "CANVAS":
            _safe(wx_w.SetSize, wx.Size(_scale(_safe_int(value)), -1))
            _safe(wx_w.SetMinSize, wx.Size(_scale(_safe_int(value)),
                                           wx_w.GetMinSize().height))
        elif kind == "IMAGE":
            _load_image(wx_w, props.get("SOURCE"), value, props.get("HEIGHT"), props.get("FIT"))
        return
    if name_up == "HEIGHT":
        if kind == "CANVAS":
            _safe(wx_w.SetSize, wx.Size(-1, _scale(_safe_int(value))))
            _safe(wx_w.SetMinSize, wx.Size(wx_w.GetMinSize().width,
                                           _scale(_safe_int(value))))
        elif kind == "IMAGE":
            _load_image(wx_w, props.get("SOURCE"), props.get("WIDTH"), value, props.get("FIT"))
        else:
            # Default: a minimum height (widgets still stretch when their
            # container gives them more space).
            _safe(wx_w.SetMinSize, wx.Size(wx_w.GetMinSize().width,
                                           _scale(_safe_int(value))))
        return

    # ---- styling ----
    if name_up == "FONT":
        fam, size, weight, style = _parse_font(value)
        _set_font(wx_w, fam, size, weight=weight, style=style)
        return
    if name_up == "FG":
        _set_fg(wx_w, value)
        return
    if name_up == "BG":
        _set_bg(wx_w, value)
        return
    if name_up == "TOOLTIP":
        _set_tooltip(wx_w, value)
        return

    # ---- layout hints (stored, consumed by the layout engine at SHOW) ----
    if name_up in ("PADDING", "SPACING", "ALIGN", "FILL", "EXPAND", "WEIGHT",
                   "ROW", "COL", "PLACE", "MULTI"):
        return
    if name_up == "PLACE":
        if isinstance(value, (list, tuple)) and len(value) >= 2:
            props["ROW"] = _safe_int(value[0])
            props["COL"] = _safe_int(value[1])
        return

    # ---- text-area / entry specifics ----
    if name_up == "ROWS" and kind in ("TEXTAREA", "RICHTEXT", "EDITOR"):
        # approximate row count via a min height
        _safe(wx_w.SetMinSize, wx.Size(-1, _scale(_safe_int(value) * 18)))
        return
    if name_up == "COLS" and kind in ("TEXTAREA", "RICHTEXT", "EDITOR"):
        _safe(wx_w.SetMinSize, wx.Size(_scale(_safe_int(value) * 7), -1))
        return
    if name_up == "WRAP":
        if kind == "ENTRY":
            # wx TextCtrl single-line has no wrap toggle; ignore
            return
        if kind in ("TEXTAREA", "RICHTEXT", "EDITOR"):
            try:
                wx_w.SetWindowStyleFlag((wx_w.GetWindowStyleFlag() & ~wx.TE_DONTWRAP) if value
                                        else (wx_w.GetWindowStyleFlag() | wx.TE_DONTWRAP))
            except Exception:
                pass
        return
    if name_up == "READONLY":
        if kind in ("ENTRY", "TEXTAREA", "SEARCH"):
            _safe(wx_w.SetEditable, not bool(value))
        elif kind == "RICHTEXT":
            _safe(wx_w.SetEditable, not bool(value))
        elif kind == "EDITOR":
            _safe(wx_w.SetReadOnly, bool(value))
        return
    if name_up == "PLACEHOLDER":
        # wx has no native placeholder before 4.1; we emulate via focus events.
        props["_PLACEHOLDER"] = str(value)
        _install_placeholder(wx_w, props)
        return

    # ---- range widgets ----
    if name_up == "MIN":
        if kind == "SPINBOX":
            _safe(wx_w.SetMin, _safe_int(value))
        elif kind == "SLIDER":
            _safe(wx_w.SetMin, _safe_int(value))
        elif kind == "PROGRESS":
            _safe(wx_w.SetRange, _safe_int(value) + 1)
        return
    if name_up == "MAX":
        if kind == "SPINBOX":
            _safe(wx_w.SetMax, _safe_int(value))
        elif kind == "SLIDER":
            _safe(wx_w.SetMax, _safe_int(value))
        elif kind == "PROGRESS":
            _safe(wx_w.SetRange, _safe_int(value))
        return
    if name_up == "STEP":
        if kind == "SPINBOX":
            _safe(wx_w.SetIncrement, _safe_int(value, 1))
        return
    if name_up == "ORIENT":
        if kind == "SLIDER":
            _safe(wx_w.SetWindowStyleFlag,
                  wx.SL_HORIZONTAL if str(value).upper() in ("H", "HORIZONTAL")
                  else wx.SL_VERTICAL)
        elif kind == "SEPARATOR":
            _safe(wx_w.SetWindowStyleFlag,
                  wx.LI_HORIZONTAL if str(value).upper() in ("H", "HORIZONTAL")
                  else wx.LI_VERTICAL)
        elif kind == "PROGRESS":
            _safe(wx_w.SetWindowStyleFlag,
                  wx.GA_HORIZONTAL if str(value).upper() in ("H", "HORIZONTAL")
                  else wx.GA_VERTICAL)
        return

    # ---- image ----
    if name_up == "SOURCE" and kind == "IMAGE":
        _load_image(wx_w, value, props.get("WIDTH"), props.get("HEIGHT"), props.get("FIT"))
        return
    if name_up == "FIT" and kind == "IMAGE":
        _load_image(wx_w, props.get("SOURCE"), props.get("WIDTH"), props.get("HEIGHT"), value)
        return

    # ---- grid / table specifics ----
    if name_up == "COLUMNS" and kind in ("TABLE", "TREEVIEW", "FILETREE"):
        _set_columns(wx_w, kind, value)
        return


def _install_placeholder(entry, props):
    """Emulate a placeholder on a wx.TextCtrl via focus events (idempotent)."""
    if getattr(entry, "_ph_bound", False):
        _refresh_placeholder(entry, props)
        return
    entry._ph_bound = True

    def on_focus(evt, e=entry, p=props):
        if _is_alive(e):
            cur = _safe(e.GetValue) or ""
            if cur == p.get("_PLACEHOLDER", ""):
                _safe(e.ChangeValue, "")
                _set_fg(e, _THEME["field_fg"] or "#000000")
        evt.Skip()

    def on_kill(evt, e=entry, p=props):
        if _is_alive(e):
            cur = _safe(e.GetValue) or ""
            if cur == "" and p.get("_PLACEHOLDER"):
                _safe(e.ChangeValue, p["_PLACEHOLDER"])
                _set_fg(e, _THEME["muted"])
        evt.Skip()

    _safe(entry.Bind, wx.EVT_SET_FOCUS, on_focus)
    _safe(entry.Bind, wx.EVT_KILL_FOCUS, on_kill)
    _refresh_placeholder(entry, props)


def _refresh_placeholder(entry, props):
    ph = props.get("_PLACEHOLDER")
    if ph and (_safe(entry.GetValue) or "") == "":
        if _is_alive(entry):
            _safe(entry.ChangeValue, ph)
            _set_fg(entry, _THEME["muted"])


def _set_columns(ctrl, kind, value):
    """Configure columns for a TABLE (ListCtrl) or TREE (TreeCtrl with columns)."""
    if kind == "TABLE" and _is_alive(ctrl):
        try:
            cols = value if isinstance(value, (list, tuple)) else [value]
            n = ctrl.GetColumnCount()
            for i in range(n):
                ctrl.DeleteColumn(0)
            for i, c in enumerate(cols):
                label = c if isinstance(c, str) else (c[0] if isinstance(c, (list, tuple)) else str(c))
                w = 120
                if isinstance(c, (list, tuple)) and len(c) > 1:
                    w = _safe_int(c[1], 120)
                ctrl.InsertColumn(i, str(label), width=_scale(w))
        except Exception as e:
            _log.warning("set_columns: %s", e)


def _tree_selected(tree):
    """Return the id of the currently selected tree item (or None)."""
    if not _is_alive(tree):
        return None
    try:
        item = tree.GetSelection()
        if item is None or not item.IsOk():
            return None
        data = tree.GetItemData(item)
        return data if isinstance(data, str) else (tree.GetItemText(item) if item.IsOk() else None)
    except Exception:
        return None


# ==================== IMAGE LOADING ====================
def _load_image(static_bitmap, source, width, height, fit):
    """Load an image into a wx.StaticBitmap with optional fit modes."""
    if not source or not _is_alive(static_bitmap):
        return
    try:
        img = wx.Image(str(source), wx.BITMAP_TYPE_ANY)
        if not img.IsOk():
            _safe(static_bitmap.SetLabel, f"[image error: {source}]")
            return
        iw, ih = img.GetWidth(), img.GetHeight()
        w = _scale(_safe_int(width)) if width else iw
        h = _scale(_safe_int(height)) if height else ih
        fit = str(fit).lower() if fit else "none"
        if fit == "stretch":
            img = img.Scale(w, h, wx.IMAGE_QUALITY_HIGH)
        elif fit == "contain":
            ratio = min(w / iw, h / ih) if iw and ih else 1.0
            img = img.Scale(max(1, int(iw * ratio)), max(1, int(ih * ratio)), wx.IMAGE_QUALITY_HIGH)
        elif fit == "cover":
            ratio = max(w / iw, h / ih) if iw and ih else 1.0
            img = img.Scale(max(1, int(iw * ratio)), max(1, int(ih * ratio)), wx.IMAGE_QUALITY_HIGH)
        elif width or height:
            img = img.Scale(w or iw, h or ih, wx.IMAGE_QUALITY_HIGH)
        bmp = img.ConvertToBitmap()
        _safe(static_bitmap.SetBitmap, bmp)
    except Exception as e:
        _safe(static_bitmap.SetLabel, f"[image error: {e}]")


# ==================== CREATION ====================
def _make_leaf(w, kind, wid):
    h = _WidgetHandle(w, kind, wid)
    h._props["LAYOUT"] = "add"
    _widgets[wid] = h
    _registry.register(kind.lower(), w)
    return h


def _make_container(w, kind, wid):
    h = _WidgetHandle(w, kind, wid)
    h._props["LAYOUT"] = "sizer"
    h._props["CHILDREN"] = []
    _widgets[wid] = h
    _registry.register(kind.lower(), w)
    return h


def _CREATE(kind, wid, parent_id=None):
    if _WEB is not None:
        return _WEB.create(kind, wid, parent_id)
    """Create a widget.  Returns the handle (also stored in _widgets / _windows)."""
    kind = kind.upper()
    _ensure_app()
    parent = _get_parent(parent_id)

    # ---------- top-level windows ----------
    if kind == "WINDOW":
        frame = wx.Frame(None, title=str(wid),
                         size=(_scale(600), _scale(400)),
                         style=wx.DEFAULT_FRAME_STYLE)
        global _main_window
        _main_window = frame
        _bind_hotkey_hook(frame)
        frame.Bind(wx.EVT_CLOSE, _window_default_close)
        _registry.register("window", frame)
        h = _WindowHandle(frame, wid, kind="WINDOW")
        _windows[wid] = h
        return h

    if kind == "DIALOG":
        parent_wx = _wx_parent(parent) if parent is not None else None
        dlg = wx.Dialog(parent_wx, title=str(wid),
                        size=(_scale(400), _scale(200)))
        _registry.register("dialog", dlg)
        h = _WindowHandle(dlg, wid, kind="DIALOG")
        _windows[wid] = h
        return h

    parent_wx = _wx_parent(parent)

    # ---------- toolbar children (declarative toolbar buttons) ----------
    # BUTTON and SEPARATOR inside a CREATE TOOLBAR become toolbar tools
    # instead of ordinary widgets — same declaration shape as every other
    # widget (TEXT, ICON, ON CLICK), no imperative toolbar_add_* calls.
    if getattr(parent, "_kind", None) == "TOOLBAR" and kind in ("BUTTON", "SEPARATOR"):
        tb = parent._tk
        if kind == "BUTTON":
            mid = toolbar_add_button(tb, str(wid))
            h = _WidgetHandle(tb, "TOOLBUTTON", wid)
            h._props["_TOOL_ID"] = mid
            _widgets[wid] = h
            return h
        toolbar_add_separator(tb)
        h = _WidgetHandle(tb, "TOOLBUTTON", wid)
        h._props["_SEPARATOR"] = True
        _widgets[wid] = h
        return h

    # ---------- containers ----------
    if kind in ("VBOX", "HBOX", "PANEL", "SCROLLAREA"):
        panel = wx.Panel(parent_wx)
        return _make_container(panel, kind, wid)
    if kind in ("FRAME", "GROUPBOX"):
        panel = wx.Panel(parent_wx)
        box = wx.StaticBox(panel, label=str(wid))
        h = _make_container(panel, kind, wid)
        h._props["_STATICBOX"] = box
        return h
    if kind in ("GRID", "FORM"):
        panel = wx.Panel(parent_wx)
        return _make_container(panel, kind, wid)
    if kind == "NOTEBOOK":
        nb = wx.Notebook(parent_wx)
        return _make_container(nb, kind, wid)
    if kind == "TAB":
        # parent must be a NOTEBOOK
        nb = parent._tk if (parent is not None and parent._kind == "NOTEBOOK") else None
        panel = wx.Panel(nb if nb is not None else parent_wx)
        idx = 0
        if nb is not None and _is_alive(nb):
            _safe(nb.AddPage, panel, str(wid))
            idx = _safe(nb.GetPageCount) - 1
        h = _make_container(panel, kind, wid)
        # Tab pages scroll: children live on an inner ScrolledPanel so
        # overflowing content grows scrollbars instead of crushed controls
        # (wx crushes proportion-1 items below their min size when a fixed
        # sizer runs out of space — tkinter clipped the bottom instead, but a
        # scrollbar is the least-surprising behavior here).
        try:
            if _scrolledpanel is not None:
                scroll = _scrolledpanel.ScrolledPanel(panel, style=wx.TAB_TRAVERSAL)
            else:
                scroll = wx.ScrolledWindow(panel, style=wx.VSCROLL | wx.HSCROLL)
            page_sizer = wx.BoxSizer(wx.VERTICAL)
            _safe(panel.SetSizer, page_sizer)
            _safe(page_sizer.Add, scroll, 1, wx.EXPAND | wx.ALL, 0)
            h._props["_SCROLL"] = scroll
        except Exception as e:
            _log.warning("TAB scroll panel: %s", e)
        h._props["_NOTEBOOK"] = nb
        h._props["_PAGE_INDEX"] = idx
        return h
    if kind == "SCROLLFRAME":
        if _scrolledpanel is not None:
            sp = _scrolledpanel.ScrolledPanel(parent_wx, style=wx.TAB_TRAVERSAL | wx.VSCROLL)
            _safe(sp.SetScrollRate, _scale(15), _scale(15))
        else:
            sp = wx.ScrolledWindow(parent_wx, style=wx.VSCROLL | wx.HSCROLL)
            _safe(sp.SetScrollRate, _scale(5), _scale(5))
        return _make_container(sp, kind, wid)
    if kind == "SPLITTER":
        sp = wx.SplitterWindow(parent_wx, style=wx.SP_3D)
        return _make_container(sp, kind, wid)

    # ---------- leaf widgets ----------
    if kind == "LABEL":
        w = wx.StaticText(parent_wx, label="")
        return _make_leaf(w, kind, wid)
    if kind == "BUTTON":
        w = wx.Button(parent_wx, label="")
        return _make_leaf(w, kind, wid)
    if kind == "ENTRY":
        w = wx.TextCtrl(parent_wx, style=wx.TE_PROCESS_ENTER)
        return _make_leaf(w, kind, wid)
    if kind == "SEARCH":
        try:
            w = wx.SearchCtrl(parent_wx)
        except Exception:
            w = wx.TextCtrl(parent_wx)
        return _make_leaf(w, kind, wid)
    if kind == "TEXTAREA":
        w = wx.TextCtrl(parent_wx, style=wx.TE_MULTILINE | wx.TE_NOHIDESEL | wx.HSCROLL)
        return _make_leaf(w, kind, wid)
    if kind == "RICHTEXT":
        if not _HAS_RICHTEXT:
            w = wx.TextCtrl(parent_wx, style=wx.TE_MULTILINE | wx.VSCROLL | wx.HSCROLL)
        else:
            style = wx.TE_MULTILINE | wx.VSCROLL | wx.HSCROLL | wx.BORDER_SUNKEN
            try:
                style |= _rt.RE_MULTILINE
            except Exception:
                pass
            w = _rt.RichTextCtrl(parent_wx, name=str(wid), style=style)
        return _make_leaf(w, kind, wid)
    if kind == "EDITOR":
        if stc is None:
            w = wx.TextCtrl(parent_wx, style=wx.TE_MULTILINE | wx.HSCROLL)
        else:
            w = stc.StyledTextCtrl(parent_wx, style=wx.BORDER_NONE)
            _editor_init(w)
        return _make_leaf(w, kind, wid)
    if kind == "CHECKBOX":
        w = wx.CheckBox(parent_wx, label="")
        return _make_leaf(w, kind, wid)
    if kind == "RADIO":
        # Radios created in the same parent container form one group (the
        # first gets wx.RB_GROUP); separate containers get separate groups.
        # Cleared on reset_module_state so repeated runs behave identically.
        parent_key = id(parent_wx)
        style = wx.RB_GROUP if parent_key not in _radio_group_parents else 0
        _radio_group_parents.add(parent_key)
        w = wx.RadioButton(parent_wx, label="", style=style)
        return _make_leaf(w, kind, wid)
    if kind == "COMBOBOX":
        w = wx.ComboBox(parent_wx, style=wx.CB_READONLY)
        return _make_leaf(w, kind, wid)
    if kind == "CHOICE":
        w = wx.Choice(parent_wx)
        return _make_leaf(w, kind, wid)
    if kind == "LISTBOX":
        w = wx.ListBox(parent_wx)
        return _make_leaf(w, kind, wid)
    if kind == "SPINBOX":
        w = wx.SpinCtrl(parent_wx, min=0, max=100, initial=0)
        return _make_leaf(w, kind, wid)
    if kind == "SLIDER":
        w = wx.Slider(parent_wx, minValue=0, maxValue=100, value=0)
        return _make_leaf(w, kind, wid)
    if kind == "PROGRESS":
        w = wx.Gauge(parent_wx, range=100, style=wx.GA_HORIZONTAL)
        return _make_leaf(w, kind, wid)
    if kind == "STATUS_BAR":
        # A status bar attaches to the nearest top-level window.
        top = parent_wx
        try:
            top = top.GetTopLevelParent()
        except Exception:
            pass
        sb = None
        is_frame_chrome = False
        if isinstance(top, wx.Frame) and _is_alive(top):
            try:
                if top.GetStatusBar() is None:
                    sb = top.CreateStatusBar()
                else:
                    sb = top.GetStatusBar()
                is_frame_chrome = sb is not None
            except Exception:
                sb = None
        if sb is None:
            sb = wx.StaticText(parent_wx, label="", style=wx.ST_NO_AUTORESIZE | wx.BORDER_SUNKEN)
        h = _make_leaf(sb, "STATUS_BAR", wid)
        if is_frame_chrome:
            h._props["_FRAME_CHROME"] = True
        return h
    if kind == "SEPARATOR":
        w = wx.StaticLine(parent_wx, style=wx.LI_HORIZONTAL)
        return _make_leaf(w, kind, wid)
    if kind == "CANVAS":
        w = _GuiCanvas(parent_wx, _scale(200), _scale(200))
        _registry.register("canvas", w)
        h = _WidgetHandle(w, kind, wid)
        h._props["LAYOUT"] = "add"
        _widgets[wid] = h
        return h
    if kind == "IMAGE":
        w = wx.StaticBitmap(parent_wx, size=wx.Size(_scale(16), _scale(16)))
        return _make_leaf(w, kind, wid)
    if kind == "TREEVIEW":
        # TR_HIDE_ROOT + an implicit root mirrors tkinter's Treeview model:
        # NODES top-level entries appear as top-level nodes, and tree_add()
        # always has a valid parent to append to.
        w = wx.TreeCtrl(parent_wx, style=wx.TR_DEFAULT_STYLE | wx.TR_HAS_BUTTONS | wx.TR_HIDE_ROOT)
        _safe(w.AddRoot, "Root")
        # wx's default TreeCtrl best size is a fat 350px, which would force
        # horizontal scrolling when a tree is a column in an HBOX — keep the
        # declarative default modest; the sizer stretches it anyway.
        _safe(w.SetMinSize, wx.Size(_scale(80), -1))
        return _make_leaf(w, kind, wid)
    if kind == "FILETREE":
        w = wx.TreeCtrl(parent_wx, style=wx.TR_DEFAULT_STYLE | wx.TR_HAS_BUTTONS | wx.TR_HIDE_ROOT)
        w._pylua_paths = {}
        # keep the fat wx default best width out of sizer math (see TREEVIEW)
        _safe(w.SetMinSize, wx.Size(_scale(80), -1))
        return _make_leaf(w, kind, wid)
    if kind == "TABLE":
        w = wx.ListCtrl(parent_wx, style=wx.LC_REPORT | wx.BORDER_SUNKEN)
        return _make_leaf(w, kind, wid)
    if kind == "DATAGRID":
        g = _gridmod.Grid(parent_wx)
        _grid_init(g)
        return _make_leaf(g, kind, wid)
    if kind == "DATEPICKER":
        w = _adv.DatePickerCtrl(parent_wx)
        return _make_leaf(w, kind, wid)
    if kind == "TIMEPICKER":
        tp_cls = getattr(_adv, "TimePickerCtrl", None)
        if tp_cls is not None:
            w = tp_cls(parent_wx)
        else:
            w = wx.TextCtrl(parent_wx)
            w._PYBASIC_TIME_FALLBACK = True
        return _make_leaf(w, kind, wid)
    if kind == "CALENDAR":
        cal_cls = getattr(_adv, "CalendarCtrl", None)
        if cal_cls is not None:
            w = cal_cls(parent_wx)
        else:
            w = _adv.DatePickerCtrl(parent_wx)
        return _make_leaf(w, kind, wid)
    if kind == "TOGGLEBUTTON":
        w = wx.ToggleButton(parent_wx, label="")
        return _make_leaf(w, kind, wid)
    if kind == "SPACER":
        w = wx.Panel(parent_wx, size=wx.Size(_scale(1), _scale(1)))
        return _make_leaf(w, kind, wid)
    if kind == "WEBVIEW":
        if not _HAS_WEBVIEW:
            w = wx.StaticText(parent_wx, label="[webview unavailable]")
        else:
            try:
                w = _wx_html2.WebView.New(parent_wx)
            except Exception:
                w = wx.StaticText(parent_wx, label="[webview init failed]")
        _safe(w.SetMinSize, wx.Size(-1, _scale(200)))
        return _make_leaf(w, kind, wid)
    if kind in ("MENUBAR", "MENU", "TOOLBAR"):
        return _create_desktop_chrome(kind, wid, parent, parent_wx)

    # Fallback: a label naming the unknown kind
    w = wx.StaticText(parent_wx, label=f"[unknown: {kind}]")
    return _make_leaf(w, kind, wid)


def _create_desktop_chrome(kind, wid, parent, parent_wx):
    """Create MENUBAR / MENU / TOOLBAR attached to a top-level frame."""
    if kind == "MENUBAR":
        top = parent_wx.GetTopLevelParent() if isinstance(parent_wx, wx.Window) else None
        if isinstance(top, wx.Frame) and _is_alive(top):
            mb = top.GetMenuBar() or wx.MenuBar()
            if top.GetMenuBar() is None:
                _safe(top.SetMenuBar, mb)
            h = _WidgetHandle(mb, "MENUBAR", wid)
            h._props["CHILDREN"] = []
            _widgets[wid] = h
            _registry.register("menubar", mb)
            return h
        # no frame: create a detached menubar
        mb = wx.MenuBar()
        h = _WidgetHandle(mb, "MENUBAR", wid)
        h._props["CHILDREN"] = []
        _widgets[wid] = h
        return h
    if kind == "MENU":
        menu = wx.Menu()
        menubar = None
        menu_index = None
        if parent is not None and getattr(parent, "_kind", None) == "MENUBAR":
            parent._props.setdefault("CHILDREN", []).append(menu)
            label = str(wid)
            _safe(parent._tk.Append, menu, label)
            menubar = parent._tk
            try:
                menu_index = _safe(parent._tk.GetMenuCount) - 1
            except RuntimeError:
                menu_index = None
        h = _WidgetHandle(menu, "MENU", wid)
        h._props["CHILDREN"] = []
        h._props["_MENUBAR"] = menubar
        h._props["_MENU_INDEX"] = menu_index
        _widgets[wid] = h
        _registry.register("menu", menu)
        return h
    if kind == "TOOLBAR":
        top = parent_wx.GetTopLevelParent() if isinstance(parent_wx, wx.Window) else None
        tb = None
        if isinstance(top, wx.Frame) and _is_alive(top):
            try:
                tb = top.GetToolBar() or top.CreateToolBar()
            except Exception:
                tb = None
        if tb is None:
            tb = wx.ToolBar(parent_wx)
        h = _WidgetHandle(tb, "TOOLBAR", wid)
        h._props["CHILDREN"] = []
        _widgets[wid] = h
        _registry.register("toolbar", tb)
        return h


# ==================== SET / ADD ====================
def _SET(wid, prop, value):
    if _WEB is not None:
        return _WEB.set(wid, prop, value)
    """Set a property on a widget (called during CREATE processing)."""
    h = _widgets.get(wid) or _windows.get(wid)
    if h is None:
        return
    prop_up = prop.upper()
    h._props[prop_up] = value
    try:
        if isinstance(h, _WindowHandle):
            _apply_window_prop(h, h._tk, h._props, prop_up, value)
            return
        _apply_widget_prop(h, h._tk, h._kind, h._props, prop_up, value)
    except Exception as e:
        _log.error("_SET %s.%s = %r: %s", wid, prop, value, e)


def _ADD(parent_id, child_id):
    if _WEB is not None:
        return _WEB.add(parent_id, child_id)
    """Record a parent->child relationship for the deferred layout engine."""
    parent = _get_parent(parent_id)
    child = _widgets.get(child_id) or _windows.get(child_id)
    if parent is None or child is None:
        return
    if not hasattr(child, "_kind"):
        return
    child_kind = child._kind
    # Frame chrome (menubar / toolbar / a real status bar) attaches to the
    # top-level frame directly at creation time, so it must NOT be recorded
    # as a layout child of its declarative parent.  If it were, the layout
    # engine could try to sizer-manage it and trip wx's cross-parent
    # assertion on Windows (wxMSW).  Menus nested inside a menubar are
    # tracked there for completeness, but the menubar itself is not.
    is_chrome = child_kind in _CHROME_FRAME_KINDS or (
        child_kind == "STATUS_BAR" and child._props.get("_FRAME_CHROME")
    )
    parent_is_chrome = hasattr(parent, "_kind") and parent._kind in ("MENUBAR", "MENU", "TOOLBAR")
    if is_chrome and not parent_is_chrome:
        return
    if not hasattr(parent, "_kind"):
        try:
            parent._props.setdefault("CHILDREN", []).append(child)
        except Exception as e:
            _log.error("_ADD window-child: %s", e)
        return
    try:
        if parent._kind == "NOTEBOOK" and child._kind == "TAB":
            parent._props.setdefault("CHILDREN", []).append(child)
            return
        if parent._kind in ("MENUBAR", "MENU", "TOOLBAR"):
            if parent._kind == "TOOLBAR" and child._kind not in ("TOOLBUTTON",):
                # A declared non-button child of a toolbar (e.g. a search
                # ENTRY) embeds itself as a toolbar control.
                toolbar_add_control(parent._tk, child._tk)
            parent._props.setdefault("CHILDREN", []).append(child)
            return
        parent._props.setdefault("CHILDREN", []).append(child)
    except Exception as e:
        _log.error("_ADD %s <- %s: %s", parent_id, child_id, e)

# ==================== CANVAS (buffered paint) ====================
class _GuiCanvas(wx.Panel):
    """A drawing canvas that replays a command buffer on every EVT_PAINT.

    Uses wx.AutoBufferedPaintDC (double-buffered, no flicker) — exactly the
    pylua pattern.  Draw calls append closures; clearing empties the buffer.
    """

    def __init__(self, parent, w, h):
        super().__init__(parent, size=wx.Size(w, h))
        self._cmds = []
        self._bg = wx.Colour(255, 255, 255)
        self._font = None
        self.SetBackgroundStyle(wx.BG_STYLE_PAINT)
        self.Bind(wx.EVT_PAINT, self._on_paint)

    def _on_paint(self, evt):
        try:
            dc = wx.AutoBufferedPaintDC(self)
            dc.SetBackground(wx.Brush(self._bg))
            dc.Clear()
            if self._font is not None:
                try:
                    dc.SetFont(self._font)
                except Exception:
                    pass
            for cmd in self._cmds:
                try:
                    cmd(dc)
                except Exception:
                    _log.exception("canvas draw failed")
        except RuntimeError:
            pass


def _canvas_alive(cid):
    h = _widgets.get(cid)
    return h is not None and h._kind == "CANVAS" and _is_alive(h._tk) and hasattr(h._tk, "_cmds")


def _CANVAS_LINE(canvas_id, x1, y1, x2, y2, color="#d4d4d4"):
    if not _canvas_alive(canvas_id):
        return
    cv = _widgets[canvas_id]._tk
    _c = _to_wx_color(color) or wx.Colour(0, 0, 0)
    lw = int(getattr(cv, "_line_width", 2))

    def draw(dc, a=int(x1), b=int(y1), c=int(x2), d=int(y2), col=_c, wpx=lw):
        dc.SetPen(wx.Pen(col, wpx))
        dc.DrawLine(a, b, c, d)

    cv._cmds.append(draw)
    _safe(cv.Refresh)


def _CANVAS_RECT(canvas_id, x1, y1, x2, y2, fill=None, outline="#d4d4d4"):
    if not _canvas_alive(canvas_id):
        return
    cv = _widgets[canvas_id]._tk
    oc = _to_wx_color(outline) or wx.Colour(0, 0, 0)
    fc = _to_wx_color(fill)
    lw = int(getattr(cv, "_line_width", 2))

    def draw(dc, a=int(x1), b=int(y1), c=int(x2), d=int(y2), o=oc, f=fc, wpx=lw):
        dc.SetPen(wx.Pen(o, wpx))
        dc.SetBrush(wx.Brush(f) if f else wx.TRANSPARENT_BRUSH)
        dc.DrawRectangle(a, b, c - a, d - b)

    cv._cmds.append(draw)
    _safe(cv.Refresh)


def _CANVAS_OVAL(canvas_id, x1, y1, x2, y2, fill=None, outline="#d4d4d4"):
    if not _canvas_alive(canvas_id):
        return
    cv = _widgets[canvas_id]._tk
    oc = _to_wx_color(outline) or wx.Colour(0, 0, 0)
    fc = _to_wx_color(fill)
    lw = int(getattr(cv, "_line_width", 2))

    def draw(dc, a=int(x1), b=int(y1), c=int(x2), d=int(y2), o=oc, f=fc, wpx=lw):
        dc.SetPen(wx.Pen(o, wpx))
        dc.SetBrush(wx.Brush(f) if f else wx.TRANSPARENT_BRUSH)
        dc.DrawEllipse(a, b, c - a, d - b)

    cv._cmds.append(draw)
    _safe(cv.Refresh)


def _CANVAS_TEXT(canvas_id, x, y, text, color="#d4d4d4"):
    if not _canvas_alive(canvas_id):
        return
    cv = _widgets[canvas_id]._tk
    c = _to_wx_color(color) or wx.Colour(0, 0, 0)

    def draw(dc, a=int(x), b=int(y), t=str(text), col=c):
        dc.SetTextForeground(col)
        dc.DrawText(t, a, b)

    cv._cmds.append(draw)
    _safe(cv.Refresh)


def _CANVAS_CLEAR(canvas_id):
    if not _canvas_alive(canvas_id):
        return
    cv = _widgets[canvas_id]._tk
    cv._cmds = []
    _safe(cv.Refresh)


# ==================== LAYOUT ENGINE (sizer-based) ====================
def _parse_padding(raw):
    if isinstance(raw, (list, tuple)):
        px = int(raw[0]) if len(raw) > 0 else 0
        py = int(raw[1]) if len(raw) > 1 else px
        return px, py
    try:
        v = int(raw) if raw else 0
    except (TypeError, ValueError):
        v = 0
    return v, v


def _child_flags(child, container_kind):
    """Compute (proportion, wx-flag, border) for a child in a BoxSizer."""
    props = child._props
    fill = str(props.get("FILL", "none")).lower()
    expand = bool(props.get("EXPAND"))
    weight = _safe_int(props.get("WEIGHT", 0), 0)
    # Containers and size-hungry widgets fill their parent sizer by default
    # (tkinter parity — see _FILL_BY_DEFAULT).  Only when the script did not
    # say anything about FILL / EXPAND / WEIGHT.  A row container (VBOX/HBOX)
    # inside a vertical stack keeps its natural height (width fill only), so
    # page content doesn't get stretched past the visible area; inside a
    # horizontal stack (columns) it shares the width like the data widgets do.
    if (child._kind in _FILL_BY_DEFAULT
            and "FILL" not in props and "EXPAND" not in props and weight == 0):
        vert = container_kind in ("VBOX", "FRAME", "GROUPBOX", "TAB", "SCROLLFRAME")
        if child._kind in ("VBOX", "HBOX") and vert:
            return 0, wx.EXPAND
        return 1, wx.EXPAND
    vert = container_kind in ("VBOX", "FRAME", "GROUPBOX", "TAB", "SCROLLFRAME")
    horiz = container_kind == "HBOX"
    flag = 0
    if fill == "both":
        flag |= wx.EXPAND
    elif fill == "x" and vert:
        flag |= wx.EXPAND
    elif fill == "y" and horiz:
        flag |= wx.EXPAND
    elif fill in ("x", "both") and horiz:
        flag |= wx.EXPAND
    elif fill in ("y", "both") and vert:
        flag |= wx.EXPAND
    if expand:
        flag |= wx.EXPAND
    proportion = weight if weight > 0 else (1 if expand else 0)
    # FILL along the sizer's main direction claims a share of the extra space:
    # "y"/"both" in a vertical stack, "x"/"both" in a horizontal one.
    fills_main = (fill in ("y", "both") and vert) or (fill in ("x", "both") and horiz)
    if fills_main and proportion == 0:
        proportion = 1
    if vert and child._kind in _SHORT_LEAF_KINDS:
        # Buttons and single-line edit controls expand horizontally but keep
        # their natural height inside a vertical stack.
        proportion = 0
    return proportion, flag


def _splitter_apply_split(container, children):
    """Split a declarative SPLITTER between its first two children.

    SPLIT chooses the arrangement ("horizontal" = side by side, "vertical" =
    stacked), SASH the initial sash position in pixels, GRAVITY how the sash
    moves when the window is resized (0.0 keeps the first pane fixed, 1.0 the
    second), MIN_PANE the smallest pane size.  Without GRAVITY the children's
    WEIGHT proportion decides it.
    """
    sp = container._tk
    if not _is_alive(sp) or not isinstance(sp, wx.SplitterWindow):
        return
    if len(children) < 2:
        return
    a, b = children[0], children[1]
    orient = str(container._props.get("SPLIT", "horizontal")).lower()
    try:
        if orient.startswith("v"):
            _safe(sp.SplitHorizontally, a._tk, b._tk, 0)
        else:
            _safe(sp.SplitVertically, a._tk, b._tk, 0)
    except (RuntimeError, Exception) as e:
        _log.warning("splitter split: %s", e)
        return
    minp = container._props.get("MIN_PANE")
    if minp is not None:
        _safe(sp.SetMinimumPaneSize, _scale(_safe_int(minp, 20)))
    grav = container._props.get("GRAVITY")
    if grav is None:
        wa = max(1, _safe_int(a._props.get("WEIGHT", 1), 1))
        wb = max(1, _safe_int(b._props.get("WEIGHT", 1), 1))
        grav = wa / float(wa + wb)
    try:
        _safe(sp.SetSashGravity, max(0.0, min(1.0, float(grav))))
    except (RuntimeError, Exception):
        pass
    sash = container._props.get("SASH")
    if sash is not None:
        _safe(sp.SetSashPosition, _scale(_safe_int(sash)))


def _add_child_box(sizer, child, container_kind, spacing):
    """Add a child window (already laid out if a container) to a BoxSizer."""
    proportion, flag = _child_flags(child, container_kind)
    border = _scale(_safe_int(spacing, 0) // 2)
    flag |= wx.ALL
    try:
        sizer.Add(child._tk, proportion, flag, max(border, 0))
    except (RuntimeError, Exception) as e:
        _log.warning("layout add: %s", e)


def _install_page_fill(scroll, tab=None):
    """Let fill-by-default children use the full page height when the content
    fits: ScrolledPanel caps the virtual size at the content's best size,
    which otherwise strands the rest of the page as empty space.  Bound after
    SetupScrolling so this handler runs last and takes the max."""
    def _fix_virtual(evt=None, sc=scroll):
        try:
            sizer = sc.GetSizer()
            best = sizer.GetMinSize() if sizer is not None else None
            cw, ch = sc.GetClientSize()
            w = max(best.width if best is not None else 0, cw)
            h = max(best.height if best is not None else 0, ch)
            cur = sc.GetVirtualSize()
            if (int(cur.width), int(cur.height)) != (w, h):
                sc.SetVirtualSize((w, h))
            if sizer is not None:
                # Layout the sizer over the chosen area explicitly: scrolled
                # windows do not reliably stretch proportion-1 children to the
                # client size on their own when the content min-size is smaller.
                sizer.SetDimension(0, 0, w, h)
        except (RuntimeError, Exception):
            pass
        if evt is not None:
            try:
                evt.Skip()
            except Exception:
                pass
    _safe(scroll.Bind, wx.EVT_SIZE, _fix_virtual)
    _safe(scroll.Bind, wx.EVT_CHILD_FOCUS, _fix_virtual)
    nb = tab._props.get("_NOTEBOOK") if tab is not None else None
    if nb is not None:
        def _page_changed(e, f=_fix_virtual):
            try:
                wx.CallAfter(f)
            except Exception:
                pass
            e.Skip()
        _safe(nb.Bind, wx.EVT_NOTEBOOK_PAGE_CHANGED, _page_changed)
    try:
        wx.CallAfter(_fix_virtual)
    except Exception:
        _fix_virtual()


def _build_container_sizer(container):
    """Recursively build the sizer for a container and set it on its window.

    Returns the sizer (or None for NOTEBOOK, whose pages manage themselves).
    """
    kind = container._kind
    children = container._props.get("CHILDREN", [])
    spacing = _safe_int(container._props.get("SPACING", 6), 6)

    # NOTEBOOK: pages are already added at creation; just lay out each tab.
    if kind == "NOTEBOOK":
        for tab in children:
            if tab._kind in _CONTAINER_KINDS:
                _build_container_sizer(tab)
        return None

    # TAB: children live on the page's inner ScrolledPanel (see _CREATE TAB),
    # so the content sizer goes on the scroll window (which scrolls when the
    # content is taller than the page) and the page panel holds it expanded.
    if kind == "TAB":
        scroll = container._props.get("_SCROLL")
        target = scroll if (scroll is not None and _is_alive(scroll)) else container._tk
        sizer = wx.BoxSizer(wx.VERTICAL)
        for child in children:
            if child._kind in _CONTAINER_KINDS:
                sub = _build_container_sizer(child)
                if sub is not None:
                    _safe(child._tk.SetSizer, sub)
            _add_child_box(sizer, child, kind, spacing)
        _safe(target.SetSizer, sizer)
        if scroll is not None and _is_alive(scroll):
            if _scrolledpanel is not None and isinstance(scroll, _scrolledpanel.ScrolledPanel):
                _safe(scroll.SetupScrolling)
            else:
                _safe(scroll.SetScrollRate, 5, 5)
            _safe(scroll.FitInside)
            _install_page_fill(scroll, container)
        page_sizer = wx.BoxSizer(wx.VERTICAL)
        _safe(container._tk.SetSizer, page_sizer)
        try:
            page_sizer.Add(target, 1, wx.EXPAND | wx.ALL, 0)
        except (RuntimeError, Exception) as e:
            _log.warning("TAB page add: %s", e)
        return None

    # SPLITTER: no box sizer — the two panes are managed by the splitter's
    # sash, which the user can drag to resize the panes at any time.
    if kind == "SPLITTER":
        for child in children:
            if child._kind in _CONTAINER_KINDS:
                sub = _build_container_sizer(child)
                if sub is not None:
                    _safe(child._tk.SetSizer, sub)
        _splitter_apply_split(container, children)
        return None

    # Build the appropriate sizer.
    if kind == "HBOX":
        sizer = wx.BoxSizer(wx.HORIZONTAL)
    elif kind == "FRAME" or kind == "GROUPBOX":
        box = container._props.get("_STATICBOX")
        if box is None or not _is_alive(box):
            box = wx.StaticBox(container._tk, label=str(container._props.get("TITLE", "")))
            container._props["_STATICBOX"] = box
        sizer = wx.StaticBoxSizer(box, wx.VERTICAL)
    elif kind == "GRID":
        sizer = wx.GridBagSizer(_scale(spacing), _scale(spacing))
        sizer.SetEmptyCellSize(wx.Size(0, 0))
    elif kind == "FORM":
        sizer = wx.GridBagSizer(_scale(spacing), _scale(spacing))
        sizer.SetEmptyCellSize(wx.Size(0, 0))
    elif kind == "SCROLLFRAME":
        sizer = wx.BoxSizer(wx.VERTICAL)
    else:  # VBOX / PANEL / SCROLLAREA / SPLITTER
        sizer = wx.BoxSizer(wx.VERTICAL)

    if kind == "GRID":
        _place_grid_children(sizer, children, spacing)
    elif kind == "FORM":
        _place_form_children(sizer, children, spacing)
    else:
        for child in children:
            if child._kind in _CONTAINER_KINDS:
                # NOTEBOOK returns None here but still builds each TAB's sizer.
                sub = _build_container_sizer(child)
                if sub is not None:
                    _safe(child._tk.SetSizer, sub)
            _add_child_box(sizer, child, kind, spacing)

    # Install the sizer on the container's window.
    win = container._tk
    if isinstance(win, wx.Window) and _is_alive(win):
        if kind == "SCROLLFRAME":
            try:
                win.SetSizer(sizer)
                if _scrolledpanel is not None and isinstance(win, _scrolledpanel.ScrolledPanel):
                    win.SetupScrolling(scroll_x=False, scroll_y=True, scrollToTop=True)
                    _install_page_fill(win)
                else:
                    win.FitInside()
                win.Layout()
            except RuntimeError:
                pass
        else:
            try:
                win.SetSizer(sizer)
                win.Layout()
            except RuntimeError:
                pass
    return sizer


def _place_grid_children(sizer, children, spacing):
    """Place children into a GridBagSizer using ROW/COL (1-based) or auto-flow."""
    last_row = last_col = 0
    border = _scale(_safe_int(spacing, 0) // 2)
    for child in children:
        has_row = "ROW" in child._props
        has_col = "COL" in child._props
        if has_row and has_col:
            row = _safe_int(child._props["ROW"]) - 1
            col = _safe_int(child._props["COL"]) - 1
        elif has_row:
            row = _safe_int(child._props["ROW"]) - 1
            col = last_col + 1
        elif has_col:
            row = last_row + 1
            col = _safe_int(child._props["COL"]) - 1
        else:
            row = last_row if last_col else 0
            col = last_col + 1 if (last_row or last_col) else 0
        last_row, last_col = row, col
        if child._kind in _CONTAINER_KINDS:
            sub = _build_container_sizer(child)
            if sub is not None:
                _safe(child._tk.SetSizer, sub)
        proportion, flag = _child_flags(child, "GRID")
        flag |= wx.ALL
        try:
            sizer.Add(child._tk, (row, col), (1, 1), flag, max(border, 0))
            w = _safe_int(child._props.get("WEIGHT", 0), 0)
            if w > 0:
                sizer.AddGrowableRow(row, w)
                sizer.AddGrowableCol(col, w)
        except (RuntimeError, Exception) as e:
            _log.warning("grid place: %s", e)


def _place_form_children(sizer, children, spacing):
    """Place label+field pairs (or full-row widgets) into a GridBagSizer."""
    border = _scale(_safe_int(spacing, 0) // 2)
    row = 0
    i = 0
    while i < len(children):
        child = children[i]
        if child._kind == "LABEL" and i + 1 < len(children):
            field = children[i + 1]
            if child._kind in _CONTAINER_KINDS:
                _build_container_sizer(child)
            if field._kind in _CONTAINER_KINDS:
                _build_container_sizer(field)
            try:
                sizer.Add(child._tk, (row, 0), (1, 1), wx.ALIGN_CENTER_VERTICAL | wx.ALL, max(border, 0))
                _, fflag = _child_flags(field, "FORM")
                fflag |= wx.ALL | wx.EXPAND
                sizer.Add(field._tk, (row, 1), (1, 1), fflag, max(border, 0))
            except (RuntimeError, Exception) as e:
                _log.warning("form place: %s", e)
            row += 1
            i += 2
        else:
            if child._kind in _CONTAINER_KINDS:
                _build_container_sizer(child)
            try:
                _, flag = _child_flags(child, "FORM")
                flag |= wx.ALL | wx.EXPAND
                sizer.Add(child._tk, (row, 0), (1, 2), flag, max(border, 0))
            except (RuntimeError, Exception) as e:
                _log.warning("form place: %s", e)
            row += 1
            i += 1
    try:
        sizer.AddGrowableCol(1, 1)
    except Exception:
        pass


# ==================== ON / EVENT BINDING ====================
def _bind_safe(widget, evt_type, cb, *extract):
    """Bind evt_type on widget; cb receives the extracted args; never raises."""
    if not (_is_alive(widget) and callable(cb)):
        return

    def handler(evt, _w=widget, _cb=cb, _ex=extract):
        if not _is_alive(_w):
            try:
                evt.Skip()
            except Exception:
                pass
            return
        args = []
        for fn in _ex:
            try:
                args.append(fn(evt))
            except Exception:
                args.append(None)
        _safe_callback(_cb, *args)
        try:
            evt.Skip()
        except Exception:
            pass

    _safe(widget.Bind, evt_type, handler)


def _ON(wid, event, callback):
    if _WEB is not None:
        return _WEB.on(wid, event, callback)
    """Bind an event handler to a widget (declarative ON <EVENT> DO)."""
    h = _widgets.get(wid) or _windows.get(wid)
    if h is None:
        _log.warning("_ON: unknown widget %s", wid)
        return
    w = h._tk
    kind = h._kind
    ev = str(event).upper()
    try:
        if ev == "CLICK":
            if kind == "BUTTON":
                _bind_safe(w, wx.EVT_BUTTON, callback)
            elif kind == "TOGGLEBUTTON":
                _bind_safe(w, wx.EVT_TOGGLEBUTTON, callback)
            elif kind == "TOOLBUTTON":
                mid = h._props.get("_TOOL_ID")

                def _tool_handler(evt, _cb=callback):
                    _safe_callback(_cb)
                _safe(w.Bind, wx.EVT_TOOL, _tool_handler, id=mid)
            elif kind == "CHECKBOX":
                _bind_safe(w, wx.EVT_CHECKBOX, callback)
            elif kind == "RADIO":
                _bind_safe(w, wx.EVT_RADIOBUTTON, callback)
            elif kind in ("LABEL", "IMAGE", "CANVAS", "TREEVIEW", "TABLE", "DATAGRID",
                          "PANEL", "ENTRY", "TEXTAREA"):
                _bind_safe(w, wx.EVT_LEFT_UP, callback)
            return
        if ev == "CHANGE":
            # NOTE: the preprocessor emits a no-arg SUB for CHANGE, so the
            # callback is always invoked with zero args (matching the
            # original gui.py).  Use the per-widget lifecycle helpers
            # (e.g. table_on_select) for callbacks that need row/col/etc.
            if kind in ("ENTRY", "TEXTAREA", "RICHTEXT", "COMBOBOX", "SEARCH"):
                _bind_safe(w, wx.EVT_TEXT, callback)
            elif kind == "CHECKBOX":
                _bind_safe(w, wx.EVT_CHECKBOX, callback)
            elif kind == "RADIO":
                _bind_safe(w, wx.EVT_RADIOBUTTON, callback)
            elif kind == "SPINBOX":
                _bind_safe(w, wx.EVT_SPINCTRL, callback)
            elif kind == "SLIDER":
                _bind_safe(w, wx.EVT_SLIDER, callback)
            elif kind == "EDITOR" and stc is not None:
                _bind_safe(w, stc.EVT_STC_MODIFIED, callback)
            elif kind == "DATAGRID":
                _bind_safe(w, _gridmod.EVT_GRID_CELL_CHANGED, callback)
            return
        if ev == "SUBMIT":
            if kind == "ENTRY":
                _bind_safe(w, wx.EVT_TEXT_ENTER, callback)
            elif kind in ("TEXTAREA", "RICHTEXT"):
                # Ctrl/Cmd+Return (or Shift+Return) submits a multi-line field.
                def handler(evt, _w=w, _cb=callback):
                    if _is_alive(_w) and evt.GetKeyCode() == wx.WXK_RETURN and \
                            (evt.ControlDown() or evt.ShiftDown()):
                        _safe_callback(_cb)
                    evt.Skip()
                _safe(w.Bind, wx.EVT_KEY_DOWN, handler)
            return
        if ev == "SELECT":
            # No-arg callback (matches original gui.py / preprocessor params_map).
            if kind == "LISTBOX":
                _bind_safe(w, wx.EVT_LISTBOX, callback)
            elif kind in ("COMBOBOX", "CHOICE"):
                _bind_safe(w, wx.EVT_COMBOBOX, callback)
            elif kind == "TABLE":
                _bind_safe(w, wx.EVT_LIST_ITEM_SELECTED, callback)
            elif kind == "TREEVIEW" or kind == "FILETREE":
                _bind_safe(w, wx.EVT_TREE_SEL_CHANGED, callback)
            elif kind == "DATAGRID":
                _bind_safe(w, _gridmod.EVT_GRID_SELECT_CELL, callback)
            elif kind == "NOTEBOOK":
                _bind_safe(w, wx.EVT_NOTEBOOK_PAGE_CHANGED, callback)
            elif kind == "DATEPICKER":
                _bind_safe(w, _adv.EVT_DATE_CHANGED, callback)
            elif kind == "TIMEPICKER":
                evt_time = getattr(_adv, "EVT_TIME_CHANGED", None)
                if evt_time is not None:
                    _bind_safe(w, evt_time, callback)
            elif kind == "CALENDAR":
                evt_cal = getattr(_adv, "EVT_CALENDAR_SEL_CHANGED", None)
                if evt_cal is not None:
                    _bind_safe(w, evt_cal, callback)
            elif kind == "TOGGLEBUTTON":
                _bind_safe(w, wx.EVT_TOGGLEBUTTON, callback)
            return
        if ev == "DOUBLE_CLICK":
            if kind == "LISTBOX":
                _bind_safe(w, wx.EVT_LISTBOX_DCLICK, callback)
            elif kind in ("LABEL", "CANVAS", "IMAGE", "TABLE", "TREEVIEW"):
                _bind_safe(w, wx.EVT_LEFT_DCLICK, callback)
            elif kind == "DATAGRID":
                _bind_safe(w, _gridmod.EVT_GRID_CELL_LEFT_DCLICK, callback)
            return
        if ev == "CLOSE" and kind in ("WINDOW", "DIALOG"):
            def handler(evt, _w=w, _cb=callback):
                allow = True
                if _is_alive(_w):
                    try:
                        result = _cb()
                        if result is False:
                            allow = False
                    except Exception:
                        _log.exception("close handler raised")
                if allow:
                    try:
                        if isinstance(_w, wx.Dialog):
                            _w.EndModal(wx.ID_CANCEL)
                        else:
                            _w.Destroy()
                            _note_destroy(_w)
                    except RuntimeError:
                        pass
                    evt.Skip()
                else:
                    evt.Veto()
            _safe(w.Bind, wx.EVT_CLOSE, handler)
            return
        if ev == "RESIZE" and kind in ("WINDOW", "DIALOG"):
            _bind_safe(w, wx.EVT_SIZE, callback,
                       lambda e: e.GetSize().width, lambda e: e.GetSize().height)
            return
        if ev == "KEYDOWN":
            _bind_safe(w, wx.EVT_KEY_DOWN, callback, lambda e: _key_name(e))
            return
        if ev == "KEYUP":
            _bind_safe(w, wx.EVT_KEY_UP, callback, lambda e: _key_name(e))
            return
        if ev == "CLICK_AT" and kind == "CANVAS":
            _bind_safe(w, wx.EVT_LEFT_UP, callback,
                       lambda e: e.GetPosition().x, lambda e: e.GetPosition().y)
            return
        if ev == "MOUSEMOVE" and kind == "CANVAS":
            _bind_safe(w, wx.EVT_MOTION, callback,
                       lambda e: e.GetPosition().x, lambda e: e.GetPosition().y)
            return
        if ev == "FOCUS":
            _bind_safe(w, wx.EVT_SET_FOCUS, callback)
            return
        if ev == "BLUR":
            _bind_safe(w, wx.EVT_KILL_FOCUS, callback)
            return
        if ev == "RIGHT_CLICK":
            if kind == "TABLE":
                _bind_safe(w, wx.EVT_LIST_ITEM_RIGHT_CLICK, callback,
                           lambda e: e.GetIndex())
            elif kind == "TREEVIEW":
                _bind_safe(w, wx.EVT_TREE_ITEM_RIGHT_CLICK, callback,
                           lambda e: _tree_key_of(w, e.GetItem()))
            else:
                _bind_safe(w, wx.EVT_RIGHT_UP, callback,
                           lambda e: e.GetPosition().x, lambda e: e.GetPosition().y)
            return
        if ev == "MOVE" and kind in ("WINDOW", "DIALOG"):
            _bind_safe(w, wx.EVT_MOVE, callback,
                       lambda e: e.GetPosition().x, lambda e: e.GetPosition().y)
            return
        if ev == "PAGE_CLOSE" and kind == "NOTEBOOK":
            tabs_on_page_close(h, callback)
            return
        if ev == "ACTIVATE" and kind in ("WINDOW", "DIALOG"):
            _bind_safe(w, wx.EVT_ACTIVATE, callback, lambda e: e.GetActive())
            return
        if ev == "DROP" and kind in ("WINDOW", "DIALOG"):
            try:
                target = _PyBASICFileDropTarget(h, callback)
                if target is not None:
                    w.DragAcceptFiles(True)
                    w.SetDropTarget(target)
            except Exception as e:
                _log.error("_ON %s.DROP: %s", wid, e)
            return
    except Exception as e:
        _log.error("_ON %s.%s: %s", wid, event, e)

# ==================== EDITOR / GRID INITIALISATION ====================
_EDITOR_STYLE_COUNT = 40  # generous; only the ones that exist get styled


def _editor_init(e):
    """Configure a fresh Scintilla editor: lexer, UTF-8, margins, theme."""
    if stc is None or not _is_alive(e):
        return
    try:
        e.SetLexer(stc.STC_LEX_PYTHON)
        e.SetCodePage(stc.STC_CP_UTF8)
        e.SetEOLMode(stc.STC_EOL_LF)
        e.SetWrapMode(stc.STC_WRAP_NONE)
        e.SetTabWidth(4)
        e.SetIndent(4)
        e.SetUseTabs(False)
        e.SetTabIndents(True)
        e.SetBackSpaceUnIndents(True)
        # line-number margin
        try:
            lw = e.TextWidth(stc.STC_STYLE_LINENUMBER, "99999") + _scale(6)
            e.SetMarginType(0, stc.STC_MARGIN_NUMBER)
            e.SetMarginWidth(0, lw)
        except Exception:
            pass
        e.SetMarginWidth(1, 0)
        e.SetMarginWidth(2, 0)
        e.StyleClearAll()
        _editor_apply_theme(e, "dark", "Consolas", 12)
        _rebuild_keywords(e)
    except Exception:
        _log.exception("editor init")


def _editor_theme_palette(theme):
    """Return a {role: "#rrggbb"} palette for the given theme name."""
    if theme == "light":
        return {"bg": "#ffffff", "fg": "#000000", "keyword": "#0000ff",
                "constant": "#a31515", "string": "#a31515", "comment": "#008000",
                "number": "#09885a", "operator": "#000000", "defname": "#267f99",
                "classname": "#267f99", "line_fg": "#000000", "line_bg": "#e5e5e5",
                "caret": "#000000", "sel_bg": "#c9c9c9", "sel_fg": "#000000",
                "margin_bg": "#e5e5e5", "caretline": "#fff3c2"}
    return {"bg": "#1e1e1e", "fg": "#d4d4d4", "keyword": "#569cd6",
            "constant": "#4ec9b0", "string": "#ce9178", "comment": "#6a9955",
            "number": "#b5cea8", "operator": "#d4d4d4", "defname": "#dcdcaa",
            "classname": "#4ec9b0", "line_fg": "#d4d4d4", "line_bg": "#1e1e1e",
            "caret": "#d4d4d4", "sel_bg": "#264f78", "sel_fg": "#ffffff",
            "margin_bg": "#1e1e1e", "caretline": "#3a3d41"}


def _editor_apply_theme(e, theme, face="Consolas", size=12):
    if stc is None or not _is_alive(e):
        return
    pal = _editor_theme_palette(theme)
    e._sc_palette = pal
    try:
        bg = _to_wx_color(pal["bg"]) or wx.Colour(255, 255, 255)
        fg = _to_wx_color(pal["fg"]) or wx.Colour(0, 0, 0)
        e.StyleSetBackground(stc.STC_STYLE_DEFAULT, bg)
        e.StyleSetForeground(stc.STC_STYLE_DEFAULT, fg)
        e.SetBackgroundColour(bg)
        e.SetForegroundColour(fg)
        font = wx.Font(_scale(size), wx.FONTFAMILY_MODERN, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL,
                       faceName=str(face) if face else wx.EmptyString)
        e.StyleSetFont(stc.STC_STYLE_DEFAULT, font)
        e.StyleClearAll()
        for role, st in (("keyword", stc.STC_P_WORD), ("constant", stc.STC_P_WORD2),
                         ("string", stc.STC_P_STRING), ("comment", stc.STC_P_COMMENTLINE),
                         ("number", stc.STC_P_NUMBER), ("defname", stc.STC_P_DEFNAME),
                         ("classname", stc.STC_P_CLASSNAME), ("operator", stc.STC_P_OPERATOR)):
            c = _to_wx_color(pal.get(role))
            if c:
                e.StyleSetForeground(st, c)
            e.StyleSetBackground(st, bg)
            e.StyleSetFont(st, font)
        caret = _to_wx_color(pal["caret"])
        if caret:
            e.SetCaretForeground(caret)
        sel_bg = _to_wx_color(pal["sel_bg"])
        if sel_bg:
            e.SetSelBackground(True, sel_bg)
        cl_bg = _to_wx_color(pal.get("caretline", ""))
        if cl_bg:
            e.SetCaretLineBackground(cl_bg)
        sel_fg = _to_wx_color(pal["sel_fg"])
        if sel_fg:
            e.SetSelForeground(True, sel_fg)
        e.SetMarginMask(0, 0)
        mbg = _to_wx_color(pal["margin_bg"])
        if mbg:
            e.StyleSetBackground(stc.STC_STYLE_LINENUMBER, mbg)
            e.SetMarginBackground(0, mbg)
        e.StyleSetForeground(stc.STC_STYLE_LINENUMBER, _to_wx_color(pal["line_fg"]) or fg)
        e.Colourise(0, -1)
    except Exception:
        _log.exception("editor theme")


def _grid_autosize(g, min_px=110):
    """Size each column to its content, never below a usable minimum."""
    if not _is_alive(g):
        return
    try:
        for c in range(g.GetNumberCols()):
            try:
                g.AutoSizeColumn(c, False)
            except Exception:
                pass
            if _safe_int(g.GetColSize(c), 0) < _scale(min_px):
                g.SetColSize(c, _scale(min_px))
    except Exception as e:
        _log.warning("grid autosize: %s", e)


def _grid_init(g):
    """Configure a fresh wx.grid.Grid with sane DPI-scaled defaults."""
    if not _is_alive(g):
        return
    try:
        g.CreateGrid(10, 5)
        g.SetColLabelSize(_scale(24))
        g.SetRowLabelSize(_scale(50))
        g.SetDefaultColSize(_scale(120), resizeExistingCols=True)
        g.SetDefaultRowSize(_scale(22), resizeExistingRows=True)
        g.SetGridLineColour(wx.Colour(200, 200, 200))
        g.SetCellHighlightColour(wx.Colour(100, 150, 255))
        g.SetDefaultCellFont(wx.Font(_scale(10), wx.FONTFAMILY_MODERN,
                                     wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL))
        g.EnableEditing(True)
        g.EnableGridLines(True)
        g.AutoSizeColumns()
        g._pylua_formulas = {}
        g._pylua_auto_recalc = True
    except Exception:
        _log.exception("grid init")


# ==================== SHOW / RUN / CLOSE ====================
def _SHOW(wid):
    if _WEB is not None:
        return _WEB.show(wid)
    """Finalise layout and show a top-level window."""
    if hasattr(wid, "_tk"):
        # A live handle was passed: use it directly instead of round-tripping
        # through the id registry (which a stale/cleared state would break).
        win = wid
        try:
            _windows.setdefault(win._id, win)
        except Exception:
            pass
    else:
        wid = _resolve_id(wid)
        win = _windows.get(wid)
    if win is None:
        _log.warning("_SHOW: unknown window %s (have: %s)",
                     wid, ", ".join(map(str, _windows)) or "<none>")
        return
    frame = win._tk
    if not _is_alive(frame):
        return

    # Ensure a content panel exists.
    panel = win._props.get("_CONTENT_PANEL")
    if panel is None or not _is_alive(panel):
        panel = wx.Panel(frame)
        win._props["_CONTENT_PANEL"] = panel

    children = win._props.get("CHILDREN", [])
    if children:
        # Pick the first layout-container child as the layout root; skip window
        # chrome (MENUBAR / STATUS_BAR / MENU / TOOLBAR) which attaches to the
        # frame directly and is not part of the sizer tree.
        root = None
        for c in children:
            if c._kind in _CONTAINER_KINDS:
                root = c
                break
        if root is None:
            root = children[0]
        # Build (and install) the root container's own sizer on its panel.  The
        # root's children are parented to root._tk, so its sizer must live on
        # root._tk — NOT on the content panel (that would trigger wx's
        # cross-parent sizer assertion).
        if root._kind in _CONTAINER_KINDS:
            _build_container_sizer(root)
        # The content panel's sizer holds the root *window* (with the padding
        # as a border).  This is the standard nested-sizer indirection.
        raw_pad = root._props.get("PADDING", 0)
        px, py = _parse_padding(raw_pad)
        border = _scale(max(px, py)) if (px or py) else 0
        outer = wx.BoxSizer(wx.VERTICAL)
        flag = wx.EXPAND | (wx.ALL if border else 0)
        try:
            outer.Add(root._tk, 1, flag, max(border, 0))
        except (RuntimeError, Exception) as e:
            _log.warning("_SHOW root add: %s", e)
        _safe(panel.SetSizer, outer)
        _safe(panel.Layout)

    # Apply stored geometry.
    w = win._props.get("WIDTH")
    h = win._props.get("HEIGHT")
    try:
        if w is not None and h is not None:
            frame.SetSize(wx.Size(_scale(_safe_int(w)), _scale(_safe_int(h))))
        elif w is not None:
            frame.SetSize(wx.Size(_scale(_safe_int(w)), frame.GetSize().height))
        elif h is not None:
            frame.SetSize(wx.Size(frame.GetSize().width, _scale(_safe_int(h))))
        if win._props.get("RESIZABLE") is False:
            try:
                frame.SetSizeHintsSz(frame.GetSize(), frame.GetSize())
            except Exception:
                pass
        frame.Layout()
        if panel is not None:
            panel.Layout()
    except Exception as e:
        _log.warning("_SHOW geometry: %s", e)

    if win._props.get("AUTOFIT"):
        _window_autofit(frame, panel)
    if win._props.get("CENTER"):
        try:
            if isinstance(frame, wx.Dialog):
                _safe(frame.CenterOnParent)
            else:
                _safe(frame.CenterOnScreen)
        except Exception:
            pass

    # Show (modal dialogs block here, matching the wx modal contract).
    try:
        if isinstance(frame, wx.Dialog) and win._props.get("MODAL"):
            frame.ShowModal()
        else:
            frame.Show()
            frame.Raise()
        _note_first_shown(frame)
    except RuntimeError:
        pass


def _note_first_shown(frame):
    global _FIRST_SHOWN_WINDOW
    if _FIRST_SHOWN_WINDOW is None and isinstance(frame, wx.Frame) \
            and not isinstance(frame, wx.Dialog):
        _FIRST_SHOWN_WINDOW = frame


def _maybe_exit_loop(closed_frame=None):
    """Exit the innermost RUN loop when its windows are all gone.

    wx only terminates MainLoop via ExitOnFrameDelete when the last/top
    top-level window is deleted — a secondary (e.g. hidden) window keeps the
    interpreter alive after the main window closes.  This makes the shutdown
    deterministic: exit when the program's primary window is closed, or when
    no top-level frame owned by the innermost loop remains.
    """
    if not _EVLOOP_LOOPS:
        return
    app = _wx_app or wx.GetApp()
    if app is None:
        return
    exit_now = False
    try:
        if closed_frame is not None and len(_EVLOOP_LOOPS) == 1 \
                and _FIRST_SHOWN_WINDOW is closed_frame:
            exit_now = True
        else:
            nested = len(_EVLOOP_LOOPS) > 1
            before = _EVLOOP_LOOPS[-1].get("windows_before") or set()
            owned_alive = 0
            for wid, h in list(_windows.items()):
                if nested and wid in before:
                    continue
                tk = getattr(h, "_tk", None)
                if tk is None or not isinstance(tk, wx.Frame) \
                        or isinstance(tk, wx.Dialog):
                    continue
                if _is_alive(tk) and tk not in _DESTROY_PENDING:
                    owned_alive += 1
            exit_now = owned_alive == 0
    except Exception:
        return
    if exit_now:
        try:
            app.ExitMainLoop()
        except RuntimeError:
            pass


def _window_default_close(evt):
    try:
        w = evt.GetEventObject()
        _DESTROY_PENDING.add(w)
        _maybe_exit_loop(w)
    except Exception:
        pass
    evt.Skip()


def _note_destroy(w):
    try:
        _DESTROY_PENDING.add(w)
    except Exception:
        pass
    _maybe_exit_loop(w)


def _RUN():
    if _WEB is not None:
        return _WEB.run()
    """Enter the wx main loop.

    Nestable: a nested loop (a program run from inside another program's
    event handler) records which windows existed when it started and
    destroys the ones created during it when it ends, so it never tears
    down the outer program's windows.
    """
    app = _ensure_app()
    app.SetExitOnFrameDelete(True)
    loop = {"windows_before": set(_windows.keys())}
    _EVLOOP_LOOPS.append(loop)
    try:
        app.MainLoop()
    except KeyboardInterrupt:
        pass
    finally:
        if _EVLOOP_LOOPS:
            _EVLOOP_LOOPS.pop()
        if _EVLOOP_LOOPS:
            # Nested loop: every window created after the parent loop began
            # belongs to the nested program — tear those down, keep the
            # parent's windows.
            parent_snapshot = _EVLOOP_LOOPS[-1]["windows_before"]
            for wid in [w for w in _windows if w not in parent_snapshot]:
                _CLOSE(wid)
                _windows.pop(wid, None)


class _PyBASICFileDropTarget:
    """wx.FileDropTarget that records dropped files on the widget handle
    and fires the ON DROP callback."""

    def __new__(cls, handle, callback):
        try:
            base = wx.FileDropTarget
        except Exception:
            return None
        if not isinstance(base, type):
            return None

        class _Target(base):
            def __init__(self, h, cb):
                super().__init__()
                self._handle = h
                self._cb = cb

            def OnDropFiles(self, x, y, filenames):
                try:
                    self._handle._props["_DROPPED_FILES"] = list(filenames)
                except Exception:
                    pass
                _safe_callback(self._cb)
                return True

        return _Target(handle, callback)


def _CLOSE(wid):
    if _WEB is not None:
        return _WEB.close(wid)
    """Close (and destroy) a top-level window or widget."""
    wid = _resolve_id(wid)
    win = _windows.get(wid)
    if win is not None:
        try:
            if isinstance(win._tk, wx.Dialog):
                _safe(win._tk.EndModal, wx.ID_CANCEL)
            _safe(win._tk.Close)
            _safe(win._tk.Destroy)
            _note_destroy(win._tk)
        except Exception:
            pass
        return
    h = _widgets.get(wid)
    if h is not None:
        _destroy(h._tk)


def _AWAIT():
    """Process pending events once (non-blocking)."""
    gui_yield()


def _FOCUS(wid):
    if _WEB is not None:
        return _WEB.focus(wid)
    wid = _resolve_id(wid)
    h = _widgets.get(wid) or _windows.get(wid)
    if h is not None and _is_alive(h._tk):
        try:
            h._tk.SetFocus()
        except RuntimeError:
            pass


# ==================== DIALOGS / MESSAGE BOXES ====================
def COLOR_DIALOG(title="Choose a colour", default="#ffffff"):
    """Open a colour picker; returns '#rrggbb' or NULL on cancel."""
    if _WEB is not None:
        return _WEB.dlg_color(title, default)
    parent = _safe_parent()
    col = _to_wx_color(default) or wx.Colour(255, 255, 255)
    try:
        data = wx.ColourData()
        _safe(data.SetColour, col)
        dlg = wx.ColourDialog(parent, data)
        _safe(dlg.SetTitle, str(title))
        if _safe(dlg.ShowModal) == wx.ID_OK:
            c = dlg.GetColourData().GetColour()
            return "#{:02x}{:02x}{:02x}".format(c.Red(), c.Green(), c.Blue())
    except Exception as e:
        _log.warning("color_dialog: %s", e)
    return None


def DROPPED_FILES(wid):
    """Files dropped on a window since its last ON DROP firing."""
    h = _widgets.get(wid) or _windows.get(wid)
    if h is None:
        return []
    return h._props.get("_DROPPED_FILES", [])


def MARKDOWN_HTML(text):
    """Convert a Markdown subset (headings, bold/italic, code, links,
    lists, fenced code) to HTML — for the WEBVIEW widget."""
    import re as _re

    def inline(s):
        s = _re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)
        s = _re.sub(r"(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)", r"<i>\1</i>", s)
        s = _re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
        s = _re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r'<a href="\2">\1</a>', s)
        return s

    out = []
    in_list = False
    in_code = False
    for line in str(text).replace("\r\n", "\n").split("\n"):
        if line.strip().startswith("```"):
            if in_code:
                out.append("</pre>")
                in_code = False
            else:
                out.append("<pre>")
                in_code = True
            continue
        if in_code:
            out.append(line)
            continue
        m = _re.match(r"^(#{1,6})\s+(.*)$", line)
        if m:
            level = len(m.group(1))
            out.append(f"<h{level}>{inline(m.group(2))}</h{level}>")
            continue
        m = _re.match(r"^\s*[-*]\s+(.*)$", line)
        if m:
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{inline(m.group(1))}</li>")
            continue
        if in_list:
            out.append("</ul>")
            in_list = False
        if not line.strip():
            continue
        out.append(f"<p>{inline(line.strip())}</p>")
    if in_list:
        out.append("</ul>")
    if in_code:
        out.append("</pre>")
    return "\n".join(out)


def _msgbox(text, title, style):
    # wx.MessageBox runs a GTK-native modal loop in which wx timers never
    # fire, so it cannot be auto-dismissed by headless harnesses.  Under the
    # PYLUA_HEADLESS opt-out return a deterministic "yes" instead of showing.
    if os.environ.get("PYLUA_HEADLESS"):
        return wx.YES
    parent = _safe_parent()
    try:
        return wx.MessageBox(str(text), str(title), style, parent)
    except RuntimeError:
        return wx.MessageBox(str(text), str(title), style)


def _MSG(text, title=""):
    if _WEB is not None:
        return _WEB.dlg_msg(text, title)
    _msgbox(text, title or "Message", wx.OK | wx.ICON_INFORMATION)
    return None


def _ASK(text, title=""):
    if _WEB is not None:
        return _WEB.dlg_confirm(text, title, ["ok", "cancel"]) == "ok"
    try:
        return _msgbox(text, title or "Question", wx.YES_NO | wx.ICON_QUESTION) == wx.YES
    except Exception:
        return False


def _ERROR(text, title=""):
    if _WEB is not None:
        return _WEB.dlg_msg(text, title, error=True)
    _msgbox(text, title or "Error", wx.OK | wx.ICON_ERROR)
    return None


def _INPUT(text, title="", default=""):
    if _WEB is not None:
        return _WEB.dlg_prompt(text, title, default) or ""
    parent = _safe_parent()
    try:
        dlg = wx.TextEntryDialog(parent, str(text), str(title) or "Input",
                                 str(default))
    except RuntimeError:
        dlg = wx.TextEntryDialog(None, str(text), str(title) or "Input", str(default))
    result = dlg.GetValue() if dlg.ShowModal() == wx.ID_OK else ""
    dlg.Destroy()
    return result


# Extended dialog helpers (from the pylua library) — exposed at module level.
def message(title="Message", text=""):
    _msgbox(text, title, wx.OK | wx.ICON_INFORMATION)


def info(title="Information", text=""):
    _msgbox(text, title, wx.OK | wx.ICON_INFORMATION)


def warning(title="Warning", text=""):
    _msgbox(text, title, wx.OK | wx.ICON_WARNING)


def error(title="Error", text=""):
    _msgbox(text, title, wx.OK | wx.ICON_ERROR)


def confirm(title="Confirm", text=""):
    return _msgbox(str(text), str(title), wx.YES_NO | wx.ICON_QUESTION) == wx.YES


def ask_yesno(title="Question", text=""):
    if _WEB is not None:
        return _WEB.dlg_confirm(text, title, ["yes", "no", "cancel"])
    result = _msgbox(str(text), str(title), wx.YES_NO | wx.CANCEL | wx.ICON_QUESTION)
    if result == wx.YES:
        return "yes"
    if result == wx.NO:
        return "no"
    return "cancel"


def ask_input(title="Input", text=""):
    return _INPUT(text, title, "")


def ask_multiline(title="Multiline", text="", default=""):
    if _WEB is not None:
        return _WEB.dlg_prompt(text, title, default, multiline=True)
    parent = _safe_parent()
    try:
        dlg = wx.TextEntryDialog(parent, str(text), str(title) or "Multiline", str(default),
                                 style=wx.TE_MULTILINE | wx.OK | wx.CANCEL)
        val = dlg.GetValue() if dlg.ShowModal() == wx.ID_OK else ""
    except RuntimeError:
        return ""
    dlg.Destroy()
    return val


def ask_password(title="Password", text=""):
    if _WEB is not None:
        return _WEB.dlg_prompt(text, title, "", password=True) or ""
    parent = _safe_parent()
    try:
        dlg = wx.PasswordEntryDialog(parent, str(text), str(title) or "Password")
        val = dlg.GetValue() if dlg.ShowModal() == wx.ID_OK else ""
    except Exception:
        return ask_input(title, text)
    dlg.Destroy()
    return val


def ask_choice(title="Choose", text="", choices=None):
    if _WEB is not None:
        return _WEB.dlg_choice(text, title, choices)
    choices = list(choices or [])
    # Headless opt-out (see ask_color for the rationale): first choice.
    if os.environ.get("PYLUA_HEADLESS"):
        return choices[0] if choices else ""
    parent = _safe_parent()
    try:
        dlg = wx.SingleChoiceDialog(parent, str(text), str(title) or "Choose", choices)
        val = dlg.GetStringSelection() if dlg.ShowModal() == wx.ID_OK else ""
    except RuntimeError:
        return ""
    dlg.Destroy()
    return val


def ask_number(title="Number", text="", default=0, min_val=None, max_val=None):
    if _WEB is not None:
        return _WEB.dlg_number(text, title, default, min_val, max_val)
    raw = ask_input(title, f"{text} [{default}]")
    if raw is None or raw == "":
        return default
    try:
        n = int(raw)
    except ValueError:
        try:
            n = float(raw)
        except ValueError:
            return default
    if min_val is not None and n < min_val:
        return min_val
    if max_val is not None and n > max_val:
        return max_val
    return n


def ask_color(title="Choose Colour", default="#ffffff"):
    # Native GTK colour dialog runs a modal loop wx timers cannot reach —
    # the PYLUA_HEADLESS opt-out returns the default without showing it.
    if os.environ.get("PYLUA_HEADLESS"):
        return str(default)
    parent = _safe_parent()
    data = wx.ColourData()
    c = _to_wx_color(default)
    if c:
        data.SetColour(c)
    try:
        dlg = wx.ColourDialog(parent, data)
    except RuntimeError:
        dlg = wx.ColourDialog(None, data)
    if dlg.ShowModal() == wx.ID_OK:
        col = dlg.GetColourData().GetColour()
        dlg.Destroy()
        if col and col.IsOk():
            return "#%02x%02x%02x" % (col.Red(), col.Green(), col.Blue())
    dlg.Destroy()
    return ""


def _wx_datetime(y, mo, d, h=0, mi=0, s=0):
    """Build a wx.DateTime from components (month is 1-based here)."""
    try:
        dt = wx.DateTime()
        dt.Set(_safe_int(d), _safe_int(mo) - 1, _safe_int(y),
               _safe_int(h), _safe_int(mi), _safe_int(s))
        return dt
    except Exception:
        return None


def timepicker_value(w):
    """TIMEPICKER value as 'HH:MM' (or the raw string on the fallback entry)."""
    gt = _safe(w.GetTime)
    if isinstance(gt, (tuple, list)) and len(gt) >= 2:
        return "%02d:%02d" % (_safe_int(gt[0]), _safe_int(gt[1]))
    v = _safe(w.GetValue)
    if v is None:
        return ""
    if hasattr(v, "Format"):
        return _safe(v.Format, "%H:%M") or ""
    return str(v)


def _set_time_value(w, value):
    m = re.match(r"^\s*(\d{1,2}):(\d{1,2})(?::(\d{1,2}))?", str(value))
    if not m:
        return
    h, mi, s = _safe_int(m.group(1)), _safe_int(m.group(2)), _safe_int(m.group(3) or 0)
    st = getattr(w, "SetTime", None)
    if st is not None:
        _safe(st, h, mi, s)
        return
    dt = _wx_datetime(1900, 1, 1, h, mi, s)
    if dt is not None:
        _safe(w.SetValue, dt)


def calendar_value(w):
    """CALENDAR value as 'YYYY-MM-DD'."""
    v = _safe(w.GetDate)
    if v is None:
        v = _safe(w.GetValue)
    if v is None:
        return ""
    if hasattr(v, "Format"):
        return _safe(v.Format, "%Y-%m-%d") or ""
    return str(v)


def _set_calendar_date(w, value):
    m = re.match(r"^\s*(\d{4})-(\d{1,2})-(\d{1,2})", str(value))
    if not m:
        return
    dt = _wx_datetime(_safe_int(m.group(1)), _safe_int(m.group(2)), _safe_int(m.group(3)))
    if dt is not None:
        _safe(w.SetDate, dt)


def font_dialog(title="Font", default=None):
    if _WEB is not None:
        return _WEB.dlg_font(title, default)
    """Common font chooser.  Returns a dict on OK, None on cancel.

    ``default`` may be a 'Name,size' string used as the initial font.
    """
    if os.environ.get("PYLUA_HEADLESS"):
        return {"name": "Consolas", "size": 12, "bold": False,
                "italic": False, "underline": False}
    parent = _safe_parent()
    data = wx.FontData()
    if default is not None:
        try:
            name, _, size = str(default).partition(",")
            pts = _safe_int(size, 12) or 12
            data.SetInitialFont(wx.Font(pts, wx.FONTFAMILY_DEFAULT,
                                        wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL,
                                        False, name))
        except Exception:
            pass
    try:
        dlg = wx.FontDialog(parent, data)
    except RuntimeError:
        dlg = wx.FontDialog(None, data)
    try:
        if dlg.ShowModal() == wx.ID_OK:
            f = dlg.GetFontData().GetChosenFont()
            return {"name": f.GetFaceName(), "size": f.GetPointSize(),
                    "bold": f.GetWeight() == wx.FONTWEIGHT_BOLD,
                    "italic": f.GetStyle() == wx.FONTSTYLE_ITALIC,
                    "underline": f.GetUnderlined()}
    except RuntimeError:
        return None
    finally:
        try:
            dlg.Destroy()
        except RuntimeError:
            pass
    return None


def ask_date(title="Date"):
    if _WEB is not None:
        return _WEB.dlg_date(title) or ""
    # Headless opt-out (see ask_color for the rationale): deterministic empty date.
    if os.environ.get("PYLUA_HEADLESS"):
        return ""
    parent = _safe_parent()
    try:
        dlg = wx.Dialog(parent, title=str(title) or "Date")
        picker = _adv.DatePickerCtrl(dlg)
        ok = wx.Button(dlg, wx.ID_OK, "OK")
        s = wx.BoxSizer(wx.VERTICAL)
        s.Add(picker, 0, wx.EXPAND | wx.ALL, _scale(8))
        s.Add(ok, 0, wx.ALIGN_RIGHT | wx.ALL, _scale(8))
        dlg.SetSizerAndFit(s)
        if dlg.ShowModal() == wx.ID_OK:
            d = picker.GetValue()
            dlg.Destroy()
            return "%04d-%02d-%02d" % (d.Year, d.Month + 1, d.Day)
        dlg.Destroy()
    except Exception:
        pass
    return ""


def ask_font(title="Font"):
    # Native GTK font dialog — see ask_color() for the headless opt-out.
    if os.environ.get("PYLUA_HEADLESS"):
        return wx.Font(_scale(12), wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL,
                       wx.FONTWEIGHT_NORMAL)
    parent = _safe_parent()
    data = wx.FontData()
    try:
        dlg = wx.FontDialog(parent, data)
    except RuntimeError:
        dlg = wx.FontDialog(None, data)
    if dlg.ShowModal() == wx.ID_OK:
        f = dlg.GetFontData().GetChosenFont()
        dlg.Destroy()
        return f
    dlg.Destroy()
    return None


def openfile(title="Open", filter_str="All files|*.*"):
    if _WEB is not None:
        return _WEB.dlg_file("open", title) or ""
    # GTK native chooser aborts without dbus (headless CI); the PYLUA_HEADLESS
    # opt-out returns the empty default instead of opening the dialog.
    if os.environ.get("PYLUA_HEADLESS"):
        return ""
    parent = _safe_parent()
    try:
        dlg = wx.FileDialog(parent, str(title), wildcard=str(filter_str), style=wx.FD_OPEN)
        path = dlg.GetPath() if dlg.ShowModal() == wx.ID_OK else ""
    except RuntimeError:
        return ""
    dlg.Destroy()
    return path


def savefile(title="Save", filter_str="All files|*.*"):
    if _WEB is not None:
        return _WEB.dlg_file("save", title) or ""
    if os.environ.get("PYLUA_HEADLESS"):
        return ""
    parent = _safe_parent()
    try:
        dlg = wx.FileDialog(parent, str(title), wildcard=str(filter_str), style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT)
        path = dlg.GetPath() if dlg.ShowModal() == wx.ID_OK else ""
    except RuntimeError:
        return ""
    dlg.Destroy()
    return path


def folder(title="Folder", path=""):
    if _WEB is not None:
        return _WEB.dlg_file("dir", title, path) or ""
    if os.environ.get("PYLUA_HEADLESS"):
        return ""
    parent = _safe_parent()
    try:
        if path:
            dlg = wx.DirDialog(parent, str(title), defaultPath=str(path))
        else:
            dlg = wx.DirDialog(parent, str(title))
        path = dlg.GetPath() if dlg.ShowModal() == wx.ID_OK else ""
    except RuntimeError:
        return ""
    dlg.Destroy()
    return path

# ==================== GENERIC WIDGET LIFECYCLE HELPERS ====================
def _wxof(h):
    """Accept either a _WidgetHandle/_WindowHandle or a raw wx object."""
    return h._tk if hasattr(h, "_tk") else h


def widget_show(h):
    _show(_wxof(h))


def widget_hide(h):
    _hide(_wxof(h))


def widget_enable(h, flag=True):
    _enable(_wxof(h), flag)


def widget_disable(h):
    _disable(_wxof(h))


def widget_destroy(h):
    _destroy(_wxof(h))


def widget_focus(h):
    w = _wxof(h)
    if _is_alive(w):
        _safe(w.SetFocus)


def widget_refresh(h):
    w = _wxof(h)
    if _is_alive(w):
        _safe(w.Refresh)
        _safe(w.Update)


def widget_freeze(h):
    w = _wxof(h)
    if _is_alive(w):
        _safe(w.Freeze)


def widget_thaw(h):
    w = _wxof(h)
    if _is_alive(w):
        _safe(w.Thaw)


def widget_is_visible(h):
    return _is_visible(_wxof(h))


def widget_is_enabled(h):
    return _is_enabled(_wxof(h))


def widget_position(h, x=None, y=None):
    w = _wxof(h)
    if not _is_alive(w):
        return None
    if x is None:
        pos = _safe(w.GetPosition)
        return (pos.x, pos.y) if pos else None
    _set_position(w, x, y if y is not None else x)


def widget_size(h, width=None, height=None):
    w = _wxof(h)
    if not _is_alive(w):
        return None
    if width is None:
        sz = _safe(w.GetSize)
        return (sz.width, sz.height) if sz else None
    _set_size(w, width, height if height is not None else width)


def widget_bgcolor(h, color):
    _set_bg(_wxof(h), color)


def widget_fgcolor(h, color):
    _set_fg(_wxof(h), color)


def widget_font(h, name, size):
    _set_font(_wxof(h), name, size)


def widget_tooltip(h, text):
    _set_tooltip(_wxof(h), text)


def widget_center_on_parent(h):
    w = _wxof(h)
    if isinstance(w, wx.TopLevelWindow) and _is_alive(w):
        _safe(w.CenterOnParent)


def drop_target():
    """A concrete, standalone wx.FileDropTarget.

    wx.FileDropTarget itself is abstract (C++ pure virtual) and cannot be
    instantiated directly; use this when wiring a target with
    widget_set_drop_target. The dropped paths land in the target's FILES
    attribute.
    """
    try:
        base = wx.FileDropTarget
    except Exception:
        return None
    if not isinstance(base, type):
        return None

    class _StandaloneTarget(base):
        def __init__(self):
            super().__init__()
            self.FILES = []

        def OnDropFiles(self, x, y, filenames):
            self.FILES = list(filenames)
            return True

    try:
        return _StandaloneTarget()
    except (RuntimeError, Exception) as e:
        _log.warning("drop_target: %s", e)
        return None


def widget_set_drop_target(h, target):
    w = _wxof(h)
    if _is_alive(w) and hasattr(w, "SetDropTarget"):
        _safe(w.SetDropTarget, target)
        return True
    return False


def widget_get_drop_target(h):
    w = _wxof(h)
    if _is_alive(w) and hasattr(w, "GetDropTarget"):
        return _safe(w.GetDropTarget)
    return None


def widget_reparent(h, new_parent):
    w = _wxof(h)
    p = _wxof(new_parent)
    if _is_alive(w) and isinstance(p, wx.Window):
        _safe(w.Reparent, p)


def widget_count(kind=None):
    return _registry.count(kind)


def widget_kinds():
    return _registry.kinds()


def destroy_all_children(h):
    parent = _wxof(h)
    if not (isinstance(parent, wx.Window) and _is_alive(parent)):
        return
    try:
        for child in list(parent.GetChildren()):
            if _is_alive(child):
                _safe(child.Destroy)
        _safe(parent.Layout)
    except RuntimeError:
        pass


def walk_widgets(h):
    root = _wxof(h)
    if not (isinstance(root, wx.Window) and _is_alive(root)):
        return
    stack = list(_safe(root.GetChildren) or [])
    while stack:
        w = stack.pop()
        if w is None:
            continue
        yield w
        try:
            stack.extend(w.GetChildren())
        except RuntimeError:
            pass


def find_widgets(h, kind):
    kw = str(kind).lower()
    return [w for w in walk_widgets(h) if w.__class__.__name__.lower() == kw]


def gui_snapshot():
    return {"widgets_by_kind": {k: _registry.count(k) for k in _registry.kinds()},
            "dpi_scale": _get_dpi_scale()}


def theme_apply_dark(h=None, bg="#1e1e1e", fg="#d4d4d4"):
    root = _wxof(h) if h is not None else _safe_parent()

    def apply(w):
        if not (_is_alive(w) and isinstance(w, wx.Window)):
            return
        _set_bg(w, bg)
        _set_fg(w, fg)
        try:
            for child in w.GetChildren():
                apply(child)
        except (RuntimeError, AttributeError):
            pass

    if root is not None:
        apply(root)


def theme_apply_light(h=None, bg="#ffffff", fg="#000000"):
    root = _wxof(h) if h is not None else _safe_parent()

    def apply(w):
        if not (_is_alive(w) and isinstance(w, wx.Window)):
            return
        _set_bg(w, bg)
        _set_fg(w, fg)
        try:
            for child in w.GetChildren():
                apply(child)
        except (RuntimeError, AttributeError):
            pass

    if root is not None:
        apply(root)


def reset_module_state():
    """Clear all module-level GUI state (called between script runs)."""
    global _main_window, _radio_groups, _radio_group_parents, _LAYOUT_TOP_SIZERS
    global _FIRST_SHOWN_WINDOW
    _main_window = None
    _FIRST_SHOWN_WINDOW = None
    _DESTROY_PENDING.clear()
    _radio_groups.clear()
    _radio_group_parents.clear()
    _LAYOUT_TOP_SIZERS.clear()
    _registry.clear()


# ==================== LABEL ====================
def label(parent, text):
    w = wx.StaticText(_wxof(parent), label=str(text))
    _registry.register("label", w)
    return w


def label_text(h, text):
    w = _wxof(h)
    if _is_alive(w):
        _safe(w.SetLabel, str(text))


def label_font(h, name, size):
    _set_font(_wxof(h), name, size)


def label_bold(h, flag=True):
    w = _wxof(h)
    if _is_alive(w):
        try:
            f = w.GetFont()
            f.SetWeight(wx.FONTWEIGHT_BOLD if flag else wx.FONTWEIGHT_NORMAL)
            w.SetFont(f)
        except RuntimeError:
            pass


def label_italic(h, flag=True):
    w = _wxof(h)
    if _is_alive(w):
        try:
            f = w.GetFont()
            f.SetStyle(wx.FONTSTYLE_ITALIC if flag else wx.FONTSTYLE_NORMAL)
            w.SetFont(f)
        except RuntimeError:
            pass


def label_on_click(h, cb):
    _bind_safe(_wxof(h), wx.EVT_LEFT_UP, cb)


def label_on_double_click(h, cb):
    _bind_safe(_wxof(h), wx.EVT_LEFT_DCLICK, cb)


def label_on_focus(h, cb):
    _bind_safe(_wxof(h), wx.EVT_SET_FOCUS, cb)


# ==================== BUTTON ====================
def button(parent, text, callback=None):
    w = wx.Button(_wxof(parent), label=str(text))
    _registry.register("button", w)
    if callback:
        button_on_click(w, callback)
    return w


def button_text(h, text):
    w = _wxof(h)
    if _is_alive(w):
        _safe(w.SetLabel, str(text))


def button_on_click(h, cb):
    _bind_safe(_wxof(h), wx.EVT_BUTTON, cb)


# ==================== ENTRY / TEXTAREA / SEARCH ====================
def entry(parent, default_val=""):
    w = wx.TextCtrl(_wxof(parent), value=str(default_val), style=wx.TE_PROCESS_ENTER)
    _registry.register("entry", w)
    return w


def entry_get(h):
    return _safe(_wxof(h).GetValue) or ""


def entry_set(h, val):
    w = _wxof(h)
    if _is_alive(w):
        _safe(w.ChangeValue, str(val))


def entry_append(h, val):
    w = _wxof(h)
    if _is_alive(w):
        _safe(w.AppendText, str(val))


def entry_clear(h):
    w = _wxof(h)
    if _is_alive(w):
        _safe(w.ChangeValue, "")


def entry_on_change(h, cb):
    _bind_safe(_wxof(h), wx.EVT_TEXT, cb)


def entry_on_enter(h, cb):
    _bind_safe(_wxof(h), wx.EVT_TEXT_ENTER, cb)


def entry_font(h, name, size):
    _set_font(_wxof(h), name, size)


def textarea(parent, default_val=""):
    w = wx.TextCtrl(_wxof(parent), value=str(default_val),
                    style=wx.TE_MULTILINE | wx.TE_NOHIDESEL | wx.HSCROLL)
    _registry.register("textarea", w)
    return w


def textarea_get(h):
    return _safe(_wxof(h).GetValue) or ""


def textarea_set(h, val):
    w = _wxof(h)
    if _is_alive(w):
        _safe(w.SetValue, str(val))


def textarea_append(h, val):
    w = _wxof(h)
    if _is_alive(w):
        _safe(w.AppendText, str(val))


def textarea_clear(h):
    w = _wxof(h)
    if _is_alive(w):
        _safe(w.SetValue, "")


def textarea_font(h, name, size):
    _set_font(_wxof(h), name, size, family=wx.FONTFAMILY_MODERN)


def textarea_on_change(h, cb):
    _bind_safe(_wxof(h), wx.EVT_TEXT, cb)


def textarea_on_focus(h, cb):
    _bind_safe(_wxof(h), wx.EVT_SET_FOCUS, cb)


# ==================== CHECKBOX / RADIO ====================
def checkbox(parent, text, default_val=False):
    w = wx.CheckBox(_wxof(parent), label=str(text))
    w.SetValue(bool(default_val))
    _registry.register("checkbox", w)
    return w


def checkbox_get(h):
    return bool(_safe(_wxof(h).GetValue))


def checkbox_set(h, val):
    w = _wxof(h)
    if _is_alive(w):
        _safe(w.SetValue, bool(val))


def checkbox_on_click(h, cb):
    w = _wxof(h)
    _bind_safe(w, wx.EVT_CHECKBOX, cb, lambda e: w.GetValue() if _is_alive(w) else None)


def radio(parent, text, value=None):
    w = wx.RadioButton(_wxof(parent), label=str(text))
    _registry.register("radio", w)
    return w


def radio_get(h):
    return bool(_safe(_wxof(h).GetValue))


def radio_set(h, val):
    w = _wxof(h)
    if _is_alive(w):
        _safe(w.SetValue, bool(val))


def radio_on_click(h, cb):
    w = _wxof(h)
    _bind_safe(w, wx.EVT_RADIOBUTTON, cb, lambda e: w.GetValue() if _is_alive(w) else None)


# ==================== COMBOBOX / CHOICE / LISTBOX ====================
def dropdown(parent, items=None):
    w = wx.ComboBox(_wxof(parent), choices=[str(x) for x in (items or [])], style=wx.CB_READONLY)
    _registry.register("dropdown", w)
    return w


combobox = dropdown


def dropdown_get(h):
    return _safe(_wxof(h).GetValue) or ""


def dropdown_set(h, val):
    w = _wxof(h)
    if _is_alive(w):
        _safe(w.SetValue, str(val))


def dropdown_items(h):
    return _safe(_wxof(h).GetStrings) or []


def dropdown_add(h, item):
    w = _wxof(h)
    if _is_alive(w):
        _safe(w.Append, str(item))


def dropdown_select_index(h, idx):
    w = _wxof(h)
    if _is_alive(w):
        _safe(w.SetSelection, _safe_int(idx))


def dropdown_selected_index(h):
    return _safe(_wxof(h).GetSelection) or -1


def dropdown_on_select(h, cb):
    w = _wxof(h)
    _bind_safe(w, wx.EVT_COMBOBOX, cb,
               lambda e: w.GetSelection() if _is_alive(w) else -1,
               lambda e: w.GetValue() if _is_alive(w) else "")


def choice(parent, items=None):
    w = wx.Choice(_wxof(parent), choices=[str(x) for x in (items or [])])
    _registry.register("choice", w)
    return w


def choice_get(h):
    w = _wxof(h)
    if not _is_alive(w):
        return ""
    sel = _safe(w.GetSelection)
    return _safe(w.GetString, sel) if sel is not None and sel >= 0 else ""


def choice_set(h, val):
    w = _wxof(h)
    if _is_alive(w):
        _safe(w.SetStringSelection, str(val))


def choice_items(h):
    return _safe(_wxof(h).GetStrings) or []


def choice_select_index(h, idx):
    w = _wxof(h)
    if _is_alive(w):
        _safe(w.SetSelection, _safe_int(idx))


def listbox(parent, items=None):
    w = wx.ListBox(_wxof(parent), choices=[str(x) for x in (items or [])])
    _registry.register("listbox", w)
    return w


def listbox_get(h):
    w = _wxof(h)
    if not _is_alive(w):
        return ""
    sel = _safe(w.GetSelection)
    return _safe(w.GetString, sel) if sel is not None and sel >= 0 else ""


def listbox_items(h):
    return _safe(_wxof(h).GetStrings) or []


def listbox_add(h, item):
    w = _wxof(h)
    if _is_alive(w):
        _safe(w.Append, str(item))


def listbox_clear(h):
    w = _wxof(h)
    if _is_alive(w):
        _safe(w.Clear)


def listbox_on_select(h, cb):
    _bind_safe(_wxof(h), wx.EVT_LISTBOX, cb)


def listbox_on_double_click(h, cb):
    _bind_safe(_wxof(h), wx.EVT_LISTBOX_DCLICK, cb)


# ==================== SPINBOX / SLIDER / PROGRESS ====================
def spinbox(parent, min_val=0, max_val=100, step=1, default_val=None):
    w = wx.SpinCtrl(_wxof(parent), min=_safe_int(min_val), max=_safe_int(max_val),
                    initial=_safe_int(default_val, _safe_int(min_val)))
    _safe(w.SetIncrement, _safe_int(step, 1))
    _registry.register("spinbox", w)
    return w


def spinbox_get(h):
    return _safe(_wxof(h).GetValue)


def spinbox_set(h, val):
    w = _wxof(h)
    if _is_alive(w):
        _safe(w.SetValue, _safe_int(val))


def spinbox_min(h, val):
    w = _wxof(h)
    if _is_alive(w):
        _safe(w.SetMin, _safe_int(val))


def spinbox_max(h, val):
    w = _wxof(h)
    if _is_alive(w):
        _safe(w.SetMax, _safe_int(val))


def spinbox_step(h, val):
    w = _wxof(h)
    if _is_alive(w):
        _safe(w.SetIncrement, _safe_int(val, 1))


def spinbox_on_change(h, cb):
    w = _wxof(h)
    _bind_safe(w, wx.EVT_SPINCTRL, cb, lambda e: w.GetValue() if _is_alive(w) else None)


def slider(parent, min_val=0, max_val=100, default_val=None):
    w = wx.Slider(_wxof(parent), minValue=_safe_int(min_val), maxValue=_safe_int(max_val),
                  value=_safe_int(default_val, _safe_int(min_val)))
    _registry.register("slider", w)
    return w


def slider_get(h):
    return _safe(_wxof(h).GetValue)


def slider_set(h, val):
    w = _wxof(h)
    if _is_alive(w):
        _safe(w.SetValue, _safe_int(val))


def slider_min(h, val):
    w = _wxof(h)
    if _is_alive(w):
        _safe(w.SetMin, _safe_int(val))


def slider_max(h, val):
    w = _wxof(h)
    if _is_alive(w):
        _safe(w.SetMax, _safe_int(val))


def slider_on_change(h, cb):
    w = _wxof(h)
    _bind_safe(w, wx.EVT_SLIDER, cb, lambda e: w.GetValue() if _is_alive(w) else None)


def progress(parent, value=0, max_val=100):
    w = wx.Gauge(_wxof(parent), range=_safe_int(max_val), style=wx.GA_HORIZONTAL)
    w.SetValue(_safe_int(value))
    _registry.register("progress", w)
    return w


def progress_get(h):
    return _safe(_wxof(h).GetValue)


def progress_set(h, val):
    w = _wxof(h)
    if _is_alive(w):
        _safe(w.SetValue, _safe_int(val))


def progress_max(h, val):
    w = _wxof(h)
    if _is_alive(w):
        _safe(w.SetRange, _safe_int(val))


def progress_pulse(h):
    w = _wxof(h)
    if _is_alive(w):
        _safe(w.Pulse)


_progress_timers = {}


def progress_start_pulse(h, interval_ms=300):
    w = _wxof(h)
    if not (_is_alive(w) and _wx_app):
        return
    try:
        t = wx.Timer(_wx_app)
        _wx_app.Bind(wx.EVT_TIMER, lambda e: _safe(w.Pulse), t)
        t.Start(_safe_int(interval_ms, 300))
        _progress_timers[id(w)] = t
    except Exception:
        pass


# ==================== IMAGE ====================
def image(parent, filepath=""):
    w = wx.StaticBitmap(_wxof(parent), size=wx.Size(_scale(16), _scale(16)))
    _registry.register("image", w)
    if filepath:
        image_load(w, filepath)
    return w


def image_load(h, filepath, width=None, height=None, fit="none"):
    _load_image(_wxof(h), filepath, width, height, fit)


def image_size(h):
    w = _wxof(h)
    if not _is_alive(w):
        return (0, 0)
    bmp = _safe(w.GetBitmap)
    return (bmp.GetWidth(), bmp.GetHeight()) if bmp and bmp.IsOk() else (0, 0)


def image_width(h):
    return image_size(h)[0]


def image_height(h):
    return image_size(h)[1]


def image_on_click(h, cb):
    _bind_safe(_wxof(h), wx.EVT_LEFT_UP, cb)


# ==================== CANVAS (extra drawing + events) ====================
def canvas(parent, width=200, height=200):
    w = _GuiCanvas(_wxof(parent), _scale(width), _scale(height))
    _registry.register("canvas", w)
    return w


def canvas_bgcolor(h, color):
    w = _wxof(h)
    if hasattr(w, "_bg") and _is_alive(w):
        c = _to_wx_color(color)
        if c:
            w._bg = c
            _safe(w.Refresh)


def canvas_font(h, name, size):
    w = _wxof(h)
    if hasattr(w, "_cmds") and _is_alive(w):
        try:
            w._font = wx.Font(_scale(size), wx.FONTFAMILY_DEFAULT,
                              wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL, faceName=str(name))
        except Exception:
            pass


def canvas_circle(h, x, y, r, color="#000000"):
    cid = _canvas_id_of(h)
    _CANVAS_OVAL(cid, x - r, y - r, x + r, y + r, fill=color, outline=color)


def canvas_line(h, x1, y1, x2, y2, color="#000000"):
    cid = _canvas_id_of(h)
    _CANVAS_LINE(cid, x1, y1, x2, y2, color)


def canvas_rect(h, x, y, w_, h_, color="#000000"):
    cid = _canvas_id_of(h)
    _CANVAS_RECT(cid, x, y, x + w_, y + h_, fill=color, outline=color)


def canvas_oval(h, x1, y1, x2, y2, color="#000000"):
    cid = _canvas_id_of(h)
    _CANVAS_OVAL(cid, x1, y1, x2, y2, fill=color, outline=color)


def canvas_text(h, x, y, text, color="#000000"):
    cid = _canvas_id_of(h)
    _CANVAS_TEXT(cid, x, y, text, color)


def canvas_clear(h):
    cid = _canvas_id_of(h)
    _CANVAS_CLEAR(cid)


def canvas_image(h, x, y, filepath):
    w = _wxof(h)
    if not (hasattr(w, "_cmds") and _is_alive(w)):
        return
    try:
        bmp = wx.Bitmap(str(filepath), wx.BITMAP_TYPE_ANY)
        if not bmp.IsOk():
            return

        def draw(dc, a=int(x), b=int(y), bp=bmp):
            dc.DrawBitmap(bp, a, b, True)

        w._cmds.append(draw)
        _safe(w.Refresh)
    except Exception:
        pass


def canvas_on_click(h, cb):
    w = _wxof(h)
    _bind_safe(w, wx.EVT_LEFT_UP, cb, lambda e: e.GetPosition().x, lambda e: e.GetPosition().y)


def canvas_on_move(h, cb):
    w = _wxof(h)
    _bind_safe(w, wx.EVT_MOTION, cb, lambda e: e.GetPosition().x, lambda e: e.GetPosition().y)


def canvas_on_right_click(h, cb):
    w = _wxof(h)
    _bind_safe(w, wx.EVT_RIGHT_UP, cb, lambda e: e.GetPosition().x, lambda e: e.GetPosition().y)


def canvas_on_double_click(h, cb):
    _bind_safe(_wxof(h), wx.EVT_LEFT_DCLICK, cb)


def _canvas_id_of(h):
    """Find the registry id for a canvas handle/wx object (for _CANVAS_*)."""
    if hasattr(h, "_id"):
        return h._id
    # reverse-lookup by wx object
    for cid, handle in _widgets.items():
        if handle._kind == "CANVAS" and handle._tk is h:
            return cid
    return None

# ==================== TREE / FILE_TREE ====================
def tree(parent):
    w = wx.TreeCtrl(_wxof(parent), style=wx.TR_DEFAULT_STYLE | wx.TR_HAS_BUTTONS)
    w._pylua_items = {}
    root = w.AddRoot("Root")
    w._pylua_items["_root"] = root
    _registry.register("tree", w)
    return w


def _tree_item_id(h, key):
    w = _wxof(h)
    if not _is_alive(w):
        return None
    if key is None:
        return w.GetSelection()
    items = getattr(w, "_pylua_items", {})
    return items.get(str(key))


def tree_add(h, text, parent_key=None):
    w = _wxof(h)
    if not _is_alive(w):
        return None
    try:
        parent = _tree_item_id(h, parent_key) or w.GetRootItem()
        item = w.AppendItem(parent, str(text))
        key = "item_%d" % (len(getattr(w, "_pylua_items", {})))
        if not hasattr(w, "_pylua_items"):
            w._pylua_items = {}
        w._pylua_items[key] = item
        w.SetItemData(item, key)
        return key
    except RuntimeError:
        return None


def _populate_tree(h, spec, parent_key=None):
    """Populate a TREEVIEW from a nested-list NODES spec.

    NODES is a list of root nodes; each node is ``[label, child, ...]`` where
    a child is either a string (a leaf) or another ``[label, ...]`` list (a
    subtree).  A bare string at the top level is treated as a root leaf.
    """
    if spec is None:
        return
    if isinstance(spec, str):
        tree_add(h, spec, parent_key)
        return
    if not isinstance(spec, (list, tuple)) or not spec:
        return
    if isinstance(spec[0], (list, tuple)):
        # a list of root node specs
        for node in spec:
            _populate_tree(h, node, parent_key)
        return
    # a single node: [label, child, ...]
    key = tree_add(h, spec[0], parent_key)
    for child in spec[1:]:
        _populate_tree(h, child, key)


def tree_remove(h, key):
    w = _wxof(h)
    item = _tree_item_id(h, key)
    if w is not None and _is_alive(w) and item is not None and item.IsOk():
        _safe(w.Delete, item)
        if hasattr(w, "_pylua_items"):
            w._pylua_items.pop(str(key), None)


def tree_text(h, key):
    w = _wxof(h)
    item = _tree_item_id(h, key)
    if w is not None and _is_alive(w) and item is not None and item.IsOk():
        return _safe(w.GetItemText, item) or ""
    return ""


def tree_clear(h):
    w = _wxof(h)
    if _is_alive(w):
        try:
            w.DeleteAllItems()
            root = w.AddRoot("Root")
            w._pylua_items = {"_root": root}
        except RuntimeError:
            pass


def tree_select(h, key):
    w = _wxof(h)
    item = _tree_item_id(h, key)
    if w is not None and _is_alive(w) and item is not None and item.IsOk():
        _safe(w.SelectItem, item)


def tree_selected(h):
    return _tree_selected(_wxof(h))


def tree_on_select(h, cb):
    w = _wxof(h)
    _bind_safe(w, wx.EVT_TREE_SEL_CHANGED, cb, lambda e: _tree_selected(w))


def tree_on_expand(h, cb):
    _bind_safe(_wxof(h), wx.EVT_TREE_ITEM_EXPANDED, cb)


def tree_on_double_click(h, cb):
    _bind_safe(_wxof(h), wx.EVT_TREE_ITEM_ACTIVATED, cb)


def file_tree(parent, callback_on_activate=None):
    w = wx.TreeCtrl(_wxof(parent), style=wx.TR_DEFAULT_STYLE | wx.TR_HAS_BUTTONS | wx.TR_HIDE_ROOT)
    w._pylua_paths = {}
    root = w.AddRoot("Files")
    w._pylua_paths[id(root)] = ""
    if callback_on_activate:
        def handler(evt, _w=w, _cb=callback_on_activate):
            item = evt.GetItem()
            path = _w._pylua_paths.get(id(item), "")
            _safe_callback(_cb, _w, path)
            evt.Skip()
        _safe(w.Bind, wx.EVT_TREE_ITEM_ACTIVATED, handler)
    _registry.register("file_tree", w)
    return w


def file_tree_populate(h, root_path):
    w = _wxof(h)
    if not (_is_alive(w) and os.path.isdir(root_path)):
        return
    try:
        w.DeleteAllItems()
        root = w.AddRoot(os.path.basename(root_path) or root_path)
        w._pylua_paths = {id(root): root_path}
        _file_tree_walk(w, root, root_path)
        if w.GetWindowStyleFlag() & wx.TR_HIDE_ROOT:
            # expanding the hidden root asserts in wxGTK — expand level 1 instead
            child, cookie = w.GetFirstChild(root)
            while child is not None and child.IsOk():
                _safe(w.Expand, child)
                child, cookie = w.GetNextChild(root, cookie)
        else:
            _safe(w.Expand, root)
    except RuntimeError:
        pass


def _file_tree_walk(w, parent_item, path):
    try:
        entries = sorted(os.listdir(path))
    except OSError:
        return
    for name in entries:
        full = os.path.join(path, name)
        item = w.AppendItem(parent_item, name)
        w._pylua_paths[id(item)] = full
        if os.path.isdir(full):
            _file_tree_walk(w, item, full)


def file_tree_get_path(h, item):
    w = _wxof(h)
    if not _is_alive(w):
        return ""
    return getattr(w, "_pylua_paths", {}).get(id(item), "")


# ==================== TABLE (ListCtrl) ====================
def table(parent, columns=None):
    w = wx.ListCtrl(_wxof(parent), style=wx.LC_REPORT | wx.BORDER_SUNKEN)
    if columns:
        _set_columns(w, "TABLE", columns)
    _registry.register("table", w)
    return w


def table_columns(h, columns):
    _set_columns(_wxof(h), "TABLE", columns)


def table_add_row(h, values):
    w = _wxof(h)
    if not _is_alive(w):
        return -1
    try:
        idx = w.InsertItem(w.GetItemCount(), str(values[0]) if values else "")
        for ci, val in enumerate(values[1:], start=1):
            w.SetItem(idx, ci, str(val))
        return idx
    except RuntimeError:
        return -1


def table_set(h, row, col, value):
    w = _wxof(h)
    if _is_alive(w):
        _safe(w.SetItem, _safe_int(row), _safe_int(col), str(value))


def table_get(h, row, col):
    w = _wxof(h)
    if not _is_alive(w):
        return ""
    try:
        return w.GetItem(_safe_int(row), _safe_int(col)).GetText() or ""
    except RuntimeError:
        return ""


def table_rows(h):
    return _safe(_wxof(h).GetItemCount) or 0


def table_clear(h):
    w = _wxof(h)
    if _is_alive(w):
        _safe(w.DeleteAllItems)


def table_selected(h):
    return _safe(_wxof(h).GetFirstSelected)


def table_on_select(h, cb):
    _bind_safe(_wxof(h), wx.EVT_LIST_ITEM_SELECTED, cb, lambda e: e.GetIndex())


def table_on_double_click(h, cb):
    _bind_safe(_wxof(h), wx.EVT_LIST_ITEM_ACTIVATED, cb, lambda e: e.GetIndex())


def table_on_column_click(h, cb):
    _bind_safe(_wxof(h), wx.EVT_LIST_COL_CLICK, cb, lambda e: e.GetColumn())


# ==================== NOTEBOOK / TABS ====================
def tabs(parent):
    nb = wx.Notebook(_wxof(parent))
    _registry.register("notebook", nb)
    return nb


def tabs_add(h, title):
    nb = _wxof(h)
    if not _is_alive(nb):
        return None
    page = wx.Panel(nb)
    _safe(nb.AddPage, page, str(title))
    return page


def tabs_add_editor(h, title):
    """Add a NOTEBOOK page holding a full-size EDITOR (Scintilla, or a plain
    multiline text area when Scintilla is unavailable).  Returns the editor
    handle; the editor fills the page and resizes with it."""
    nb = _wxof(h)
    if not _is_alive(nb):
        return None
    page = wx.Panel(nb)
    sizer = wx.BoxSizer(wx.VERTICAL)
    _safe(page.SetSizer, sizer)
    ed = editor(page, "")
    edw = ed._tk if hasattr(ed, "_tk") else ed
    _safe(sizer.Add, edw, 1, wx.EXPAND | wx.ALL, 0)
    _safe(nb.AddPage, page, str(title))
    return ed


def tabs_select(h, idx):
    nb = _wxof(h)
    if _is_alive(nb):
        _safe(nb.SetSelection, _safe_int(idx))


def tabs_remove(h, idx):
    nb = _wxof(h)
    if _is_alive(nb):
        _safe(nb.DeletePage, _safe_int(idx))


def tabs_count(h):
    return _safe(_wxof(h).GetPageCount) or 0


def tabs_selected(h):
    return _safe(_wxof(h).GetSelection) or 0


def tabs_set_title(h, idx, title):
    nb = _wxof(h)
    if _is_alive(nb):
        _safe(nb.SetPageText, _safe_int(idx), str(title))


def tabs_on_change(h, cb):
    _bind_safe(_wxof(h), wx.EVT_NOTEBOOK_PAGE_CHANGED, cb, lambda e: e.GetSelection())


# ==================== STATUS BAR ====================
def statusbar(win, num_fields=1):
    top = _wxof(win)
    try:
        top = top.GetTopLevelParent()
    except Exception:
        pass
    if isinstance(top, wx.Frame) and _is_alive(top):
        try:
            sb = top.GetStatusBar() or top.CreateStatusBar(_safe_int(num_fields, 1))
            _registry.register("statusbar", sb)
            return sb
        except RuntimeError:
            pass
    return None


def statusbar_set_text(h, text, field=0):
    sb = _wxof(h)
    if _is_alive(sb):
        try:
            sb.SetStatusText(str(text), _safe_int(field, 0))
        except (RuntimeError, Exception):
            _safe(sb.SetLabel, str(text))


def statusbar_get_text(h, field=0):
    sb = _wxof(h)
    if not _is_alive(sb):
        return ""
    try:
        return sb.GetStatusText(_safe_int(field, 0)) or ""
    except (RuntimeError, Exception):
        return _safe(sb.GetLabel) or ""


def statusbar_set_fields(h, num):
    sb = _wxof(h)
    if _is_alive(sb):
        try:
            sb.SetFieldsCount(_safe_int(num, 1))
        except RuntimeError:
            pass


_STATUSBAR_WIDTHS = {}  # GetId() -> widths list (wx proxies reject custom attrs)


def statusbar_set_widths(h, widths):
    sb = _wxof(h)
    if _is_alive(sb):
        try:
            widths = [_safe_int(x) for x in widths]
            widths = _statusbar_fit(sb, widths)
            if hasattr(sb, "SetStatusWidths"):
                sb.SetStatusWidths(widths)
            else:
                _log.warning("statusbar_set_widths: not supported by this build")
                return
            _STATUSBAR_WIDTHS[sb.GetId()] = widths
        except (RuntimeError, Exception) as e:
            _log.warning("statusbar_set_widths: %s", e)


def _statusbar_fit(sb, values):
    """Pad/trim a per-field list to the status bar's actual field count."""
    try:
        n = int(sb.GetFieldsCount())
    except (RuntimeError, Exception):
        n = 0
    if n <= 0:
        return list(values)
    if len(values) < n:
        return list(values) + [-1] * (n - len(values))
    return list(values[:n])


# ==================== MENUBAR / MENU / TOOLBAR ====================
def menubar(owner):
    top = _wxof(owner)
    try:
        top = top.GetTopLevelParent()
    except Exception:
        pass
    if isinstance(top, wx.Frame) and _is_alive(top):
        mb = top.GetMenuBar() or wx.MenuBar()
        if top.GetMenuBar() is None:
            _safe(top.SetMenuBar, mb)
        return mb
    return wx.MenuBar()


def menubar_add(h, menu, title):
    mb = _wxof(h)
    m = _wxof(menu)
    if _is_alive(mb):
        _safe(mb.Append, m, str(title))


def menu():
    m = wx.Menu()
    return _WidgetHandle(m, "MENU", "menu#%d" % _factory_seq())


def menu_add(h, label, callback=None, id=None, accel=None):
    m = _wxof(h)
    if not _is_alive(m):
        return None
    try:
        mid = id if id is not None else wx.NewIdRef()
        if label == "-":
            return m.AppendSeparator()
        text = str(label)
        accel_text = _parse_hotkey_combo(accel) if accel else None
        if accel_text:
            text = text + "\t" + accel_text
        item = m.Append(mid, text)
        if accel_text:
            try:
                entry = wx.AcceleratorEntry()
                if entry.FromString(accel_text):
                    item.SetAccel(entry)
            except Exception:
                pass
        if callback and _wx_app:
            for top in wx.GetTopLevelWindows():
                if isinstance(top, wx.Frame) and _is_alive(top):
                    _safe(top.Bind, wx.EVT_MENU, lambda e, _cb=callback: _safe_callback(_cb),
                          id=mid)
        return item
    except RuntimeError:
        return None


def menu_add_separator(h):
    m = _wxof(h)
    if _is_alive(m):
        _safe(m.AppendSeparator)


def menu_add_submenu(h, label, submenu):
    m = _wxof(h)
    sm = _wxof(submenu)
    if _is_alive(m):
        _safe(m.AppendSubMenu, sm, str(label))


def menu_add_checkbox(h, label, checked=False, callback=None):
    m = _wxof(h)
    if not _is_alive(m):
        return None
    try:
        mid = wx.NewIdRef()
        item = m.AppendCheckItem(mid, str(label))
        item.Check(bool(checked))
        if callback:
            for top in wx.GetTopLevelWindows():
                if isinstance(top, wx.Frame) and _is_alive(top):
                    _safe(top.Bind, wx.EVT_MENU, lambda e, _cb=callback: _safe_callback(_cb), id=mid)
        return item
    except RuntimeError:
        return None


def menu_add_radio(h, label, group_items=None, callback=None):
    m = _wxof(h)
    if not _is_alive(m):
        return None
    try:
        mid = wx.NewIdRef()
        item = m.AppendRadioItem(mid, str(label))
        if callback:
            for top in wx.GetTopLevelWindows():
                if isinstance(top, wx.Frame) and _is_alive(top):
                    _safe(top.Bind, wx.EVT_MENU, lambda e, _cb=callback: _safe_callback(_cb), id=mid)
        return item
    except RuntimeError:
        return None


def toolbar(owner):
    top = _wxof(owner)
    try:
        top = top.GetTopLevelParent()
    except Exception:
        pass
    if isinstance(top, wx.Frame) and _is_alive(top):
        try:
            tb = top.GetToolBar() or top.CreateToolBar()
            return _WidgetHandle(tb, "TOOLBAR", "toolbar#%d" % _factory_seq())
        except RuntimeError:
            pass
    tb = wx.ToolBar(_wxof(owner))
    return _WidgetHandle(tb, "TOOLBAR", "toolbar#%d" % _factory_seq())


def _toolbar_default_bitmap(size=16):
    """A small valid placeholder bitmap.

    wxMSW's toolbar asserts "invalid tool button bitmap" in Realize() when a
    tool was added with wx.NullBitmap, so tools without an explicit bitmap
    get this neutral square instead.  (GTK tolerated NullBitmap; MSW does not.)
    """
    try:
        s = _scale(size)
        bmp = wx.Bitmap(s, s, 32)
        mdc = wx.MemoryDC(bmp)
        mdc.SetBackground(wx.Brush(wx.Colour(78, 118, 178)))
        mdc.Clear()
        mdc.SetPen(wx.Pen(wx.Colour(255, 255, 255), 1))
        mdc.SetBrush(wx.Brush(wx.Colour(255, 255, 255), wx.TRANSPARENT_BRUSH))
        mdc.DrawRoundedRectangle(1, 1, s - 2, s - 2, 2)
        mdc.SelectObject(wx.NullBitmap)
        return bmp if bmp.IsOk() else wx.ArtProvider.GetBitmap(wx.ART_INFORMATION)
    except Exception:
        return wx.ArtProvider.GetBitmap(wx.ART_INFORMATION)


_ICON_COLORS = {
    # Line-drawn glyphs: a blue that stays visible on both dark and light
    # toolbars (the old dark gray vanished on dark toolbar backgrounds).
    "stroke": (86, 122, 190),
    "fill": (250, 250, 250),
    "paper": (255, 255, 255),
    "folder": (238, 204, 110),
    "disk": (86, 122, 190),
    "run": (64, 156, 72),
    "check": (64, 156, 72),
    "stop": (200, 72, 64),
    "warning": (232, 176, 36),
    "info": (66, 133, 244),
    "error": (200, 72, 64),
}


# Icon name -> wx.ArtProvider stock-art ids (tried in order; the first id
# that exists in the running wx build and yields a valid bitmap wins).
# Names without an entry (wrap) or with no usable stock id fall back to the
# programmatically drawn glyphs in _toolbar_icon_bitmap.
_ART_ICON_IDS = {
    "new": ("ART_NEW",),
    "open": ("ART_FILE_OPEN", "ART_OPEN"),
    "save": ("ART_FILE_SAVE", "ART_SAVE"),
    "find": ("ART_FIND", "ART_SEARCH"),
    "goto": ("ART_JUMP_TO", "ART_GO_FORWARD"),
    "refresh": ("ART_REFRESH", "ART_RELOAD"),
    "check": ("ART_TICK_MARK", "ART_APPLY"),
    "run": ("ART_MEDIA_PLAY", "ART_GO_FORWARD"),
    "stop": ("ART_CROSS_MARK", "ART_DELETE"),
    "help": ("ART_HELP", "ART_HELP_BOOK"),
    "undo": ("ART_UNDO",),
    "redo": ("ART_REDO",),
    "back": ("ART_GO_BACK",),
    "forward": ("ART_GO_FORWARD",),
    "home": ("ART_GO_HOME",),
    "plus": ("ART_PLUS", "ART_ADD"),
    "minus": ("ART_MINUS", "ART_REMOVE"),
    "info": ("ART_INFORMATION", "ART_TIP"),
    "warning": ("ART_WARNING",),
    "error": ("ART_ERROR",),
    "print": ("ART_PRINT",),
    "copy": ("ART_COPY",),
    "cut": ("ART_CUT",),
    "paste": ("ART_PASTE",),
    "up": ("ART_GO_UP",),
    "down": ("ART_GO_DOWN",),
    "left": ("ART_GO_BACK",),
    "right": ("ART_GO_FORWARD",),
    "exit": ("ART_QUIT",),
}


def _art_icon_bitmap(name, size=16):
    """wx built-in (stock) bitmap for a toolbar icon name, or None."""
    try:
        ap = getattr(wx, "ArtProvider", None)
        if ap is None:
            return None
        s = _scale(size)
        for attr in _ART_ICON_IDS.get(str(name).strip().lower(), ()):
            art = getattr(wx, attr, None)
            if art is None:
                continue
            try:
                bmp = ap.GetBitmap(art, wx.ART_TOOLBAR, wx.Size(s, s))
            except Exception:
                continue
            if bmp is not None and getattr(bmp, "IsOk", lambda: False)():
                return bmp
    except Exception:
        return None
    return None


def _toolbar_icon_bitmap(name, size=16):
    """A toolbar icon: wx stock art (wx.ArtProvider) when available, else a
    programmatically drawn glyph.  Aliases: rescan -> refresh,
    search -> find, contents -> home; unknown names draw the neutral
    placeholder.
    """
    try:
        s = _scale(size)
        key = str(name).strip().lower()
        if key == "rescan":
            key = "refresh"
        if key == "search":
            key = "find"
        if key == "contents":
            key = "home"
        art_bmp = _art_icon_bitmap(key, size)
        if art_bmp is not None:
            return art_bmp
        bmp = wx.Bitmap(s, s, 32)
        mdc = wx.MemoryDC(bmp)
        mdc.SetBackground(wx.Brush(wx.Colour(0, 0, 0, 0)))
        mdc.Clear()
        r, g, b = _ICON_COLORS["stroke"]
        mdc.SetPen(wx.Pen(wx.Colour(r, g, b), 1))
        fr, fg, fb = _ICON_COLORS["fill"]
        mdc.SetBrush(wx.Brush(wx.Colour(fr, fg, fb)))
        m2 = max(2, s // 8)
        x0, y0, x1, y1 = m2, m2, s - m2, s - m2
        if key == "new":
            mdc.DrawRectangle(x0, y0, x1 - x0, y1 - y0)
            mdc.DrawLine(x0 + 2, y0 + (y1 - y0) // 3, x1 - 2, y0 + (y1 - y0) // 3)
            mdc.DrawLine(x0 + 2, y0 + 2 * (y1 - y0) // 3, x1 - 2, y0 + 2 * (y1 - y0) // 3)
        elif key == "open":
            fr, fg, fb = _ICON_COLORS["folder"]
            mdc.SetBrush(wx.Brush(wx.Colour(fr, fg, fb)))
            mdc.DrawRectangle(x0, y0 + (y1 - y0) // 3, x1 - x0, y1 - y0 - (y1 - y0) // 3)
            mdc.DrawRectangle(x0, y0, (x1 - x0) // 2, (y1 - y0) // 3)
        elif key == "save":
            fr, fg, fb = _ICON_COLORS["disk"]
            mdc.SetBrush(wx.Brush(wx.Colour(fr, fg, fb)))
            mdc.DrawRectangle(x0, y0, x1 - x0, y1 - y0)
            mdc.SetBrush(wx.Brush(wx.Colour(255, 255, 255)))
            mdc.DrawRectangle(x0 + 2, y0 + 2, x1 - x0 - 4, (y1 - y0) // 3)
            mdc.DrawRectangle(x0 + 2, y1 - (y1 - y0) // 2, x1 - x0 - 4, (y1 - y0) // 2 - 1)
        elif key in ("find",):
            mdc.SetBrush(wx.Brush(wx.Colour(255, 255, 255)))
            q = (x1 - x0) * 2 // 3
            mdc.DrawEllipse(x0, y0, q, q)
            mdc.DrawLine(x0 + q - 1, y0 + q - 1, x1, y1)
        elif key == "goto":
            mdc.DrawLine(x0, half_y(y0, y1), x1 - 2, half_y(y0, y1))
            mdc.DrawPolygon([wx.Point(x1 - 4, half_y(y0, y1) - 3),
                             wx.Point(x1, half_y(y0, y1)),
                             wx.Point(x1 - 4, half_y(y0, y1) + 3)])
        elif key == "refresh":
            mdc.SetBrush(wx.Brush(wx.Colour(0, 0, 0, 0), wx.TRANSPARENT_BRUSH))
            cx, cy = half_x(x0, x1), half_y(y0, y1)
            rr = min(x1 - x0, y1 - y0) // 2
            mdc.DrawArc(cx + rr, cy, cx - rr, cy, cx, cy)
            mdc.DrawArc(cx - rr, cy, cx + rr, cy, cx, cy)
            mdc.SetBrush(wx.Brush(wx.Colour(fr, fg, fb)))
            mdc.DrawPolygon([wx.Point(cx + rr - 2, cy - 4), wx.Point(cx + rr + 3, cy),
                             wx.Point(cx + rr - 2, cy + 4)])
        elif key == "check":
            rr, gg, bb = _ICON_COLORS["check"]
            mdc.SetPen(wx.Pen(wx.Colour(rr, gg, bb), max(2, s // 8)))
            mdc.DrawLine(x0, half_y(y0, y1), x0 + (x1 - x0) // 3, y1 - 1)
            mdc.DrawLine(x0 + (x1 - x0) // 3, y1 - 1, x1, y0 + 1)
        elif key == "run":
            rr, gg, bb = _ICON_COLORS["run"]
            mdc.SetBrush(wx.Brush(wx.Colour(rr, gg, bb)))
            mdc.SetPen(wx.Pen(wx.Colour(rr, gg, bb), 1))
            mdc.DrawPolygon([wx.Point(x0 + 1, y0), wx.Point(x1, half_y(y0, y1)),
                             wx.Point(x0 + 1, y1)])
        elif key == "stop":
            rr, gg, bb = _ICON_COLORS["stop"]
            mdc.SetBrush(wx.Brush(wx.Colour(rr, gg, bb)))
            mdc.SetPen(wx.Pen(wx.Colour(rr, gg, bb), 1))
            mdc.DrawRectangle(x0, y0, x1 - x0, y1 - y0)
        elif key == "help":
            rr, gg, bb = _ICON_COLORS["info"]
            mdc.SetPen(wx.Pen(wx.Colour(rr, gg, bb), 1))
            mdc.SetBrush(wx.Brush(wx.Colour(rr, gg, bb)))
            mdc.DrawEllipse(x0, y0, x1 - x0, y1 - y0)
            mdc.SetTextForeground(wx.Colour(255, 255, 255))
            mdc.SetFont(wx.Font(_scale(9), wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL,
                                wx.FONTWEIGHT_BOLD))
            mdc.DrawText("?", x0 + (x1 - x0) // 3, y0 - 1)
        elif key == "undo":
            mdc.SetBrush(wx.Brush(wx.Colour(0, 0, 0, 0), wx.TRANSPARENT_BRUSH))
            cx, cy = half_x(x0, x1), half_y(y0, y1)
            rr = min(x1 - x0, y1 - y0) // 2
            mdc.DrawArc(cx + rr, cy + rr // 2, cx - rr, cy + rr // 2, cx, cy + rr // 2)
            mdc.DrawPolygon([wx.Point(cx - rr - 3, cy - 2), wx.Point(cx - rr + 2, cy - 5),
                             wx.Point(cx - rr + 2, cy + 3)])
        elif key == "back":
            mdc.DrawPolygon([wx.Point(x1 - 2, half_y(y0, y1) - 4), wx.Point(x1 - 2, half_y(y0, y1) + 4),
                             wx.Point(x0, half_y(y0, y1))])
        elif key == "forward":
            mdc.DrawPolygon([wx.Point(x0 + 2, half_y(y0, y1) - 4), wx.Point(x0 + 2, half_y(y0, y1) + 4),
                             wx.Point(x1, half_y(y0, y1))])
        elif key == "home":
            mdc.DrawPolygon([wx.Point(half_x(x0, x1), y0), wx.Point(x1, half_y(y0, y1)),
                             wx.Point(x0, half_y(y0, y1))])
            mdc.DrawRectangle(x0 + 2, half_y(y0, y1), x1 - x0 - 4, y1 - half_y(y0, y1))
        elif key == "plus":
            mdc.DrawLine(half_x(x0, x1), y0, half_x(x0, x1), y1)
            mdc.DrawLine(x0, half_y(y0, y1), x1, half_y(y0, y1))
        elif key == "minus":
            mdc.DrawLine(x0, half_y(y0, y1), x1, half_y(y0, y1))
        elif key == "info":
            rr, gg, bb = _ICON_COLORS["info"]
            mdc.SetPen(wx.Pen(wx.Colour(rr, gg, bb), 1))
            mdc.SetBrush(wx.Brush(wx.Colour(rr, gg, bb)))
            mdc.DrawEllipse(x0, y0, x1 - x0, y1 - y0)
            mdc.SetTextForeground(wx.Colour(255, 255, 255))
            mdc.SetFont(wx.Font(_scale(9), wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL,
                                wx.FONTWEIGHT_BOLD))
            mdc.DrawText("i", x0 + (x1 - x0) // 2 - 1, y0 - 1)
        elif key == "warning":
            rr, gg, bb = _ICON_COLORS["warning"]
            mdc.SetPen(wx.Pen(wx.Colour(rr, gg, bb), 1))
            mdc.SetBrush(wx.Brush(wx.Colour(rr, gg, bb)))
            mdc.DrawPolygon([wx.Point(half_x(x0, x1), y0), wx.Point(x1, y1),
                             wx.Point(x0, y1)])
            mdc.SetTextForeground(wx.Colour(0, 0, 0))
            mdc.SetFont(wx.Font(_scale(8), wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL,
                                wx.FONTWEIGHT_BOLD))
            mdc.DrawText("!", half_x(x0, x1) - 2, y0 + 2)
        elif key == "error":
            rr, gg, bb = _ICON_COLORS["error"]
            mdc.SetPen(wx.Pen(wx.Colour(rr, gg, bb), 1))
            mdc.SetBrush(wx.Brush(wx.Colour(rr, gg, bb)))
            mdc.DrawEllipse(x0, y0, x1 - x0, y1 - y0)
            mdc.SetPen(wx.Pen(wx.Colour(255, 255, 255), max(2, s // 8)))
            mdc.DrawLine(x0 + 3, y0 + 3, x1 - 3, y1 - 3)
            mdc.DrawLine(x1 - 3, y0 + 3, x0 + 3, y1 - 3)
        elif key == "print":
            mdc.SetBrush(wx.Brush(wx.Colour(*_ICON_COLORS["paper"])))
            mdc.DrawRectangle(x0 + 2, y0, x1 - x0 - 4, (y1 - y0) // 2)
            mdc.SetBrush(wx.Brush(wx.Colour(*_ICON_COLORS["disk"])))
            mdc.DrawRectangle(x0, y0 + (y1 - y0) // 3, x1 - x0, (y1 - y0) // 2)
            mdc.SetBrush(wx.Brush(wx.Colour(*_ICON_COLORS["paper"])))
            mdc.DrawRectangle(x0 + 2, y0 + (y1 - y0) * 2 // 3, x1 - x0 - 4, (y1 - y0) // 3)
        elif key == "copy":
            mdc.SetBrush(wx.Brush(wx.Colour(0, 0, 0, 0), wx.TRANSPARENT_BRUSH))
            mdc.DrawRectangle(x0, y0, (x1 - x0) * 2 // 3, (y1 - y0) * 2 // 3)
            mdc.DrawRectangle(x0 + (x1 - x0) // 3, y0 + (y1 - y0) // 3,
                              (x1 - x0) * 2 // 3, (y1 - y0) * 2 // 3)
        elif key == "cut":
            mdc.DrawLine(x0 + 2, y0, x1 - 2, y1 - 4)
            mdc.DrawLine(x1 - 2, y0, x0 + 2, y1 - 4)
            mdc.DrawEllipse(x0, y1 - 5, 5, 5)
            mdc.DrawEllipse(x1 - 5, y1 - 5, 5, 5)
        elif key == "paste":
            mdc.SetBrush(wx.Brush(wx.Colour(*_ICON_COLORS["paper"])))
            mdc.DrawRectangle(x0 + 1, y0 + 2, x1 - x0 - 2, y1 - y0 - 2)
            mdc.SetBrush(wx.Brush(wx.Colour(*_ICON_COLORS["disk"])))
            mdc.DrawRectangle(half_x(x0, x1) - 3, y0, 7, 4)
        elif key == "redo":
            mdc.SetBrush(wx.Brush(wx.Colour(0, 0, 0, 0), wx.TRANSPARENT_BRUSH))
            cx, cy = half_x(x0, x1), half_y(y0, y1)
            rr = min(x1 - x0, y1 - y0) // 2
            mdc.DrawArc(cx - rr, cy + rr // 2, cx + rr, cy + rr // 2, cx, cy + rr // 2)
            mdc.DrawPolygon([wx.Point(cx + rr - 2, cy - 2), wx.Point(cx + rr + 2, cy - 5),
                             wx.Point(cx + rr + 2, cy + 3)])
        elif key in ("up", "down", "left", "right"):
            cx, cy = half_x(x0, x1), half_y(y0, y1)
            if key == "up":
                mdc.DrawPolygon([wx.Point(cx - 4, cy + 3), wx.Point(cx + 4, cy + 3), wx.Point(cx, y0)])
            elif key == "down":
                mdc.DrawPolygon([wx.Point(cx - 4, cy - 3), wx.Point(cx + 4, cy - 3), wx.Point(cx, y1)])
            elif key == "left":
                mdc.DrawPolygon([wx.Point(cx + 3, cy - 4), wx.Point(cx + 3, cy + 4), wx.Point(x0, cy)])
            else:
                mdc.DrawPolygon([wx.Point(cx - 3, cy - 4), wx.Point(cx - 3, cy + 4), wx.Point(x1, cy)])
        elif key == "exit":
            cy = half_y(y0, y1)
            mdc.DrawLine(x0 + 2, y0, x0 + 2, y1)
            mdc.DrawLine(x0 + 4, y0, x0 + 8, y0)
            mdc.DrawLine(x0 + 4, y1, x0 + 8, y1)
            mdc.DrawLine(x0 + 5, cy, x1 - 2, cy)
            mdc.DrawPolygon([wx.Point(x1 - 4, cy - 3), wx.Point(x1, cy), wx.Point(x1 - 4, cy + 3)])
        elif key == "wrap":
            mdc.DrawLine(x0, y0 + 2, x1 - 4, y0 + 2)
            mdc.DrawLine(x0, y1 - 2, x1 - 4, y1 - 2)
            mdc.SetBrush(wx.Brush(wx.Colour(0, 0, 0, 0), wx.TRANSPARENT_BRUSH))
            mdc.DrawArc(x1 - 2, y0 + 2, x1 - 2, y1 - 2, x1 - 2, half_y(y0, y1))
        else:
            return _toolbar_default_bitmap(size)
        mdc.SelectObject(wx.NullBitmap)
        return bmp if bmp.IsOk() else _toolbar_default_bitmap(size)
    except Exception:
        return _toolbar_default_bitmap(size)


def half_y(y0, y1):
    return (y0 + y1) // 2


def half_x(x0, x1):
    return (x0 + x1) // 2


def toolbar_icon(name, size=16):
    """A small named toolbar glyph (see _toolbar_icon_bitmap)."""
    return _toolbar_icon_bitmap(name, size)


def toolbar_add_button(h, label, callback=None, bitmap=None, icon=None):
    tb = _wxof(h)
    if not _is_alive(tb):
        return None
    try:
        if bitmap is not None:
            bmp = _wxof(bitmap)
        elif icon is not None:
            bmp = _toolbar_icon_bitmap(icon)
        else:
            bmp = _toolbar_default_bitmap()
        if not getattr(bmp, "IsOk", lambda: False)():
            bmp = _toolbar_default_bitmap()
        mid = wx.NewIdRef()
        tb.AddTool(mid, str(label), bmp, str(label))
        if callback:
            _safe(tb.Bind, wx.EVT_TOOL, lambda e, _cb=callback: _safe_callback(_cb), id=mid)
        _safe(tb.Realize)
        return mid
    except RuntimeError:
        return None


def toolbar_add_separator(h):
    tb = _wxof(h)
    if _is_alive(tb):
        _safe(tb.AddSeparator)
        _safe(tb.Realize)


def toolbar_add_control(h, widget):
    tb = _wxof(h)
    w = _wxof(widget)
    if _is_alive(tb) and isinstance(w, wx.Window):
        try:
            if w.GetParent() is not tb:
                w.Reparent(tb)
            _safe(tb.AddControl, w)
        except (RuntimeError, Exception) as e:
            _log.warning("toolbar add control: %s", e)
        _safe(tb.Realize)


def toolbar_add_toggle(h, label, callback=None, icon=None):
    tb = _wxof(h)
    if not _is_alive(tb):
        return None
    try:
        mid = wx.NewIdRef()
        # Phoenix requires the bitmap arguments on AddCheckTool, and wxMSW
        # needs a *valid* bitmap — see _toolbar_default_bitmap().
        bmp = _toolbar_icon_bitmap(icon) if icon else _toolbar_default_bitmap()
        tb.AddCheckTool(mid, str(label), bmp, bmp, str(label))
        if callback:
            _safe(tb.Bind, wx.EVT_TOOL, lambda e, _cb=callback: _safe_callback(_cb), id=mid)
        _safe(tb.Realize)
        return mid
    except RuntimeError:
        return None


# ==================== SPLITTER ====================
def splitter(parent, orientation="horizontal"):
    style = wx.SP_3D | (wx.SP_VERTICAL if str(orientation).lower().startswith("v")
                        else wx.SP_HORIZONTAL)
    w = wx.SplitterWindow(_wxof(parent), style=style)
    _registry.register("splitter", w)
    return _WidgetHandle(w, "SPLITTER", "splitter#%d" % _factory_seq())


def _splitter_adopt(sp, widget):
    """Make sure a pane is a child of the splitter before splitting."""
    if isinstance(widget, wx.Window) and widget.GetParent() is not sp:
        try:
            widget.Reparent(sp)
        except (RuntimeError, Exception) as e:
            _log.warning("splitter reparent: %s", e)


def splitter_split_vertical(h, top_widget, bottom_widget, sash=0):
    sp = _wxof(h)
    t = _wxof(top_widget)
    b = _wxof(bottom_widget)
    if _is_alive(sp) and isinstance(t, wx.Window) and isinstance(b, wx.Window):
        _splitter_adopt(sp, t)
        _splitter_adopt(sp, b)
        _safe(sp.SplitHorizontally, t, b, _scale(_safe_int(sash)))


def splitter_split_horizontal(h, left_widget, right_widget, sash=0):
    sp = _wxof(h)
    l = _wxof(left_widget)
    r = _wxof(right_widget)
    if _is_alive(sp) and isinstance(l, wx.Window) and isinstance(r, wx.Window):
        _splitter_adopt(sp, l)
        _splitter_adopt(sp, r)
        _safe(sp.SplitVertically, l, r, _scale(_safe_int(sash)))


def splitter_unsplit(h):
    sp = _wxof(h)
    if _is_alive(sp):
        _safe(sp.Unsplit)


def splitter_get_position(h):
    sp = _wxof(h)
    if not _is_alive(sp):
        return 0
    px = _safe(sp.GetSashPosition)
    try:
        return int(round(float(px) / _get_dpi_scale()))
    except (TypeError, ValueError):
        return 0


def splitter_set_sash(h, px):
    sp = _wxof(h)
    if _is_alive(sp):
        _safe(sp.SetSashPosition, _scale(_safe_int(px)))


def splitter_on_sash_change(h, cb):
    _bind_safe(_wxof(h), wx.EVT_SPLITTER_SASH_POS_CHANGED, cb)


# ==================== SCROLLPANEL / SCROLL_PAGE ====================
def scrollpanel(parent, scroll_x=True, scroll_y=True):
    pw = _wxof(parent)
    if _scrolledpanel is not None:
        style = wx.TAB_TRAVERSAL
        if scroll_y:
            style |= wx.VSCROLL
        if scroll_x:
            style |= wx.HSCROLL
        sp = _scrolledpanel.ScrolledPanel(pw, style=style)
        _safe(sp.SetScrollRate, _scale(15), _scale(15))
        _safe(sp.SetupScrolling, scroll_x=bool(scroll_x), scroll_y=bool(scroll_y), scrollToTop=True)
        _registry.register("scrollpanel", sp)
        return sp
    sw = wx.ScrolledWindow(pw, style=wx.VSCROLL | wx.HSCROLL)
    _safe(sw.SetScrollRate, _scale(5), _scale(5))
    _registry.register("scrollpanel", sw)
    return sw


def scrollpanel_layout(h, sizer):
    sp = _wxof(h)
    sz = _wxof(sizer) if hasattr(sizer, "_tk") else sizer
    if not (_is_alive(sp) and isinstance(sz, wx.Sizer)):
        return
    try:
        sp.SetSizer(sz)
        if _scrolledpanel is not None and isinstance(sp, _scrolledpanel.ScrolledPanel):
            sp.SetupScrolling(scroll_x=True, scroll_y=True, scrollToTop=True)
        else:
            sp.FitInside()
        sp.Layout()
    except RuntimeError:
        pass


def scrollpanel_fit(h):
    sp = _wxof(h)
    if _is_alive(sp):
        try:
            if hasattr(sp, "FitInside"):
                sp.FitInside()
        except RuntimeError:
            pass


def scrollpanel_scroll_to(h, x, y):
    sp = _wxof(h)
    if not _is_alive(sp):
        return
    try:
        if _scrolledpanel is not None and isinstance(sp, _scrolledpanel.ScrolledPanel):
            sp.Scroll(int(x), int(y))
        else:
            ux, uy = sp.GetScrollPixelsPerUnit()
            sp.Scroll(_safe_int(x) // max(ux, 1), _safe_int(y) // max(uy, 1))
    except RuntimeError:
        pass


def scrollpanel_scroll_to_widget(h, child):
    sp = _wxof(h)
    ch = _wxof(child)
    if not (_is_alive(sp) and _is_alive(ch)):
        return
    try:
        pos = ch.GetPosition()
        scrollpanel_scroll_to(sp, pos.x, pos.y)
    except RuntimeError:
        pass


def scrollpanel_scroll_top(h):
    sp = _wxof(h)
    if _is_alive(sp):
        _safe(sp.Scroll, 0, 0)


def scrollpanel_scroll_bottom(h):
    sp = _wxof(h)
    if not _is_alive(sp):
        return
    try:
        vs = sp.GetVirtualSize()
        cs = sp.GetClientSize()
        scrollpanel_scroll_to(sp, 0, max(0, vs.height - cs.height))
    except RuntimeError:
        pass


def scroll_page(parent, header_widget=None):
    """Build a browser-style fixed-header + scroll body.  Returns a dict."""
    root = wx.Panel(_wxof(parent))
    _registry.register("scroll_page", root)
    outer = wx.BoxSizer(wx.VERTICAL)
    if header_widget is not None and _is_alive(_wxof(header_widget)):
        outer.Add(_wxof(header_widget), 0, wx.EXPAND | wx.ALL, _scale(5))
    sp = scrollpanel(root, scroll_x=False, scroll_y=True)
    content = wx.BoxSizer(wx.VERTICAL)
    scrollpanel_layout(sp, content)
    outer.Add(sp, 1, wx.EXPAND)
    root.SetSizer(outer)
    _safe(outer.Layout)
    return {"root": root, "scroll": sp, "content": content}


# ==================== WEBVIEW ====================
def webview(parent, url=""):
    if not _HAS_WEBVIEW:
        w = wx.StaticText(_wxof(parent), label="[webview unavailable]")
        _safe(w.SetMinSize, wx.Size(-1, _scale(200)))
        return _WidgetHandle(w, "WEBVIEW", "webview#%d" % _factory_seq())
    try:
        wv = _wx_html2.WebView.New(_wxof(parent))
        _registry.register("webview", wv)
        # Track status text automatically so webview_get_status always works.
        sb_binder = getattr(_wx_html2, "EVT_WEBVIEW_STATUS_CHANGED", None)

        def _store_status(evt, _wv=wv):
            try:
                _wv._pylua_status = evt.GetString() if hasattr(evt, "GetString") else ""
            except Exception:
                pass
            try:
                evt.Skip()
            except Exception:
                pass

        if sb_binder is not None:
            _safe(wv.Bind, sb_binder, _store_status)
        if url:
            webview_load_url(wv, url)
        _safe(wv.SetMinSize, wx.Size(-1, _scale(200)))
        return _WidgetHandle(wv, "WEBVIEW", "webview#%d" % _factory_seq())
    except Exception:
        return _WidgetHandle(wx.StaticText(_wxof(parent), label="[webview init failed]"), "WEBVIEW", "webview#%d" % _factory_seq())


def webview_load_url(h, url):
    wv = _wxof(h)
    if _is_alive(wv) and hasattr(wv, "LoadURL"):
        _safe(wv.LoadURL, str(url))


def webview_load_html(h, html, base_url=""):
    wv = _wxof(h)
    if _is_alive(wv) and hasattr(wv, "SetPage"):
        _safe(wv.SetPage, str(html), str(base_url))


def webview_run_script(h, script):
    wv = _wxof(h)
    if not _is_alive(wv):
        return
    # RunScript is synchronous and, on wxMSW (IE / WebView2 backends), pumps
    # or waits on the message loop — it deadlocks when no event loop is
    # running (tests, scripts that build the UI before RUN).  Prefer the
    # non-blocking RunScriptAsync whenever the build has it.
    if hasattr(wv, "RunScriptAsync"):
        _safe(wv.RunScriptAsync, str(script))
    elif hasattr(wv, "RunScript"):
        _safe(wv.RunScript, str(script))


def webview_get_url(h):
    wv = _wxof(h)
    if _is_alive(wv) and hasattr(wv, "GetCurrentURL"):
        return _safe(wv.GetCurrentURL) or ""
    return ""

# ==================== EDITOR (Scintilla) ====================
def _editor_alive(e):
    return stc is not None and isinstance(e, stc.StyledTextCtrl) and _is_alive(e)


def editor(parent, text="", theme="dark", face="Consolas", size=12):
    if stc is None:
        return textarea(parent, text)
    e = stc.StyledTextCtrl(_wxof(parent), style=wx.BORDER_NONE)
    _editor_init(e)
    _editor_apply_theme(e, theme, face, size)
    if text:
        _safe(e.SetText, str(text))
    _registry.register("editor", e)
    return _WidgetHandle(e, "EDITOR", "editor#%d" % _factory_seq())


def editor_set_text(h, text):
    e = _wxof(h)
    if _editor_alive(e):
        _safe(e.SetText, str(text))
        _safe(e.Colourise, 0, -1)


def editor_get_text(h):
    e = _wxof(h)
    return _safe(e.GetText) or "" if _editor_alive(e) else ""


def editor_set_theme(h, theme):
    e = _wxof(h)
    if _editor_alive(e):
        face = getattr(e, "_sc_face", "Consolas")
        size = getattr(e, "_sc_size", 12)
        _editor_apply_theme(e, theme, face, size)


def editor_set_font(h, face, size=12):
    e = _wxof(h)
    if _editor_alive(e):
        e._sc_face = str(face)
        e._sc_size = _safe_int(size, 12)
        pal = getattr(e, "_sc_palette", _editor_theme_palette("dark"))
        _editor_apply_theme(e, getattr(e, "_sc_theme_name", "dark"), str(face), _safe_int(size, 12))


def editor_set_fgcolor(h, color_hex):
    e = _wxof(h)
    if not _editor_alive(e):
        return False
    c = _to_wx_color(color_hex)
    if not c:
        return False
    try:
        pal = getattr(e, "_sc_palette", {})
        pal["fg"] = color_hex
        e._sc_palette = pal
        for i in range(_EDITOR_STYLE_COUNT):
            try:
                e.StyleSetForeground(i, c)
            except Exception:
                break
        e.StyleSetForeground(stc.STC_STYLE_DEFAULT, c)
        e.SetCaretForeground(c)
        return True
    except RuntimeError:
        return False


def editor_set_bgcolor(h, color_hex):
    e = _wxof(h)
    if not _editor_alive(e):
        return False
    c = _to_wx_color(color_hex)
    if not c:
        return False
    try:
        pal = getattr(e, "_sc_palette", {})
        pal["bg"] = color_hex
        e._sc_palette = pal
        for i in range(_EDITOR_STYLE_COUNT):
            try:
                e.StyleSetBackground(i, c)
            except Exception:
                break
        e.StyleSetBackground(stc.STC_STYLE_DEFAULT, c)
        e.SetBackgroundColour(c)
        e.SetMarginBackground(0, c)
        return True
    except RuntimeError:
        return False


def editor_add_words(h, words):
    e = _wxof(h)
    if not _editor_alive(e):
        return
    if not hasattr(e, "_sc_extra_words"):
        e._sc_extra_words = set()
    if isinstance(words, str):
        words = words.split()
    e._sc_extra_words.update(str(w) for w in words)
    _rebuild_keywords(e)


def editor_set_keywords(h, keywords):
    e = _wxof(h)
    if not _editor_alive(e):
        return
    e._sc_extra_words = set(str(w) for w in (keywords or []))
    _rebuild_keywords(e)


def editor_get_keywords(h):
    e = _wxof(h)
    if not _editor_alive(e) or not hasattr(e, "_sc_extra_words"):
        return ""
    return " ".join(sorted(e._sc_extra_words))


def _builtin_api_words():
    """All builtin API names visible to the running script (core + extended
    builtins + anything registered in the evaluator's global env), used for
    editor keyword highlighting and autocomplete."""
    words = set()
    try:
        ev = globals().get("_evaluator")
        for env in (getattr(ev, "global_env", None), getattr(ev, "_script_env", None)):
            env_vars = getattr(env, "variables", None)
            if isinstance(env_vars, dict):
                words |= {str(k) for k in env_vars.keys()
                          if str(k).isidentifier() and not str(k).startswith("_")}
    except Exception:
        pass
    try:
        ext = getattr(basic, "EXTENDED_BUILTINS", None)
        if isinstance(ext, dict):
            words |= {str(k) for k in ext.keys()
                      if str(k).isidentifier() and not str(k).startswith("_")}
    except Exception:
        pass
    return words


# PyBASIC language keywords: always styled as keywords (set 0 -> STC_P_WORD).
_BASIC_KEYWORDS = ("SUB FUNCTION END IF THEN ELSEIF ELSE FOR TO STEP IN WHILE DO "
                   "BREAK CONTINUE RETURN CLASS EXTENDS NEW IMPORT AS TRY CATCH "
                   "FINALLY RAISE THROW SWITCH CASE SELECT TRUE FALSE NULL AND OR "
                   "NOT GLOBAL EXIT PASS ENUM")


def _rebuild_keywords(e):
    if not _editor_alive(e):
        return
    try:
        extras = set(getattr(e, "_sc_extra_words", set())) | _builtin_api_words()
        e.SetKeyWords(0, _BASIC_KEYWORDS)
        e.SetKeyWords(1, " ".join(sorted(extras)))
        e.Colourise(0, -1)
    except RuntimeError:
        pass


def editor_show_autocomplete(h):
    e = _wxof(h)
    if not _editor_alive(e):
        return
    try:
        words = sorted(set(_BASIC_KEYWORDS.split()) | getattr(e, "_sc_extra_words", set())
                       | _builtin_api_words())
        pos = e.GetCurrentPos()
        word_start = e.WordStartPosition(pos, True)
        e.AutoCompSetIgnoreCase(True)
        e.AutoCompSetAutoHide(True)
        e.AutoCompSetSeparator(ord(" "))
        e.AutoCompShow(max(0, pos - word_start), " ".join(words))
    except RuntimeError:
        pass


def editor_on_change(h, cb):
    e = _wxof(h)
    if not _editor_alive(e):
        return

    def handler(evt, _e=e, _cb=cb):
        try:
            mod = evt.GetModificationType()
            if mod & (stc.STC_MOD_INSERTTEXT | stc.STC_MOD_DELETETEXT):
                _safe_callback(_cb, _e.GetText())
        except Exception:
            pass
        evt.Skip()

    _safe(e.Bind, stc.EVT_STC_MODIFIED, handler)


def editor_on_cursor(h, cb):
    e = _wxof(h)
    if not _editor_alive(e):
        return

    def handler(evt, _e=e, _cb=cb):
        if _is_alive(_e):
            line = _e.GetCurrentLine() + 1
            col = _e.GetColumn(_e.GetCurrentPos()) + 1
            _safe_callback(_cb, line, col)
        evt.Skip()

    _safe(e.Bind, stc.EVT_STC_UPDATEUI, handler)


def editor_get_cursor(h):
    e = _wxof(h)
    if not _editor_alive(e):
        return (1, 1)
    return (_safe(e.GetCurrentLine) + 1, _safe(e.GetColumn, e.GetCurrentPos()) + 1)


def editor_goto_line(h, line):
    e = _wxof(h)
    if _editor_alive(e):
        _safe(e.GotoLine, _safe_int(line) - 1)


def editor_set_readonly(h, flag=True):
    e = _wxof(h)
    if _editor_alive(e):
        _safe(e.SetReadOnly, bool(flag))


def editor_set_wrap(h, flag=True):
    e = _wxof(h)
    if _editor_alive(e):
        _safe(e.SetWrapMode, stc.STC_WRAP_WORD if flag else stc.STC_WRAP_NONE)


def editor_set_line_numbers(h, flag=True):
    e = _wxof(h)
    if not _editor_alive(e):
        return
    try:
        if flag:
            lw = e.TextWidth(stc.STC_STYLE_LINENUMBER, "99999") + _scale(6)
            e.SetMarginType(0, stc.STC_MARGIN_NUMBER)
            e.SetMarginWidth(0, lw)
        else:
            e.SetMarginWidth(0, 0)
    except RuntimeError:
        pass


def editor_find(h, text, match_case=False):
    e = _wxof(h)
    if not _editor_alive(e):
        return False
    try:
        flags = 0 if match_case else stc.STC_FIND_MATCHCASE
        # STC_FIND_MATCHCASE=4; for case-insensitive pass 0
        flags = 4 if match_case else 0
        pos = _stc_find_pos(e.FindText(0, e.GetLength(), str(text), flags))
        if pos >= 0:
            e.SetSelection(pos, pos + len(str(text)))
            e.ScrollToLine(e.LineFromPosition(pos))
            return True
    except RuntimeError:
        pass
    return False


def editor_select_pos(h, pos, length):
    """Select exactly [pos, pos+length) in an editor and scroll it into view."""
    e = _wxof(h)
    if not _editor_alive(e):
        return False
    try:
        p = _safe_int(pos)
        e.SetSelection(p, p + _safe_int(length))
        e.ScrollToLine(e.LineFromPosition(p))
        return True
    except RuntimeError:
        return False


def editor_replace_selection(h, new_text):
    """Replace the current selection in an editor with new_text."""
    e = _wxof(h)
    if not _editor_alive(e):
        return False
    try:
        e.ReplaceSelection(str(new_text))
        return True
    except RuntimeError:
        return False


def editor_get_sel_range(h):
    """Current selection as [start, end] character offsets."""
    e = _wxof(h)
    s = _safe(e.GetSelection)
    try:
        if isinstance(s, (tuple, list)) and len(s) == 2:
            return [_safe_int(s[0]), _safe_int(s[1])]
    except Exception:
        pass
    return [0, 0]


def editor_replace_all(h, old_text, new_text, match_case=False):
    e = _wxof(h)
    if not _editor_alive(e):
        return 0
    try:
        target = e.GetText()
        if match_case:
            count = target.count(str(old_text))
            e.SetText(target.replace(str(old_text), str(new_text)))
        else:
            import re as _re
            count = len(_re.findall(_re.escape(str(old_text)), target, _re.IGNORECASE))
            e.SetText(_re.sub(_re.escape(str(old_text)), str(new_text), target, flags=_re.IGNORECASE))
        e.Colourise(0, -1)
        return count
    except RuntimeError:
        return 0


def editor_undo(h):
    e = _wxof(h)
    if _editor_alive(e):
        _safe(e.Undo)


def editor_redo(h):
    e = _wxof(h)
    if _editor_alive(e):
        _safe(e.Redo)


def editor_cut(h):
    e = _wxof(h)
    if _editor_alive(e):
        _safe(e.Cut)


def editor_copy(h):
    e = _wxof(h)
    if _editor_alive(e):
        _safe(e.Copy)


def editor_paste(h):
    e = _wxof(h)
    if _editor_alive(e):
        _safe(e.Paste)


def editor_select_all(h):
    e = _wxof(h)
    if _editor_alive(e):
        _safe(e.SelectAll)


def editor_insert_text(h, pos, text):
    e = _wxof(h)
    if _editor_alive(e):
        _safe(e.InsertText, _safe_int(pos), str(text))


def editor_append_text(h, text):
    e = _wxof(h)
    if _editor_alive(e):
        _safe(e.AppendText, str(text))


def editor_clear_all(h):
    e = _wxof(h)
    if _editor_alive(e):
        _safe(e.SetText, "")


def editor_get_line_count(h):
    e = _wxof(h)
    return _safe(e.GetLineCount) or 0 if _editor_alive(e) else 0


def editor_set_zoom(h, zoom):
    e = _wxof(h)
    if _editor_alive(e):
        _safe(e.SetZoom, _safe_int(zoom))


def editor_get_zoom(h):
    e = _wxof(h)
    return _safe(e.GetZoom) or 0 if _editor_alive(e) else 0


def editor_fold_all(h):
    e = _wxof(h)
    if _editor_alive(e):
        try:
            e.FoldAll(stc.STC_FOLDACTION_CONTRACT)
        except Exception:
            pass


def editor_unfold_all(h):
    e = _wxof(h)
    if _editor_alive(e):
        try:
            e.FoldAll(stc.STC_FOLDACTION_EXPAND)
        except Exception:
            pass


# ==================== RICHTEXT ====================
def _rt_alive(rt):
    return _HAS_RICHTEXT and isinstance(rt, _rt.RichTextCtrl) and _is_alive(rt)


def richtext(parent, default_val=""):
    if not _HAS_RICHTEXT:
        return textarea(parent, default_val)
    style = wx.TE_MULTILINE | wx.VSCROLL | wx.HSCROLL | wx.BORDER_SUNKEN
    try:
        style |= _rt.RE_MULTILINE
    except Exception:
        pass
    w = _rt.RichTextCtrl(_wxof(parent), style=style)
    if default_val:
        _safe(w.SetValue, str(default_val))
    _registry.register("richtext", w)
    return w


def richtext_get_text(h):
    rt = _wxof(h)
    if not _is_alive(rt):
        return ""
    return _safe(rt.GetValue) or ""


def richtext_set_text(h, val):
    rt = _wxof(h)
    if _is_alive(rt):
        try:
            rt.Freeze()
            rt.SetValue(str(val))
            rt.Thaw()
        except RuntimeError:
            pass


def richtext_append(h, val):
    rt = _wxof(h)
    if _is_alive(rt):
        _safe(rt.AppendText, str(val))


def richtext_clear(h):
    rt = _wxof(h)
    if _is_alive(rt):
        _safe(rt.Clear)


def richtext_bold(h):
    rt = _wxof(h)
    if _rt_alive(rt):
        _safe(rt.ApplyBoldToSelection)


def richtext_italic(h):
    rt = _wxof(h)
    if _rt_alive(rt):
        _safe(rt.ApplyItalicToSelection)


def richtext_underline(h):
    rt = _wxof(h)
    if _rt_alive(rt):
        _safe(rt.ApplyUnderlineToSelection)


def richtext_font(h, face, size):
    rt = _wxof(h)
    if not _rt_alive(rt):
        return
    try:
        attr = _rt.RichTextAttr()
        attr.SetFontFaceName(str(face))
        attr.SetFontSize(_safe_int(size, 12))
        rt.SetStyle(rt.GetSelectionRange(), attr)
    except Exception:
        pass


def richtext_color(h, fg_color, bg_color=None):
    rt = _wxof(h)
    if not _rt_alive(rt):
        return
    try:
        attr = _rt.RichTextAttr()
        fc = _to_wx_color(fg_color)
        if fc:
            attr.SetTextColour(fc)
        bc = _to_wx_color(bg_color) if bg_color else None
        if bc:
            attr.SetBackgroundColour(bc)
        rt.SetStyle(rt.GetSelectionRange(), attr)
    except Exception:
        pass


def richtext_align(h, align):
    rt = _wxof(h)
    if not _rt_alive(rt):
        return
    try:
        a = str(align).lower()
        mapping = {"left": wx.TEXT_ALIGNMENT_LEFT, "center": wx.TEXT_ALIGNMENT_CENTRE,
                   "centre": wx.TEXT_ALIGNMENT_CENTRE, "right": wx.TEXT_ALIGNMENT_RIGHT,
                   "justify": wx.TEXT_ALIGNMENT_JUSTIFIED}
        attr = _rt.RichTextAttr()
        attr.SetAlignment(mapping.get(a, wx.TEXT_ALIGNMENT_LEFT))
        rt.SetStyle(rt.GetSelectionRange(), attr)
    except Exception:
        pass


def richtext_clear_formatting(h):
    rt = _wxof(h)
    if not _rt_alive(rt):
        return
    try:
        attr = _rt.RichTextAttr()
        attr.SetFontWeight(wx.FONTWEIGHT_NORMAL)
        attr.SetFontStyle(wx.FONTSTYLE_NORMAL)
        attr.SetFontUnderlined(False)
        rt.SetStyle(rt.GetSelectionRange(), attr)
    except Exception:
        pass


def richtext_on_change(h, cb):
    rt = _wxof(h)
    _bind_safe(rt, wx.EVT_TEXT, cb)


def richtext_select_all(h):
    rt = _wxof(h)
    if _is_alive(rt):
        _safe(rt.SelectAll)


def richtext_get_cursor(h):
    rt = _wxof(h)
    if not _is_alive(rt):
        return (1, 1)
    try:
        pos = rt.GetInsertionPoint()
        line = rt.PositionToLine(pos) + 1
        col = pos - rt.GetLineRange(rt.PositionToLine(pos))[0] + 1
        return (line, col)
    except Exception:
        return (1, 1)


def richtext_set_cursor(h, pos):
    rt = _wxof(h)
    if _is_alive(rt):
        _safe(rt.SetInsertionPoint, _safe_int(pos))


# ==================== DATAGRID (wx.grid) ====================
def _grid_alive(g):
    return isinstance(g, _gridmod.Grid) and _is_alive(g)


def datagrid(parent, rows=10, cols=5):
    g = _gridmod.Grid(_wxof(parent))
    _grid_init(g)
    if rows != 10 or cols != 5:
        try:
            nrow, ncol = g.GetNumberRows(), g.GetNumberCols()
            if rows > nrow:
                g.AppendRows(rows - nrow)
            if cols > ncol:
                g.AppendCols(cols - ncol)
        except RuntimeError:
            pass
    _registry.register("datagrid", g)
    return g


def datagrid_get_cell(h, row, col):
    g = _wxof(h)
    if not _grid_alive(g):
        return ""
    try:
        if 0 <= row < g.GetNumberRows() and 0 <= col < g.GetNumberCols():
            return g.GetCellValue(row, col) or ""
    except RuntimeError:
        pass
    return ""


def datagrid_set_cell(h, row, col, value):
    g = _wxof(h)
    if not _grid_alive(g):
        return
    try:
        nr, nc = g.GetNumberRows(), g.GetNumberCols()
        if row >= nr:
            g.AppendRows(row - nr + 1)
        if col >= nc:
            g.AppendCols(col - nc + 1)
        g.SetCellValue(row, col, str(value))
        _recalc_grid(g)
    except RuntimeError:
        pass


def datagrid_append_rows(h, count=1):
    g = _wxof(h)
    if _grid_alive(g):
        _safe(g.AppendRows, _safe_int(count, 1))


def datagrid_append_cols(h, count=1):
    g = _wxof(h)
    if _grid_alive(g):
        _safe(g.AppendCols, _safe_int(count, 1))


def datagrid_set_row_count(h, count):
    g = _wxof(h)
    if not _grid_alive(g):
        return
    try:
        cur = g.GetNumberRows()
        if count > cur:
            g.AppendRows(count - cur)
        elif count < cur:
            g.DeleteRows(count, cur - count)
    except RuntimeError:
        pass


def datagrid_set_col_count(h, count):
    g = _wxof(h)
    if not _grid_alive(g):
        return
    try:
        cur = g.GetNumberCols()
        if count > cur:
            g.AppendCols(count - cur)
        elif count < cur:
            g.DeleteCols(count, cur - count)
    except RuntimeError:
        pass


def datagrid_set_col_label(h, col, label):
    g = _wxof(h)
    if _grid_alive(g):
        _safe(g.SetColLabelValue, _safe_int(col), str(label))


def datagrid_get_col_label(h, col):
    g = _wxof(h)
    return _safe(g.GetColLabelValue, _safe_int(col)) or "" if _grid_alive(g) else ""


def datagrid_set_col_width(h, col, width):
    g = _wxof(h)
    if _grid_alive(g):
        _safe(g.SetColSize, _safe_int(col), _scale(_safe_int(width)))


def datagrid_get_selection(h):
    g = _wxof(h)
    if not _grid_alive(g):
        return None
    try:
        tl = g.GetSelectionBlockTopLeft()
        br = g.GetSelectionBlockBottomRight()
        if tl and br:
            t = tl[0]
            b = br[0]
            return (t.GetRow(), t.GetCol(), b.GetRow(), b.GetCol())
        r = g.GetGridCursorRow()
        c = g.GetGridCursorCol()
        return (r, c, r, c)
    except RuntimeError:
        return None


def datagrid_select_cell(h, row, col):
    g = _wxof(h)
    if _grid_alive(g):
        _safe(g.SetGridCursor, _safe_int(row), _safe_int(col))
        _safe(g.SelectBlock, _safe_int(row), _safe_int(col), _safe_int(row), _safe_int(col))


def datagrid_get_all_data(h):
    g = _wxof(h)
    if not _grid_alive(g):
        return []
    try:
        nr, nc = g.GetNumberRows(), g.GetNumberCols()
        return [[g.GetCellValue(r, c) for c in range(nc)] for r in range(nr)]
    except RuntimeError:
        return []


def datagrid_set_all_data(h, data, has_header=False):
    g = _wxof(h)
    if not _grid_alive(g):
        return
    try:
        data = list(data or [])
        g.ClearGrid()
        nr, nc = g.GetNumberRows(), g.GetNumberCols()
        need_rows = len(data)
        need_cols = max((len(row) for row in data), default=0)
        if need_rows > nr:
            g.AppendRows(need_rows - nr)
        if need_cols > nc:
            g.AppendCols(need_cols - nc)
        if has_header and data:
            labels = data[0]
            for c, lab in enumerate(labels):
                g.SetColLabelValue(c, str(lab))
            data = data[1:]
        for r, row in enumerate(data):
            for c, val in enumerate(row):
                g.SetCellValue(r, c, str(val))
        _recalc_grid(g)
        _grid_autosize(g)
    except RuntimeError:
        pass


def datagrid_load_csv(h, filepath, delimiter=",", has_header=True):
    import csv as _csv
    g = _wxof(h)
    if not _grid_alive(g):
        return -1
    try:
        rows = []
        for enc in ("utf-8", "utf-8-sig"):
            try:
                with open(filepath, "r", encoding=enc, newline="") as f:
                    rows = list(_csv.reader(f, delimiter=delimiter))
                break
            except (UnicodeDecodeError, OSError):
                continue
        if not rows:
            return -1
        g.ClearGrid()
        nc = max((len(r) for r in rows), default=0)
        cur = g.GetNumberCols()
        if nc > cur:
            g.AppendCols(nc - cur)
        if len(rows) > g.GetNumberRows():
            g.AppendRows(len(rows) - g.GetNumberRows())
        start = 0
        if has_header:
            for c, lab in enumerate(rows[0]):
                g.SetColLabelValue(c, str(lab))
            start = 1
        for r, row in enumerate(rows[start:], start=0):
            for c, val in enumerate(row):
                g.SetCellValue(r, c, str(val))
        _recalc_grid(g)
        return len(rows) - start
    except Exception:
        return -1


def datagrid_save_csv(h, filepath, delimiter=",", include_header=True):
    import csv as _csv
    g = _wxof(h)
    if not _grid_alive(g):
        return False
    try:
        with open(filepath, "w", encoding="utf-8", newline="") as f:
            w = _csv.writer(f, delimiter=delimiter)
            if include_header:
                w.writerow([g.GetColLabelValue(c) for c in range(g.GetNumberCols())])
            for r in range(g.GetNumberRows()):
                w.writerow([g.GetCellValue(r, c) for c in range(g.GetNumberCols())])
        return True
    except Exception:
        return False


def datagrid_set_formula(h, row, col, formula):
    g = _wxof(h)
    if not _grid_alive(g):
        return
    if not hasattr(g, "_pylua_formulas"):
        g._pylua_formulas = {}
    g._pylua_formulas[(_safe_int(row), _safe_int(col))] = str(formula)
    _recalc_grid_cell(g, _safe_int(row), _safe_int(col))


def datagrid_get_formula(h, row, col):
    g = _wxof(h)
    if not _grid_alive(g) or not hasattr(g, "_pylua_formulas"):
        return ""
    return g._pylua_formulas.get((_safe_int(row), _safe_int(col)), "")


def datagrid_recalculate(h):
    g = _wxof(h)
    if not _grid_alive(g) or not hasattr(g, "_pylua_formulas"):
        return
    for (r, c) in list(g._pylua_formulas.keys()):
        _recalc_grid_cell(g, r, c)


def _recalc_grid(g):
    if _grid_alive(g) and getattr(g, "_pylua_auto_recalc", True):
        datagrid_recalculate(g)


def _recalc_grid_cell(g, row, col):
    if not _grid_alive(g):
        return
    formulas = getattr(g, "_pylua_formulas", {})
    if (row, col) not in formulas:
        return
    try:
        val = _eval_grid_formula(g, formulas[(row, col)])
        g.SetCellValue(row, col, str(val))
    except Exception:
        pass


def _eval_grid_formula(g, formula):
    """Evaluate a small formula language: SUM(A1:A5), AVG, MIN, MAX, COUNT, +-*/."""
    import re as _re
    f = str(formula).strip()
    if not f.startswith("="):
        return f
    expr = f[1:].strip()

    def cellval(ref):
        m = _re.match(r'([A-Za-z]+)(\d+)', ref)
        if not m:
            return 0.0
        col = _col_letter_to_num(m.group(1))
        row = int(m.group(2)) - 1
        try:
            return float(g.GetCellValue(row, col) or 0)
        except ValueError:
            return 0.0

    m = _re.match(r'(SUM|AVG|AVERAGE|MIN|MAX|COUNT)\(([^)]+)\)', expr, _re.IGNORECASE)
    if m:
        fn = m.group(1).upper()
        rng = m.group(2)
        vals = []
        if ":" in rng:
            a, b = rng.split(":")
            r1, c1 = _cell_ref(a)
            r2, c2 = _cell_ref(b)
            for r in range(min(r1, r2), max(r1, r2) + 1):
                for c in range(min(c1, c2), max(c1, c2) + 1):
                    try:
                        vals.append(float(g.GetCellValue(r, c) or 0))
                    except ValueError:
                        vals.append(0.0)
        else:
            vals = [cellval(rng)]
        if fn == "SUM":
            return sum(vals)
        if fn in ("AVG", "AVERAGE"):
            return sum(vals) / len(vals) if vals else 0
        if fn == "MIN":
            return min(vals) if vals else 0
        if fn == "MAX":
            return max(vals) if vals else 0
        if fn == "COUNT":
            return len(vals)
    # arithmetic: replace cell refs with values
    def repl(mo):
        r1, c1 = _cell_ref(mo.group(0))
        try:
            return str(float(g.GetCellValue(r1, c1) or 0))
        except ValueError:
            return "0"
    expr2 = _re.sub(r'[A-Za-z]+\d+', repl, expr)
    if _re.match(r'^[\d\+\-\*\/\(\)\.\s]+$', expr2):
        try:
            return eval(expr2, {"__builtins__": {}}, {})
        except Exception:
            return expr
    return expr


def _cell_ref(ref):
    import re as _re
    m = _re.match(r'([A-Za-z]+)(\d+)', str(ref))
    if not m:
        return (0, 0)
    return (int(m.group(2)) - 1, _col_letter_to_num(m.group(1)))


def _col_letter_to_num(letters):
    n = 0
    for ch in str(letters).upper():
        n = n * 26 + (ord(ch) - ord('A') + 1)
    return n - 1


def datagrid_on_cell_change(h, cb):
    g = _wxof(h)
    if not _grid_alive(g):
        return

    def handler(evt, _g=g, _cb=cb):
        if _is_alive(_g):
            _safe_callback(_cb, _g, evt.GetRow(), evt.GetCol())
        _recalc_grid(_g)
        evt.Skip()

    _safe(g.Bind, _gridmod.EVT_GRID_CELL_CHANGED, handler)


def datagrid_on_cell_select(h, cb):
    g = _wxof(h)
    if _grid_alive(g):
        _bind_safe(g, _gridmod.EVT_GRID_SELECT_CELL, cb, lambda e: e.GetRow(), lambda e: e.GetCol())


# ==================== ATTACH CODE COMPLETION (idehelper) ====================
def attach_completion(editor_widget, auto_trigger=False, min_chars=2):
    """Attach a lightweight autocomplete engine to an EDITOR.

    This is a self-contained reimplementation of the pylua idehelper: it scans
    the buffer for ``def``/``class``/assignment names and offers them via
    Scintilla's AutoComp popup.  Safe to call on non-stc widgets (no-op).
    """
    if stc is None or not isinstance(_wxof(editor_widget), stc.StyledTextCtrl):
        return None
    e = _wxof(editor_widget)

    if getattr(e, "_completion_bound", False):
        return e
    e._completion_bound = True
    e._completion_min = max(1, _safe_int(min_chars, 2))

    def refresh():
        try:
            import re as _re
            src = e.GetText()
            names = set(_re.findall(r'\b(?:def|class)\s+([A-Za-z_]\w*)', src))
            names |= set(_re.findall(r'\b([A-Za-z_]\w*)\s*=', src))
            e._completion_words = sorted(names)
        except Exception:
            e._completion_words = []

    def show():
        try:
            words = sorted(set(getattr(e, "_completion_words", [])) |
                           getattr(e, "_sc_extra_words", set()))
            if not words:
                return
            pos = e.GetCurrentPos()
            ws = e.WordStartPosition(pos, True)
            e.AutoCompSetIgnoreCase(True)
            e.AutoCompSetAutoHide(True)
            e.AutoCompSetSeparator(ord(" "))
            e.AutoCompShow(max(0, pos - ws), " ".join(words))
        except RuntimeError:
            pass

    e._completion_refresh = refresh
    e._completion_show = show

    def on_char(evt):
        if not auto_trigger:
            evt.Skip()
            return
        try:
            ch = chr(evt.GetKey())
            if e.AutoCompActive():
                evt.Skip()
                return
            if ch == "." or (ch.isalnum() or ch == "_"):
                pos = e.GetCurrentPos()
                ws = e.WordStartPosition(pos, True)
                if pos - ws >= e._completion_min or ch == ".":
                    refresh()
                    wx.CallAfter(show)
        except Exception:
            pass
        evt.Skip()

    _safe(e.Bind, stc.EVT_STC_CHARADDED, on_char)
    refresh()
    return e


def complete(editor_widget):
    """Trigger the completion popup manually."""
    e = _wxof(editor_widget)
    if isinstance(e, stc.StyledTextCtrl) if stc else False:
        fn = getattr(e, "_completion_refresh", None)
        if fn:
            fn()
        fn = getattr(e, "_completion_show", None)
        if fn:
            fn()

# ==================== EXPOSED "gui" MODULE ====================
# ==================== GAP COVERAGE: WINDOW STATE ====================
# Imperative window helpers matching the pylua_gui.py surface.  Every helper
# accepts a window id string, a handle, or a raw wx top-level window.
def _win_wx(w):
    """Resolve a window argument (id / handle / raw wx) to the wx widget."""
    wid = _resolve_id(w)
    h = _windows.get(wid)
    if h is not None:
        return h._tk
    return _wxof(w)


def window_minimize(w):
    t = _win_wx(w)
    if _is_alive(t):
        _safe(t.Iconize, True)


def window_maximize(w):
    t = _win_wx(w)
    if _is_alive(t):
        _safe(t.Maximize, True)


def window_restore(w):
    t = _win_wx(w)
    if _is_alive(t):
        _safe(t.Iconize, False)
        _safe(t.Maximize, False)
        _safe(t.Show)
        _safe(t.Raise)


def window_is_maximized(w):
    t = _win_wx(w)
    return bool(_safe(t.IsMaximized)) if _is_alive(t) else False


def window_is_minimized(w):
    t = _win_wx(w)
    return bool(_safe(t.IsIconized)) if _is_alive(t) else False


def window_fullscreen(w, on=True):
    t = _win_wx(w)
    if _is_alive(t):
        _safe(t.ShowFullScreen, bool(on))


def window_is_fullscreen(w):
    t = _win_wx(w)
    return bool(_safe(t.IsFullScreen)) if _is_alive(t) else False


def window_always_on_top(w, on=True):
    t = _win_wx(w)
    if not _is_alive(t):
        return
    try:
        style = t.GetWindowStyleFlag()
        t.SetWindowStyleFlag(style | wx.STAY_ON_TOP if on else style & ~wx.STAY_ON_TOP)
    except RuntimeError:
        pass


def window_is_always_on_top(w):
    t = _win_wx(w)
    if not _is_alive(t):
        return False
    try:
        return bool(t.GetWindowStyleFlag() & wx.STAY_ON_TOP)
    except RuntimeError:
        return False


def window_icon(w, path):
    t = _win_wx(w)
    if not _is_alive(t):
        return
    try:
        icon = wx.Icon(str(path))
        if icon.IsOk():
            t.SetIcon(icon)
    except Exception:
        _log.warning("window_icon: failed to load %s", path)


def window_set_icon(w, path):
    window_icon(w, path)


def window_raise(w):
    t = _win_wx(w)
    if _is_alive(t):
        _safe(t.Raise)


def window_lower(w):
    t = _win_wx(w)
    if _is_alive(t):
        _safe(t.Lower)


def window_focus(w):
    t = _win_wx(w)
    if _is_alive(t):
        _safe(t.Raise)
        _safe(t.SetFocus)


def window_request_user_attention(w):
    t = _win_wx(w)
    if not _is_alive(t):
        return
    # wxGTK aborts (C-level) when there is no window manager, e.g. headless
    # Xvfb.  The opt-out below lets headless test harnesses disable the call;
    # on real desktops (MSW/GTK with a WM) it runs normally.
    if os.environ.get("PYLUA_NO_USER_ATTENTION"):
        return
    _safe(t.RequestUserAttention)


def window_center(w):
    t = _win_wx(w)
    if _is_alive(t):
        _safe(t.Centre)


def window_fit(w):
    t = _win_wx(w)
    if _is_alive(t):
        _safe(t.Fit)


def window_get_size(w):
    t = _win_wx(w)
    if not _is_alive(t):
        return (0, 0)
    s = _safe(t.GetSize)
    return (s.width, s.height) if s else (0, 0)


def window_get_position(w):
    t = _win_wx(w)
    if not _is_alive(t):
        return (0, 0)
    p = _safe(t.GetPosition)
    return (p.x, p.y) if p else (0, 0)


def window_client_size(w):
    t = _win_wx(w)
    if not _is_alive(t):
        return (0, 0)
    s = _safe(t.GetClientSize)
    return (s.width, s.height) if s else (0, 0)


def window_min_size(w, width, height):
    t = _win_wx(w)
    if _is_alive(t):
        _safe(t.SetSizeHints, wx.Size(_scale(_safe_int(width)), _scale(_safe_int(height))))


def window_is_open(w):
    t = _win_wx(w)
    if not _is_alive(t):
        return False
    try:
        h = _windows.get(_resolve_id(w))
        if h is not None and h._props.get("_CLOSED"):
            return False
    except (RuntimeError, Exception):
        pass
    return True


def window_is_visible(w):
    t = _win_wx(w)
    return bool(_safe(t.IsShown)) if _is_alive(t) else False


def window_is_resizable(w):
    t = _win_wx(w)
    if not _is_alive(t):
        return False
    try:
        return bool(t.GetWindowStyleFlag() & wx.RESIZE_BORDER)
    except RuntimeError:
        return False


def window_title(w, title=None):
    t = _win_wx(w)
    if not _is_alive(t):
        return ""
    if title is not None:
        _safe(t.SetTitle, str(title))
        return str(title)
    return _safe(t.GetTitle) or ""


def window_close(w):
    t = _win_wx(w)
    if _is_alive(t):
        _safe(t.Close)
    try:
        h = _windows.get(_resolve_id(w))
        if h is not None:
            h._props["_CLOSED"] = True
    except (RuntimeError, Exception):
        pass
    _note_destroy(t)


def window_on_close(w, cb):
    _bind_safe(_win_wx(w), wx.EVT_CLOSE, cb)


def window_on_close_veto(w, cb):
    """cb runs on close attempt; returning False vetoes the close."""
    t = _win_wx(w)
    if not (_is_alive(t) and callable(cb)):
        return

    def handler(evt, _cb=cb):
        try:
            ok = _cb()
        except Exception as e:
            _log.exception("window_on_close_veto callback: %s", e)
            ok = False
        if ok is False:
            _safe(evt.Veto)
        else:
            _safe(evt.Skip)

    _safe(t.Bind, wx.EVT_CLOSE, handler)


def window_on_activate(w, cb):
    _bind_safe(_win_wx(w), wx.EVT_ACTIVATE, cb, lambda e: bool(e.GetActive()))


def window_on_move(w, cb):
    _bind_safe(_win_wx(w), wx.EVT_MOVE, cb,
               lambda e: e.GetPosition().x, lambda e: e.GetPosition().y)


def window_on_key(w, cb):
    _bind_safe(_win_wx(w), wx.EVT_CHAR_HOOK, cb, lambda e: _key_name(e))


def window_on_resize(w, cb):
    _bind_safe(_win_wx(w), wx.EVT_SIZE, cb,
               lambda e: e.GetSize().width, lambda e: e.GetSize().height)


# ==================== GAP COVERAGE: SYSTEM UTILITIES ====================
def clipboard_set_text(text):
    try:
        if wx.TheClipboard.Open():
            try:
                wx.TheClipboard.SetData(wx.TextDataObject(str(text)))
            finally:
                wx.TheClipboard.Close()
    except Exception:
        pass


def clipboard_get_text():
    try:
        if wx.TheClipboard.Open():
            try:
                tdo = wx.TextDataObject()
                if wx.TheClipboard.GetData(tdo):
                    return tdo.GetText() or ""
            finally:
                wx.TheClipboard.Close()
    except Exception:
        pass
    return ""


def clipboard_clear():
    try:
        if wx.TheClipboard.Open():
            try:
                wx.TheClipboard.Clear()
            finally:
                wx.TheClipboard.Close()
    except Exception:
        pass


def bell():
    try:
        wx.Bell()
    except Exception:
        pass


_busy_cursor_obj = None


def busy_cursor(on=True):
    global _busy_cursor_obj
    try:
        if on:
            if _busy_cursor_obj is None:
                _busy_cursor_obj = wx.BusyCursor()
        else:
            _busy_cursor_obj = None  # dropping the reference ends the busy state
    except Exception:
        _busy_cursor_obj = None


def screen_size():
    try:
        s = wx.GetDisplaySize()
        return (s.width, s.height)
    except Exception:
        return (0, 0)


def screen_work_area():
    try:
        x, y, w, h = wx.ClientDisplayRect()
        return (x, y, w, h)
    except Exception:
        return (0, 0, 0, 0)


def cursor_position():
    try:
        p = wx.GetMousePosition()
        return (p.x, p.y)
    except Exception:
        return (0, 0)


def cursor_set(x, y):
    try:
        top = _safe_parent()
        if top is None and _main_window is not None:
            top = _main_window._tk
        if top is not None:
            origin = top.ClientToScreen(wx.Point(0, 0))
            top.WarpPointer(_safe_int(x) - origin.x, _safe_int(y) - origin.y)
    except Exception:
        pass


def notify(title, text="", timeout=5):
    # A failed GTK notification can leave modal dialogs broken afterwards, so
    # skip entirely in headless harnesses; on desktops it shows normally.
    if os.environ.get("PYLUA_HEADLESS"):
        return
    try:
        n = _adv.NotificationMessage(str(title), str(text))
        n.Show(_safe_int(timeout, 5))
    except Exception:
        info(str(title), str(text))


def toast(title, text="", timeout=5):
    notify(title, text, timeout)


def openfiles(title="Open", filter_str="All files|*.*"):
    """Multi-select file open dialog; returns a list of paths."""
    if os.environ.get("PYLUA_HEADLESS"):
        return []
    try:
        dlg = wx.FileDialog(_safe_parent(), message=str(title),
                            wildcard=str(filter_str),
                            style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST | wx.FD_MULTIPLE)
        try:
            if dlg.ShowModal() == wx.ID_OK:
                return list(dlg.GetPaths())
        finally:
            dlg.Destroy()
    except Exception:
        pass
    return []


_MSGBOX_ICONS = {"info": wx.ICON_INFORMATION, "warning": wx.ICON_WARNING,
                 "error": wx.ICON_ERROR, "question": wx.ICON_QUESTION}


def message_custom(title, text, buttons=None, icon="info"):
    """Message box with custom buttons; returns the index of the pressed button."""
    if not buttons:
        buttons = ["OK"]
    try:
        dlg = wx.Dialog(_safe_parent(), title=str(title))
        vbox = wx.BoxSizer(wx.VERTICAL)
        st = wx.StaticText(dlg, label=str(text))
        st.Wrap(_scale(360))
        vbox.Add(st, 0, wx.ALL, _scale(12))
        row = wx.BoxSizer(wx.HORIZONTAL)
        row.AddStretchSpacer(1)
        ids = []
        for label in buttons:
            b = wx.Button(dlg, label=str(label))
            ids.append(b.GetId())
            row.Add(b, 0, wx.ALL, _scale(6))
        vbox.Add(row, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, _scale(6))
        dlg.SetSizer(vbox)
        dlg.Fit()
        chosen = -1
        result = dlg.ShowModal()
        for i, bid in enumerate(ids):
            if result == bid:
                chosen = i
                break
        dlg.Destroy()
        return chosen
    except Exception:
        return -1


_APP_INFO = {"name": "PyBASIC GUI", "version": "1.0", "copyright": "",
             "description": "", "developer": ""}


def app_set_info(name=None, version=None, copyright=None, description=None,
                 developer=None, **kw):
    for key, val in (("name", name), ("version", version),
                     ("copyright", copyright), ("description", description),
                     ("developer", developer)):
        if val is not None:
            _APP_INFO[key] = str(val)
    for key, val in kw.items():
        _APP_INFO[str(key)] = str(val)


def app_get_info():
    return dict(_APP_INFO)


def app_about():
    try:
        ai = _adv.AboutDialogInfo()
        ai.SetName(_APP_INFO.get("name", "PyBASIC GUI"))
        ai.SetVersion(_APP_INFO.get("version", "1.0"))
        if _APP_INFO.get("copyright"):
            ai.SetCopyright(_APP_INFO["copyright"])
        if _APP_INFO.get("description"):
            ai.SetDescription(_APP_INFO["description"])
        if _APP_INFO.get("developer"):
            ai.AddDeveloper(_APP_INFO["developer"])
        _adv.AboutBox(ai)
    except Exception:
        info("About " + _APP_INFO.get("name", "PyBASIC GUI"),
             "%s v%s" % (_APP_INFO.get("name", ""), _APP_INFO.get("version", "")))


def dialog_fit(h):
    d = _wxof(h)
    if _is_alive(d):
        _safe(d.Fit)
        _safe(d.Layout)


def set_log_level(level):
    names = {"debug": logging.DEBUG, "info": logging.INFO, "warning": logging.WARNING,
             "error": logging.ERROR, "critical": logging.CRITICAL}
    if isinstance(level, str):
        level = names.get(level.lower(), logging.INFO)
    try:
        _log.setLevel(level)
    except Exception:
        pass


def log_debug(msg, *args):
    _log.debug(msg, *args) if args else _log.debug(msg)


def log_info(msg, *args):
    _log.info(msg, *args) if args else _log.info(msg)


def log_warning(msg, *args):
    _log.warning(msg, *args) if args else _log.warning(msg)


def log_error(msg, *args):
    _log.error(msg, *args) if args else _log.error(msg)


def mainloop():
    _RUN()


def quit():
    app = _wx_app or wx.GetApp()
    if app is not None:
        try:
            app.ExitMainLoop()
        except RuntimeError:
            pass


# Generic low-level bind wrappers (bind_event already covers the event map).
def bind(w, event_name, cb):
    return bind_event(w, event_name, cb)


def bind_mouse_wheel(w, cb):
    return bind_event(w, "mouse_wheel", cb)


def bind_right_click(w, cb):
    return bind_event(w, "right_click", cb)


def bind_middle_click(w, cb):
    return bind_event(w, "middle_click", cb)


def bind_motion(w, cb):
    return bind_event(w, "motion", cb)


def bind_enter(w, cb):
    return bind_event(w, "enter_window", cb)


def bind_leave(w, cb):
    return bind_event(w, "leave_window", cb)


def bind_timer(delay_ms, fn, one_shot=False):
    """Repeating (or one-shot) timer callback; returns the timer handle."""
    if not (_wx_app and callable(fn)):
        return None
    try:
        t = wx.Timer(_wx_app)
        _wx_app.Bind(wx.EVT_TIMER, lambda e: _safe_callback(fn), t)
        t.Start(_safe_int(delay_ms, 100), bool(one_shot))
        return t
    except RuntimeError:
        return None


# ==================== GAP COVERAGE: EDITOR DEEP FEATURES ====================
_EDITOR_MARKER_BOOKMARK = 1
_EDITOR_MARKER_BREAKPOINT = 2


def _editor_define_marker(e, num, symbol, fg="#2c3e50", bg="#f1c40f"):
    if getattr(e, "_pylua_markers", None) != e.GetId():
        try:
            e.MarkerDefine(_EDITOR_MARKER_BOOKMARK, stc.STC_MARK_BOOKMARK,
                           wx.Colour(0, 0, 0), wx.Colour(241, 196, 15))
            e.MarkerDefine(_EDITOR_MARKER_BREAKPOINT, stc.STC_MARK_CIRCLE,
                           wx.Colour(255, 255, 255), wx.Colour(231, 76, 60))
            e.SetMarginWidth(1, 16)
            e.SetMarginSensitive(1, True)
            e._pylua_markers = e.GetId()
        except Exception:
            pass


def editor_get_selected_text(h):
    e = _wxof(h)
    if not _editor_alive(e):
        return ""
    return _safe(e.GetSelectedText) or ""


def editor_get_selection(h):
    e = _wxof(h)
    if not _editor_alive(e):
        return (-1, -1)
    try:
        return (e.GetSelectionStart(), e.GetSelectionEnd())
    except RuntimeError:
        return (-1, -1)


def editor_set_selection(h, start, end):
    e = _wxof(h)
    if _editor_alive(e):
        _safe(e.SetSelection, _safe_int(start), _safe_int(end))


def editor_get_selected_or_word(h):
    """Return the selected text, or the word at the cursor if nothing selected."""
    e = _wxof(h)
    if not _editor_alive(e):
        return ""
    try:
        sel = e.GetSelectedText()
        if sel:
            return sel
        pos = e.GetCurrentPos()
        ws = e.WordStartPosition(pos, True)
        we = e.WordEndPosition(pos, True)
        return e.GetTextRange(ws, we) if we > ws else ""
    except RuntimeError:
        return ""


def editor_select_all_text(h):
    editor_select_all(h)


def editor_delete(h):
    """Delete the selection if any, else the character after the cursor."""
    e = _wxof(h)
    if not _editor_alive(e):
        return
    try:
        if e.GetSelectionStart() != e.GetSelectionEnd():
            _safe(e.DeleteSelection) if hasattr(e, "DeleteSelection") else _safe(e.Clear)
        else:
            _safe(e.DeleteForward) if hasattr(e, "DeleteForward") else None
            if not hasattr(e, "DeleteForward"):
                pos = e.GetCurrentPos()
                e.SetTargetStart(pos)
                e.SetTargetEnd(pos + 1)
                e.ReplaceTarget("")
    except RuntimeError:
        pass


def editor_indent(h, width=4):
    e = _wxof(h)
    if not _editor_alive(e):
        return
    try:
        first = e.LineFromPosition(e.GetSelectionStart())
        last = e.LineFromPosition(e.GetSelectionEnd())
        pad = " " * max(1, _safe_int(width, 4))
        e.BeginUndoAction()
        for ln in range(first, last + 1):
            _safe(e.InsertText, e.PositionFromLine(ln), pad)
        e.EndUndoAction()
    except RuntimeError:
        pass


def editor_unindent(h, width=4):
    e = _wxof(h)
    if not _editor_alive(e):
        return
    try:
        first = e.LineFromPosition(e.GetSelectionStart())
        last = e.LineFromPosition(e.GetSelectionEnd())
        e.BeginUndoAction()
        for ln in range(first, last + 1):
            start = e.PositionFromLine(ln)
            text = e.GetLine(ln)
            lead = len(text) - len(text.lstrip(" "))
            n = min(lead, max(1, _safe_int(width, 4)))
            if n:
                e.SetTargetStart(start)
                e.SetTargetEnd(start + n)
                e.ReplaceTarget("")
        e.EndUndoAction()
    except RuntimeError:
        pass


def _editor_selection_or_word_range(e):
    """(start, end) of selection, or of the word at the cursor."""
    if e.GetSelectionStart() != e.GetSelectionEnd():
        return (e.GetSelectionStart(), e.GetSelectionEnd())
    pos = e.GetCurrentPos()
    ws = e.WordStartPosition(pos, True)
    we = e.WordEndPosition(pos, True)
    return (ws, we) if we > ws else (pos, pos)


def editor_to_upper(h):
    e = _wxof(h)
    if not _editor_alive(e):
        return
    try:
        s, t = _editor_selection_or_word_range(e)
        if t > s:
            e.SetTargetStart(s)
            e.SetTargetEnd(t)
            e.ReplaceTarget(e.GetTextRange(s, t).upper())
    except RuntimeError:
        pass


def editor_to_lower(h):
    e = _wxof(h)
    if not _editor_alive(e):
        return
    try:
        s, t = _editor_selection_or_word_range(e)
        if t > s:
            e.SetTargetStart(s)
            e.SetTargetEnd(t)
            e.ReplaceTarget(e.GetTextRange(s, t).lower())
    except RuntimeError:
        pass


def editor_duplicate_line(h):
    e = _wxof(h)
    if not _editor_alive(e):
        return
    try:
        line = e.GetCurrentLine()
        text = e.GetLine(line)
        if not text.endswith("\n"):
            text += "\n"
        end = e.PositionFromLine(line + 1) if line + 1 < e.GetLineCount() else e.GetTextLength()
        _safe(e.InsertText, end, text)
        _safe(e.GotoLine, line + 1)
    except RuntimeError:
        pass


def editor_delete_line(h):
    e = _wxof(h)
    if not _editor_alive(e):
        return
    try:
        line = e.GetCurrentLine()
        start = e.PositionFromLine(line)
        end = e.PositionFromLine(line + 1) if line + 1 < e.GetLineCount() else e.GetTextLength()
        e.SetTargetStart(start)
        e.SetTargetEnd(end)
        e.ReplaceTarget("")
    except RuntimeError:
        pass


def editor_move_line_up(h):
    e = _wxof(h)
    if not _editor_alive(e):
        return
    try:
        line = e.GetCurrentLine()
        if line <= 0:
            return
        prev_start = e.PositionFromLine(line - 1)
        cur_end = e.PositionFromLine(line + 1) if line + 1 < e.GetLineCount() else e.GetTextLength()
        cur = e.GetLine(line)
        if not cur.endswith("\n"):
            cur += "\n"
        prev = e.GetLine(line - 1)
        e.BeginUndoAction()
        e.SetTargetStart(prev_start)
        e.SetTargetEnd(cur_end)
        e.ReplaceTarget(cur + prev)
        e.EndUndoAction()
        e.GotoLine(line - 1)
    except RuntimeError:
        pass


def editor_move_line_down(h):
    e = _wxof(h)
    if not _editor_alive(e):
        return
    try:
        line = e.GetCurrentLine()
        if line + 1 >= e.GetLineCount():
            return
        cur_start = e.PositionFromLine(line)
        nxt_end = e.PositionFromLine(line + 2) if line + 2 < e.GetLineCount() else e.GetTextLength()
        cur = e.GetLine(line)
        nxt = e.GetLine(line + 1)
        if not cur.endswith("\n"):
            cur += "\n"
        if not nxt.endswith("\n") and line + 2 < e.GetLineCount():
            nxt += "\n"
        e.BeginUndoAction()
        e.SetTargetStart(cur_start)
        e.SetTargetEnd(nxt_end)
        e.ReplaceTarget(nxt + cur)
        e.EndUndoAction()
        e.GotoLine(line + 1)
    except RuntimeError:
        pass


def editor_set_tab_width(h, n):
    e = _wxof(h)
    if _editor_alive(e):
        _safe(e.SetTabWidth, max(1, _safe_int(n, 4)))


def editor_set_use_tabs(h, flag=True):
    e = _wxof(h)
    if _editor_alive(e):
        _safe(e.SetUseTabs, bool(flag))


def editor_get_first_visible_line(h):
    e = _wxof(h)
    return _safe(e.GetFirstVisibleLine) if _editor_alive(e) else 0


def editor_scroll_to_line(h, line):
    e = _wxof(h)
    if _editor_alive(e):
        _safe(e.ScrollToLine, max(0, _safe_int(line)))


def editor_get_line(h, line):
    e = _wxof(h)
    if not _editor_alive(e):
        return ""
    try:
        return e.GetLine(_safe_int(line)).rstrip("\r\n")
    except RuntimeError:
        return ""


def editor_set_modified(h, flag=True):
    e = _wxof(h)
    if not _editor_alive(e):
        return
    try:
        if hasattr(e, "SetModify"):
            _safe(e.SetModify, bool(flag))
        elif hasattr(e, "SendMsg"):
            # SCI_SETMODIFY = 2331
            _safe(e.SendMsg, 2331, 1 if flag else 0, 0)
    except RuntimeError:
        pass


def editor_get_modified(h):
    e = _wxof(h)
    return bool(_safe(e.GetModify)) if _editor_alive(e) else False


def editor_can_undo(h):
    e = _wxof(h)
    return bool(_safe(e.CanUndo)) if _editor_alive(e) else False


def editor_can_redo(h):
    e = _wxof(h)
    return bool(_safe(e.CanRedo)) if _editor_alive(e) else False


def editor_count_matches(h, text, match_case=False):
    e = _wxof(h)
    if not _editor_alive(e) or not text:
        return 0
    try:
        flags = stc.STC_FIND_MATCHCASE if match_case else 0
        count = 0
        pos = 0
        needle = str(text)
        length = e.GetLength()
        while pos <= length:
            hit = _stc_find_pos(e.FindText(pos, length, needle, flags))
            if hit < 0:
                break
            count += 1
            pos = hit + max(1, len(needle))
        return count
    except RuntimeError:
        return 0


def _stc_find_pos(hit):
    """Normalise StyledTextCtrl.FindText: int on older wxPython, (pos, end)
    tuple on wxPython 4.4+."""
    if isinstance(hit, tuple):
        return hit[0] if hit else -1
    return hit


_EOL_MODES = {"crlf": getattr(stc, "STC_EOL_CRLF", 2), "cr": getattr(stc, "STC_EOL_CR", 1), "lf": getattr(stc, "STC_EOL_LF", 0)}


def editor_set_eol_mode(h, mode):
    e = _wxof(h)
    if not _editor_alive(e):
        return
    val = _EOL_MODES.get(str(mode).lower(), mode if isinstance(mode, int) else None)
    if val is not None:
        _safe(e.SetEOLMode, val)


def editor_convert_eols(h, mode):
    e = _wxof(h)
    if not _editor_alive(e):
        return
    val = _EOL_MODES.get(str(mode).lower(), mode if isinstance(mode, int) else None)
    if val is not None:
        _safe(e.ConvertEOLs, val)


_EDITOR_LEXERS = {
    "python": stc.STC_LEX_PYTHON if stc else 3,
    "py": stc.STC_LEX_PYTHON if stc else 3,
    "cpp": stc.STC_LEX_CPP if stc else 4,
    "c": stc.STC_LEX_CPP if stc else 4,
    "html": stc.STC_LEX_HTML if stc else 5,
    "xml": stc.STC_LEX_XML if stc else 6,
    "sql": stc.STC_LEX_SQL if stc else 20,
    "none": stc.STC_LEX_NULL if stc else 1,
    "": stc.STC_LEX_NULL if stc else 1,
}


def editor_set_language(h, lang):
    e = _wxof(h)
    if not _editor_alive(e):
        return
    try:
        val = _EDITOR_LEXERS.get(str(lang).lower())
        if val is None:
            _log.warning("editor_set_language: unknown language %r", lang)
            return
        e.SetLexer(val)
        e.Colourise(0, -1)
    except RuntimeError:
        pass


def editor_set_bookmark(h, line=-1):
    e = _wxof(h)
    if not _editor_alive(e):
        return
    _editor_define_marker(e, _EDITOR_MARKER_BOOKMARK, stc.STC_MARK_BOOKMARK)
    ln = e.GetCurrentLine() if _safe_int(line, -1) < 0 else _safe_int(line)
    _safe(e.MarkerAdd, ln, _EDITOR_MARKER_BOOKMARK)


def editor_clear_bookmarks(h):
    e = _wxof(h)
    if _editor_alive(e):
        _safe(e.MarkerDeleteAll, _EDITOR_MARKER_BOOKMARK)


def editor_set_breakpoint(h, line=-1):
    e = _wxof(h)
    if not _editor_alive(e):
        return
    _editor_define_marker(e, _EDITOR_MARKER_BREAKPOINT, stc.STC_MARK_CIRCLE)
    ln = e.GetCurrentLine() if _safe_int(line, -1) < 0 else _safe_int(line)
    _safe(e.MarkerAdd, ln, _EDITOR_MARKER_BREAKPOINT)


def editor_clear_breakpoints(h):
    e = _wxof(h)
    if _editor_alive(e):
        _safe(e.MarkerDeleteAll, _EDITOR_MARKER_BREAKPOINT)


def editor_toggle_fold(h, line=None):
    e = _wxof(h)
    if not _editor_alive(e):
        return
    try:
        ln = e.GetCurrentLine() if line is None else _safe_int(line)
        _safe(e.ToggleFold, ln)
    except RuntimeError:
        pass


def editor_set_autocomplete(h, words):
    editor_add_words(h, list(words) if words else [])


def editor_reset_colors(h):
    e = _wxof(h)
    if not _editor_alive(e):
        return
    try:
        pal = _editor_theme_palette(getattr(e, "_sc_theme_name", "dark"))
        e.StyleSetForeground(stc.STC_STYLE_DEFAULT, _to_wx_color(pal["fg"]))
        e.StyleSetBackground(stc.STC_STYLE_DEFAULT, _to_wx_color(pal["bg"]))
        e.StyleClearAll()
        _editor_apply_theme(e, getattr(e, "_sc_theme_name", "dark"))
    except Exception:
        pass


# ==================== GAP COVERAGE: IMAGE TRANSFORMS ====================
def _image_get(h):
    """Return (widget, wx.Image) of an IMAGE widget, or (None, None)."""
    w = _wxof(h)
    if not _is_alive(w):
        return (None, None)
    bmp = _safe(w.GetBitmap)
    if not (bmp and bmp.IsOk()):
        return (None, None)
    try:
        return (w, bmp.ConvertToImage())
    except RuntimeError:
        return (None, None)


def _image_set(w, img):
    if w is None or img is None or not img.IsOk() or not _is_alive(w):
        return
    try:
        w.SetBitmap(wx.Bitmap(img))
    except RuntimeError:
        pass


def image_rotate(h, degrees):
    w, img = _image_get(h)
    if img is None:
        return
    try:
        deg = _safe_int(degrees) % 360
        if deg == 90:
            img = img.Rotate90(clockwise=True)
        elif deg == 180:
            img = img.Rotate180()
        elif deg == 270:
            img = img.Rotate90(clockwise=False)
        elif deg:
            import math as _math
            rad = _math.radians(deg)
            img = img.Rotate(rad, wx.Point(img.GetWidth() // 2, img.GetHeight() // 2),
                             interpolating=True)
        _image_set(w, img)
    except RuntimeError:
        pass


def image_flip_horizontal(h):
    w, img = _image_get(h)
    if img is not None:
        _image_set(w, img.Mirror(True))


def image_flip_vertical(h):
    w, img = _image_get(h)
    if img is not None:
        _image_set(w, img.Mirror(False))


def image_save(h, path):
    w, img = _image_get(h)
    if img is not None:
        try:
            if not img.SaveFile(str(path)):
                _log.warning("image_save: failed to save %s", path)
        except Exception:
            _log.warning("image_save: failed to save %s", path)


def image_set_opacity(h, alpha):
    w, img = _image_get(h)
    if img is None:
        return
    try:
        a = max(0, min(255, int(float(alpha) * 255)))
        if not img.HasAlpha():
            img.InitAlpha()
        buf = bytearray(img.GetAlphaBuffer())
        for i in range(len(buf)):
            buf[i] = a
        img.SetAlphaBuffer(bytes(buf))
        _image_set(w, img)
    except (RuntimeError, ValueError):
        pass


def image_scale_to_width(h, width):
    w, img = _image_get(h)
    if img is None or img.GetWidth() <= 0:
        return
    try:
        new_w = max(1, _safe_int(width))
        new_h = max(1, int(img.GetHeight() * new_w / img.GetWidth()))
        _image_set(w, img.Scale(new_w, new_h, wx.IMAGE_QUALITY_HIGH))
    except RuntimeError:
        pass


def image_scale_to_height(h, height):
    w, img = _image_get(h)
    if img is None or img.GetHeight() <= 0:
        return
    try:
        new_h = max(1, _safe_int(height))
        new_w = max(1, int(img.GetWidth() * new_h / img.GetHeight()))
        _image_set(w, img.Scale(new_w, new_h, wx.IMAGE_QUALITY_HIGH))
    except RuntimeError:
        pass


def image_fit(h):
    """Scale the bitmap to fit the widget's current client size (keep ratio)."""
    w, img = _image_get(h)
    if img is None or img.GetWidth() <= 0 or img.GetHeight() <= 0:
        return
    try:
        cw, ch = w.GetClientSize().width, w.GetClientSize().height
        if cw <= 0 or ch <= 0:
            return
        ratio = min(cw / img.GetWidth(), ch / img.GetHeight())
        _image_set(w, img.Scale(max(1, int(img.GetWidth() * ratio)),
                                max(1, int(img.GetHeight() * ratio)),
                                wx.IMAGE_QUALITY_HIGH))
    except RuntimeError:
        pass


def image_clear(h):
    w = _wxof(h)
    if _is_alive(w):
        try:
            w.SetBitmap(wx.NullBitmap)
        except RuntimeError:
            pass


# ==================== GAP COVERAGE: CANVAS EXTRAS ====================
def _CANVAS_POLYGON(canvas_id, points, fill=None, outline="#d4d4d4"):
    if not _canvas_alive(canvas_id):
        return
    cv = _widgets[canvas_id]._tk
    oc = _to_wx_color(outline) or wx.Colour(0, 0, 0)
    fc = _to_wx_color(fill)
    lw = int(getattr(cv, "_line_width", 2))
    pts = [(int(x), int(y)) for x, y in points]

    def draw(dc, p=pts, o=oc, f=fc, wpx=lw):
        dc.SetPen(wx.Pen(o, wpx))
        dc.SetBrush(wx.Brush(f) if f else wx.TRANSPARENT_BRUSH)
        dc.DrawPolygon([wx.Point(px, py) for px, py in p])

    cv._cmds.append(draw)
    _safe(cv.Refresh)


def _CANVAS_CLEAR_RECT(canvas_id, x, y, w_, h_):
    if not _canvas_alive(canvas_id):
        return
    cv = _widgets[canvas_id]._tk
    bg = getattr(cv, "_bg", wx.Colour(255, 255, 255))

    def draw(dc, a=int(x), b=int(y), c=int(w_), d=int(h_), col=bg):
        dc.SetPen(wx.TRANSPARENT_PEN)
        dc.SetBrush(wx.Brush(col))
        dc.DrawRectangle(a, b, c, d)

    cv._cmds.append(draw)
    _safe(cv.Refresh)


def canvas_polygon(h, points, fill=None, outline="#000000"):
    cid = _canvas_id_of(h)
    _CANVAS_POLYGON(cid, points, fill=fill, outline=outline)


def canvas_clear_rect(h, x, y, w_, h_):
    cid = _canvas_id_of(h)
    _CANVAS_CLEAR_RECT(cid, x, y, w_, h_)


def canvas_line_width(h, width):
    """Set the default pen width used by subsequent canvas draw calls."""
    w = _wxof(h)
    if hasattr(w, "_cmds") and _is_alive(w):
        w._line_width = max(1, _safe_int(width, 2))


# ==================== GAP COVERAGE: WEBVIEW SUITE ====================
def webview_available():
    if not _HAS_WEBVIEW:
        return False
    try:
        return bool(_wx_html2.WebView.IsAvailable())
    except Exception:
        return False


def _wv_alive(h):
    wv = _wxof(h)
    return _is_alive(wv) and isinstance(wv, _wx_html2.WebView) if _HAS_WEBVIEW else False


def _wv_pumped():
    """True when a wx event loop is running."""
    try:
        return wx.EventLoopBase.GetActive() is not None
    except (RuntimeError, Exception):
        return False


def _wv_act(wv, method, *args):
    """Call a WebView action method.

    On MSW (IE / WebView2 backends) several WebView actions wait on or pump
    the message loop and deadlock when no loop is running (tests, scripts
    that drive the browser before RUN).  Without an active loop the call is
    deferred via wx.CallAfter instead - it runs as soon as a loop starts,
    and is simply dropped when the process exits first.
    """
    if not _wv_alive(wv) or not hasattr(wv, method):
        return
    fn = getattr(wv, method)
    if _wv_pumped():
        _safe(fn, *args)
        return
    try:
        wx.CallAfter(_safe, fn, *args)
    except (RuntimeError, Exception):
        pass


def webview_back(h):
    _wv_act(_wxof(h), "GoBack")


def webview_forward(h):
    _wv_act(_wxof(h), "GoForward")


def webview_reload(h):
    _wv_act(_wxof(h), "Reload")


def webview_stop(h):
    _wv_act(_wxof(h), "Stop")


def webview_can_go_back(h):
    wv = _wxof(h)
    return bool(_safe(wv.CanGoBack)) if _wv_alive(wv) and hasattr(wv, "CanGoBack") else False


def webview_can_go_forward(h):
    wv = _wxof(h)
    return bool(_safe(wv.CanGoForward)) if _wv_alive(wv) and hasattr(wv, "CanGoForward") else False


def webview_set_zoom(h, zoom):
    wv = _wxof(h)
    if not _wv_alive(wv):
        return
    try:
        z = float(zoom)
    except (TypeError, ValueError):
        return
    try:
        wv._pylua_zoom = z
    except (RuntimeError, Exception):
        pass
    if hasattr(wv, "SetZoomFactor"):
        _wv_act(wv, "SetZoomFactor", z)
    elif hasattr(wv, "SetZoom"):
        _wv_act(wv, "SetZoom", int(round(z)))


def webview_get_zoom(h):
    wv = _wxof(h)
    if not _wv_alive(wv):
        return 1.0
    if not _wv_pumped():
        return float(getattr(wv, "_pylua_zoom", 1.0) or 1.0)
    if hasattr(wv, "GetZoom"):
        z = _safe(wv.GetZoom)
        return float(z) if z else 1.0
    if hasattr(wv, "GetZoomFactor"):
        z = _safe(wv.GetZoomFactor)
        return float(z) if z else 1.0
    return 1.0


def webview_find(h, text, flags=0):
    _wv_act(_wxof(h), "Find", str(text), _safe_int(flags, 0))


def webview_print(h):
    _wv_act(_wxof(h), "Print")


def webview_set_user_agent(h, user_agent):
    _wv_act(_wxof(h), "SetUserAgent", str(user_agent))


def webview_run_script_async(h, script, callback=None):
    wv = _wxof(h)
    if not _wv_alive(wv):
        return
    try:
        if hasattr(wv, "RunScriptAsync"):
            wv.RunScriptAsync(str(script))
        else:
            _safe(wv.RunScript, str(script))
    except RuntimeError:
        pass


def webview_set_editable(h, flag=True):
    _wv_act(_wxof(h), "SetEditable", bool(flag))


def webview_is_editable(h):
    wv = _wxof(h)
    return bool(_safe(wv.IsEditable)) if _wv_alive(wv) and hasattr(wv, "IsEditable") else False


def webview_get_title(h):
    wv = _wxof(h)
    if _wv_alive(wv) and hasattr(wv, "GetTitle"):
        return _safe(wv.GetTitle) or ""
    if _wv_alive(wv) and hasattr(wv, "GetPageTitle"):
        return _safe(wv.GetPageTitle) or ""
    return ""


def webview_get_status(h):
    wv = _wxof(h)
    return getattr(wv, "_pylua_status", "") if _is_alive(wv) else ""


def webview_clear_cache(h):
    _wv_act(_wxof(h), "ClearCache")


def _wv_event(h, binder_attr, cb, extract):
    """Bind a webview event by binder name, warning if the wx build lacks it."""
    wv = _wxof(h)
    binder = getattr(_wx_html2, binder_attr, None) if _HAS_WEBVIEW else None
    if binder is None:
        binder = getattr(wx, binder_attr, None)
    if binder is None:
        _log.warning("webview event %s not supported by this wxPython build",
                     binder_attr)
        return
    _bind_safe(wv, binder, cb, extract)


def webview_on_loaded(h, cb):
    _wv_event(h, "EVT_WEBVIEW_LOADED", cb,
              lambda e: getattr(e, "GetURL", lambda: "")())


def webview_on_title(h, cb):
    _wv_event(h, "EVT_WEBVIEW_TITLE_CHANGED", cb,
              lambda e: e.GetString() if hasattr(e, "GetString") else "")


def webview_on_navigating(h, cb):
    _wv_event(h, "EVT_WEBVIEW_NAVIGATING", cb,
              lambda e: getattr(e, "GetURL", lambda: "")())


def webview_on_new_window(h, cb):
    _wv_event(h, "EVT_WEBVIEW_NEWWINDOW", cb,
              lambda e: getattr(e, "GetURL", lambda: "")())


def webview_route_scheme(h, scheme, cb):
    """Intercept in-page navigations to a custom scheme (e.g. "help://") in
    a WEBVIEW: the navigation is vetoed and cb(topic) fires instead, so the
    script can render the topic with webview_load_html.  Returns True when
    the routing was installed."""
    wv = _wxof(h)
    if not _HAS_WEBVIEW or not _wv_alive(wv):
        return False
    binder = getattr(_wx_html2, "EVT_WEBVIEW_NAVIGATING", None)
    if binder is None:
        binder = getattr(wx, "EVT_WEBVIEW_NAVIGATING", None)
    if binder is None:
        return False
    prefix = str(scheme).lower().rstrip(":/") + "://"

    def handler(evt, _cb=cb):
        try:
            url = evt.GetURL() if hasattr(evt, "GetURL") else ""
        except Exception:
            url = ""
        if str(url).lower().startswith(prefix):
            try:
                evt.Veto()
            except Exception:
                pass
            topic = str(url)[len(prefix):]
            while topic.endswith("/"):
                topic = topic[:-1]
            _safe_callback(_cb, topic)
            return
        try:
            evt.Skip()
        except Exception:
            pass

    _safe(wv.Bind, binder, handler)
    return True


def webview_on_error(h, cb):
    _wv_event(h, "EVT_WEBVIEW_ERROR", cb,
              lambda e: getattr(e, "GetInt", lambda: 0)())


def webview_on_status(h, cb):
    wv = _wxof(h)
    binder = getattr(_wx_html2, "EVT_WEBVIEW_STATUS_CHANGED", None) if _HAS_WEBVIEW else None
    if binder is None:
        binder = getattr(wx, "EVT_WEBVIEW_STATUS_CHANGED", None)
    if binder is None:
        _log.warning("webview_on_status: not supported by this wxPython build")
        return
    if not (_is_alive(wv) and callable(cb)):
        return

    def handler(evt, _wv=wv, _cb=cb):
        text = evt.GetString() if hasattr(evt, "GetString") else ""
        try:
            _wv._pylua_status = text
        except Exception:
            pass
        _safe_callback(_cb, text)
        try:
            evt.Skip()
        except Exception:
            pass

    _safe(wv.Bind, binder, handler)


def webview_on_script_message(h, cb):
    _wv_event(h, "EVT_WEBVIEW_SCRIPT_MESSAGE", cb,
              lambda e: e.GetString() if hasattr(e, "GetString") else "")


# ==================== GAP COVERAGE: TABLE ACCESSORS ====================
def table_row_count(h):
    return table_rows(h)


def table_column_count(h):
    w = _wxof(h)
    return _safe(w.GetColumnCount) or 0 if _is_alive(w) else 0


def table_get_row(h, row):
    w = _wxof(h)
    if not _is_alive(w):
        return []
    try:
        return [w.GetItem(_safe_int(row), c).GetText() or ""
                for c in range(w.GetColumnCount())]
    except RuntimeError:
        return []


def table_remove_row(h, row):
    w = _wxof(h)
    if _is_alive(w):
        _safe(w.DeleteItem, _safe_int(row))


def table_update_row(h, row, values):
    w = _wxof(h)
    if not _is_alive(w):
        return
    try:
        for ci, val in enumerate(values):
            w.SetItem(_safe_int(row), ci, str(val))
    except RuntimeError:
        pass


def table_select(h, row, on=True):
    w = _wxof(h)
    if not _is_alive(w):
        return
    try:
        state = (wx.LIST_STATE_SELECTED | wx.LIST_STATE_FOCUSED) if on else 0
        w.SetItemState(_safe_int(row), state, wx.LIST_STATE_SELECTED | wx.LIST_STATE_FOCUSED)
    except RuntimeError:
        pass


def table_select_all(h):
    w = _wxof(h)
    if not _is_alive(w):
        return
    for i in range(_safe(w.GetItemCount) or 0):
        table_select(h, i, True)


def table_deselect_all(h):
    w = _wxof(h)
    if not _is_alive(w):
        return
    try:
        w.SetItemState(-1, 0, wx.LIST_STATE_SELECTED)
    except RuntimeError:
        pass


def table_ensure_visible(h, row):
    w = _wxof(h)
    if _is_alive(w):
        _safe(w.EnsureVisible, _safe_int(row))


def table_set_row_bg(h, row, color):
    w = _wxof(h)
    if _is_alive(w):
        c = _to_wx_color(color)
        if c:
            _safe(w.SetItemBackgroundColour, _safe_int(row), c)


def table_set_row_fg(h, row, color):
    w = _wxof(h)
    if _is_alive(w):
        c = _to_wx_color(color)
        if c:
            _safe(w.SetItemTextColour, _safe_int(row), c)


def _table_sort_key(val):
    try:
        return (0, float(val))
    except (TypeError, ValueError):
        return (1, str(val).lower())


def table_sort(h, col, descending=False):
    w = _wxof(h)
    if not _is_alive(w):
        return
    try:
        col = _safe_int(col, 0)
        n = w.GetItemCount()
        rows = [[w.GetItemText(i, c) for c in range(w.GetColumnCount())]
                for i in range(n)]
        rows.sort(key=lambda r: _table_sort_key(r[col]) if col < len(r) else "",
                  reverse=descending)
        for i, r in enumerate(rows):
            for c, v in enumerate(r):
                w.SetItem(i, c, v)
    except RuntimeError:
        pass


def table_autosize(h):
    w = _wxof(h)
    if not _is_alive(w):
        return
    try:
        last = w.GetColumnCount() - 1
        for c in range(w.GetColumnCount()):
            width = wx.LIST_AUTOSIZE_USEHEADER if c == last else wx.LIST_AUTOSIZE
            w.SetColumnWidth(c, width)
    except RuntimeError:
        pass


def table_column_width(h, col, width):
    w = _wxof(h)
    if _is_alive(w):
        _safe(w.SetColumnWidth, _safe_int(col, 0), _safe_int(width))


def table_on_right_click(h, cb):
    _bind_safe(_wxof(h), wx.EVT_LIST_ITEM_RIGHT_CLICK, cb, lambda e: e.GetIndex())


# ==================== GAP COVERAGE: TREE ACCESSORS ====================
def _tree_key_of(w, item):
    """Reverse lookup: the _pylua_items key for a wx TreeItemId (or None)."""
    if not (_is_alive(w) and item is not None and item.IsOk()):
        return None
    try:
        data = w.GetItemData(item)
        if data is not None:
            return str(data)
    except RuntimeError:
        pass
    for k, v in getattr(w, "_pylua_items", {}).items():
        if v == item:
            return k
    return None


def tree_expand(h, key=None):
    w = _wxof(h)
    item = _tree_item_id(h, key)
    if w is not None and _is_alive(w) and item is not None and item.IsOk():
        _safe(w.Expand, item)


def tree_collapse(h, key=None):
    w = _wxof(h)
    item = _tree_item_id(h, key)
    if w is not None and _is_alive(w) and item is not None and item.IsOk():
        _safe(w.Collapse, item)


def tree_expand_all(h):
    w = _wxof(h)
    if _is_alive(w):
        _safe(w.ExpandAll)


def tree_collapse_all(h):
    w = _wxof(h)
    if _is_alive(w):
        _safe(w.CollapseAll)


def tree_count(h):
    w = _wxof(h)
    return _safe(w.GetCount) or 0 if _is_alive(w) else 0


def tree_parent(h, key):
    w = _wxof(h)
    item = _tree_item_id(h, key)
    if w is not None and _is_alive(w) and item is not None and item.IsOk():
        try:
            parent = w.GetItemParent(item)
            if parent is not None and parent.IsOk() and parent != w.GetRootItem():
                return _tree_key_of(w, parent)
        except RuntimeError:
            pass
    return None


def tree_children(h, key=None):
    w = _wxof(h)
    if not _is_alive(w):
        return []
    item = w.GetRootItem() if key is None else _tree_item_id(h, key)
    if item is None or not item.IsOk():
        return []
    try:
        out = []
        child, cookie = w.GetFirstChild(item)
        while child is not None and child.IsOk():
            k = _tree_key_of(w, child)
            if k is not None:
                out.append(k)
            child, cookie = w.GetNextChild(item, cookie)
        return out
    except RuntimeError:
        return []


def tree_get_text(h, key):
    return tree_text(h, key)


def tree_set_data(h, key, data):
    w = _wxof(h)
    if not _is_alive(w):
        return
    items = getattr(w, "_pylua_data", None)
    if items is None:
        items = {}
        w._pylua_data = items
    items[str(key)] = data


def tree_get_data(h, key):
    w = _wxof(h)
    return getattr(w, "_pylua_data", {}).get(str(key)) if _is_alive(w) else None


def tree_select_all(h):
    w = _wxof(h)
    if not _is_alive(w):
        return
    try:
        if w.GetWindowStyleFlag() & wx.TR_MULTIPLE:
            for k in tree_children(h, None):
                tree_select(h, k)
    except RuntimeError:
        pass


def tree_ensure_visible(h, key):
    w = _wxof(h)
    item = _tree_item_id(h, key)
    if w is not None and _is_alive(w) and item is not None and item.IsOk():
        _safe(w.EnsureVisible, item)


def tree_on_right_click(h, cb):
    w = _wxof(h)
    _bind_safe(w, wx.EVT_TREE_ITEM_RIGHT_CLICK, cb, lambda e: _tree_key_of(w, e.GetItem()))


# ==================== GAP COVERAGE: TABS ACCESSORS ====================
def tabs_page(h, idx):
    nb = _wxof(h)
    if not _is_alive(nb):
        return None
    try:
        return nb.GetPage(_safe_int(idx, 0))
    except RuntimeError:
        return None


def tabs_page_title(h, idx):
    nb = _wxof(h)
    if not _is_alive(nb):
        return ""
    try:
        return nb.GetPageText(_safe_int(idx, 0)) or ""
    except RuntimeError:
        return ""


def tabs_find(h, title):
    nb = _wxof(h)
    if not _is_alive(nb):
        return -1
    try:
        for i in range(nb.GetPageCount()):
            if nb.GetPageText(i) == str(title):
                return i
    except RuntimeError:
        pass
    return -1


def tabs_select_title(h, title):
    idx = tabs_find(h, title)
    if idx >= 0:
        tabs_select(h, idx)
    return idx


def tabs_first(h):
    tabs_select(h, 0)


def tabs_last(h):
    nb = _wxof(h)
    if _is_alive(nb):
        tabs_select(h, (_safe(nb.GetPageCount) or 1) - 1)


def tabs_next(h):
    nb = _wxof(h)
    if _is_alive(nb):
        cur = _safe(nb.GetSelection) or 0
        tabs_select(h, min(cur + 1, (_safe(nb.GetPageCount) or 1) - 1))


def tabs_prev(h):
    nb = _wxof(h)
    if _is_alive(nb):
        cur = _safe(nb.GetSelection) or 0
        tabs_select(h, max(0, cur - 1))


def tabs_remove_all(h):
    nb = _wxof(h)
    if _is_alive(nb):
        _safe(nb.DeleteAllPages)


def tabs_enable_page(h, idx, flag=True):
    page = tabs_page(h, idx)
    if _is_alive(page):
        _safe(page.Enable, bool(flag))


def tabs_on_page_close(h, cb):
    """Close-attempt handler.  Plain wx.Notebook has no per-page close, so this
    binds AUI's close event when the control is AUI-backed and warns otherwise."""
    nb = _wxof(h)
    binder = getattr(wx.aui, "EVT_AUINOTEBOOK_PAGE_CLOSE", None) if hasattr(wx, "aui") else None
    if binder is not None and _is_alive(nb) and not isinstance(nb, wx.Notebook):
        _bind_safe(nb, binder, cb, lambda e: e.GetSelection())
        return
    _log.warning("tabs_on_page_close: plain wx.Notebook has no per-page close event")


# ==================== GAP COVERAGE: MENU / MENUBAR ACCESSORS ====================
def _menu_item_id(h, item):
    """Resolve a menu item argument (label / MenuItem / id / position) to a wx id."""
    m = _wxof(h)
    if isinstance(item, str):
        try:
            return m.FindItem(item)
        except RuntimeError:
            return None
    if hasattr(item, "GetId"):
        try:
            return item.GetId()
        except RuntimeError:
            return None
    if item is not None:
        mid = _safe_int(item)
        # A numeric argument is normally a wx id, but accept a 0-based
        # position as a fallback (wx ids are positive, small indices are
        # usually meant as positions — and id 0 never exists).
        try:
            if m is not None and _is_alive(m) and mid is not None \
                    and m.FindItemById(mid) is None:
                items = m.GetMenuItems()
                if 0 <= mid < len(items):
                    return items[mid].GetId()
        except RuntimeError:
            pass
        return mid
    return None


def _menu_item(h, item):
    m = _wxof(h)
    mid = _menu_item_id(h, item)
    if m is not None and _is_alive(m) and mid is not None:
        try:
            it = m.FindItemById(mid)
            if it is not None:
                return it
        except RuntimeError:
            pass
    return None


def menu_item_check(h, item, on=True):
    it = _menu_item(h, item)
    if it is not None:
        _safe(it.Check, bool(on))


def menu_item_is_checked(h, item):
    it = _menu_item(h, item)
    return bool(_safe(it.IsChecked)) if it is not None else False


def menu_item_enable(h, item, on=True):
    it = _menu_item(h, item)
    if it is not None:
        _safe(it.Enable, bool(on))


def menu_item_disable(h, item):
    menu_item_enable(h, item, False)


def menu_item_is_enabled(h, item):
    it = _menu_item(h, item)
    return bool(_safe(it.IsEnabled)) if it is not None else False


def menu_item_text(h, item, text=None):
    it = _menu_item(h, item)
    if it is None:
        return ""
    if text is not None:
        _safe(it.SetItemLabel, str(text)) if hasattr(it, "SetItemLabel") \
            else _safe(it.SetLabel, str(text))
        return str(text)
    return _safe(it.GetItemLabel) or _safe(it.GetLabel) or ""


def menu_item_get_text(h, item):
    return menu_item_text(h, item)


def menu_item_id(h, item):
    return _menu_item_id(h, item)


def menu_remove(h, item):
    m = _wxof(h)
    mid = _menu_item_id(h, item)
    if m is None or not _is_alive(m) or mid is None:
        return
    try:
        # Delete the resolved MenuItem object, never a bare id: deleting a
        # non-existent id raises a wx assertion instead of failing quietly.
        it = m.FindItemById(mid)
        if it is not None:
            _safe(m.Delete, it)
    except RuntimeError:
        pass


def menu_clear(h):
    m = _wxof(h)
    if not _is_alive(m):
        return
    try:
        while m.GetMenuItemCount():
            items = m.GetMenuItems()
            if not items:
                break
            _safe(m.Delete, items[0])
    except RuntimeError:
        pass


def menubar_remove(h, title):
    mb = _wxof(h)
    if not _is_alive(mb):
        return None
    try:
        idx = mb.FindMenu(str(title))
        if idx >= 0:
            return mb.Remove(idx)
    except RuntimeError:
        pass
    return None


def menubar_clear(h):
    mb = _wxof(h)
    if not _is_alive(mb):
        return
    try:
        while mb.GetMenuCount():
            mb.Remove(0)
    except RuntimeError:
        pass


def menubar_enable(h, title, on=True):
    mb = _wxof(h)
    if not _is_alive(mb):
        return
    try:
        idx = mb.FindMenu(str(title))
        if idx >= 0:
            mb.EnableTop(idx, bool(on))
    except RuntimeError:
        pass


def menubar_find(h, title):
    mb = _wxof(h)
    if not _is_alive(mb):
        return -1
    try:
        return mb.FindMenu(str(title))
    except RuntimeError:
        return -1


# ==================== GAP COVERAGE: STATUS BAR EXTRAS ====================
def statusbar_clear(h):
    sb = _wxof(h)
    if not _is_alive(sb):
        return
    try:
        for i in range(sb.GetFieldsCount()):
            sb.SetStatusText("", i)
    except RuntimeError:
        pass


def statusbar_get_fields(h):
    sb = _wxof(h)
    if not _is_alive(sb):
        return []
    try:
        return [sb.GetStatusText(i) for i in range(sb.GetFieldsCount())]
    except RuntimeError:
        return []


def statusbar_get_widths(h):
    sb = _wxof(h)
    if not _is_alive(sb):
        return []
    try:
        return list(_STATUSBAR_WIDTHS.get(sb.GetId(), []))
    except RuntimeError:
        return []


def _statusbar_style_val(val):
    if isinstance(val, int):
        return val
    return {"normal": wx.SB_NORMAL, "flat": wx.SB_FLAT,
            "raised": wx.SB_RAISED}.get(str(val).lower(), wx.SB_NORMAL)


def statusbar_set_style(h, styles):
    sb = _wxof(h)
    if not _is_alive(sb):
        return
    try:
        if hasattr(sb, "SetStatusStyles"):
            sb.SetStatusStyles([_statusbar_style_val(s) for s in _statusbar_fit(sb, list(styles))])
        else:
            _log.warning("statusbar_set_style: not supported by this wxPython build")
    except RuntimeError:
        pass


def statusbar_set_text_color(h, color, field=0):
    # wx.StatusBar has no per-field colour API; apply best-effort whole-bar tint.
    sb = _wxof(h)
    if not _is_alive(sb):
        return
    c = _to_wx_color(color)
    if c:
        _log.warning("statusbar_set_text_color: per-field colour unsupported; "
                     "applying to the whole status bar")
        _safe(sb.SetForegroundColour, c)


def statusbar_on_click(h, cb):
    sb = _wxof(h)
    if not (_is_alive(sb) and callable(cb)):
        return

    def handler(evt, _sb=sb, _cb=cb):
        try:
            pos = evt.GetPosition()
            field = -1
            for i in range(_sb.GetFieldsCount()):
                rect = _sb.GetFieldRect(i)
                if rect.Contains(pos):
                    field = i
                    break
            _safe_callback(_cb, field)
        except RuntimeError:
            pass
        try:
            evt.Skip()
        except Exception:
            pass

    _safe(sb.Bind, wx.EVT_LEFT_DOWN, handler)


# ==================== GAP COVERAGE: SPLITTER EXTRAS ====================
def splitter_sash_gravity(h, gravity):
    sp = _wxof(h)
    if _is_alive(sp):
        _safe(sp.SetSashGravity, max(0.0, min(1.0, float(gravity))))


def splitter_get_sash_gravity(h):
    sp = _wxof(h)
    g = _safe(sp.GetSashGravity) if _is_alive(sp) else None
    return float(g) if g is not None else 0.0


def splitter_is_split(h):
    sp = _wxof(h)
    return bool(_safe(sp.IsSplit)) if _is_alive(sp) else False


def splitter_min_size(h, px):
    sp = _wxof(h)
    if _is_alive(sp):
        _safe(sp.SetMinimumPaneSize, _scale(_safe_int(px, 20)))


def splitter_get_min_size(h):
    sp = _wxof(h)
    v = _safe(sp.GetMinimumPaneSize) if _is_alive(sp) else None
    return int(v) if v is not None else 0


# ==================== GAP COVERAGE: PROGRESS EXTRAS ====================
def progress_range(h, val):
    progress_max(h, val)


def progress_stop_pulse(h):
    w = _wxof(h)
    t = _progress_timers.pop(id(w), None)
    if t is not None:
        try:
            t.Stop()
        except RuntimeError:
            pass


def progress_indeterminate(h, on=True):
    w = _wxof(h)
    if not _is_alive(w):
        return
    w._pylua_indeterminate = bool(on)
    if on:
        _safe(w.Pulse)


def progress_is_indeterminate(h):
    w = _wxof(h)
    return bool(getattr(w, "_pylua_indeterminate", False)) if _is_alive(w) else False


def progress_orientation(h, vertical=True):
    """Recreate the gauge with the other orientation (wx.Gauge style is fixed
    at construction).  Updates the handle in place when one is passed."""
    w = _wxof(h)
    if not _is_alive(w):
        return None
    try:
        parent = w.GetParent()
        rng = _safe(w.GetRange) or 100
        val = _safe(w.GetValue) or 0
        style = wx.GA_VERTICAL if vertical else wx.GA_HORIZONTAL
        nw = wx.Gauge(parent, range=rng, style=style)
        nw.SetValue(val)
        nw._pylua_indeterminate = getattr(w, "_pylua_indeterminate", False)
        replaced = False
        sizer = parent.GetSizer() if parent is not None else None
        if sizer is not None:
            try:
                replaced = sizer.Replace(w, nw)
                if replaced:
                    sizer.Layout()
            except (RuntimeError, Exception):
                replaced = False
        if not replaced:
            nw.Show()
        _safe(w.Destroy)
        _registry.register("progress", nw)
        if hasattr(h, "_tk"):
            h._tk = nw
        return nw
    except RuntimeError:
        return None


# ==================== GAP COVERAGE: LAYOUT EXTRAS ====================
def layout_insert(sizer, index, child, padding=5, expand=True, proportion=0):
    sz = _wxof(sizer) if hasattr(sizer, "_tk") else sizer
    wx_child = _wxof(child)
    if not isinstance(sz, wx.Sizer):
        return
    try:
        flag = wx.EXPAND if expand else 0
        sz.Insert(_safe_int(index, 0), wx_child, _safe_int(proportion, 0), flag,
                  _scale(_safe_int(padding, 5)))
        _safe_layout_parent_refresh(sz)
    except (RuntimeError, Exception) as e:
        _log.error("layout_insert: %s", e)


def layout_replace(sizer, old, new):
    sz = _wxof(sizer) if hasattr(sizer, "_tk") else sizer
    try:
        ok = sz.Replace(_wxof(old), _wxof(new))
        _safe_layout_parent_refresh(sz)
        return ok
    except RuntimeError:
        return False


def layout_swap(sizer, i, j):
    sz = _wxof(sizer) if hasattr(sizer, "_tk") else sizer
    if not isinstance(sz, wx.Sizer):
        return False
    try:
        it_i, it_j = sz.GetItem(_safe_int(i, 0)), sz.GetItem(_safe_int(j, 0))
        if it_i is None or it_j is None:
            return False

        def obj_of(it):
            if it.GetWindow() is not None:
                return it.GetWindow()
            if it.GetSizer() is not None:
                return it.GetSizer()
            return None

        obj_i, obj_j = obj_of(it_i), obj_of(it_j)
        if obj_i is None or obj_j is None:
            _log.warning("layout_swap: spacer items are not supported")
            return False
        prop_i, flag_i, border_i = it_i.GetProportion(), it_i.GetFlag(), it_i.GetBorder()
        prop_j, flag_j, border_j = it_j.GetProportion(), it_j.GetFlag(), it_j.GetBorder()
        sz.Detach(obj_i)
        sz.Detach(obj_j)
        sz.Insert(_safe_int(j, 0), obj_i, prop_i, flag_i, border_i)
        sz.Insert(_safe_int(i, 0), obj_j, prop_j, flag_j, border_j)
        _safe_layout_parent_refresh(sz)
        return True
    except (RuntimeError, Exception) as e:
        _log.error("layout_swap: %s", e)
        return False


def layout_get(sizer, i):
    sz = _wxof(sizer) if hasattr(sizer, "_tk") else sizer
    if not isinstance(sz, wx.Sizer):
        return None
    try:
        item = sz.GetItem(_safe_int(i, 0))
        if item is None:
            return None
        return {"window": item.GetWindow(), "sizer": item.GetSizer(),
                "spacer": bool(item.IsSpacer()),
                "proportion": item.GetProportion()}
    except RuntimeError:
        return None


def layout_count(sizer):
    sz = _wxof(sizer) if hasattr(sizer, "_tk") else sizer
    return sz.GetItemCount() if isinstance(sz, wx.Sizer) else 0


def layout_index_of(sizer, child):
    sz = _wxof(sizer) if hasattr(sizer, "_tk") else sizer
    if not isinstance(sz, wx.Sizer):
        return -1
    wx_child = _wxof(child)
    try:
        for i, item in enumerate(sz.GetChildren()):
            if item.GetWindow() is wx_child:
                return i
    except RuntimeError:
        pass
    return -1


def layout_labeled_row(parent, label_text_, widget, padding=5, expand=False):
    """A horizontal row: static text + widget, appended to parent's sizer."""
    pw = _wxof(parent)
    if not _is_alive(pw):
        return None
    try:
        row = wx.BoxSizer(wx.HORIZONTAL)
        row.Add(wx.StaticText(pw, label=str(label_text_)), 0,
                wx.ALIGN_CENTRE_VERTICAL | wx.ALL, _scale(_safe_int(padding, 5)))
        row.Add(_wxof(widget), 1 if expand else 0,
                wx.ALIGN_CENTRE_VERTICAL | wx.ALL, _scale(_safe_int(padding, 5)))
        ps = pw.GetSizer()
        if ps is not None:
            ps.Add(row, 0, wx.EXPAND)
            ps.Layout()
        return row
    except (RuntimeError, Exception) as e:
        _log.error("layout_labeled_row: %s", e)
        return None


def ui_row(parent, *widgets, padding=5, expand=False):
    """A horizontal row of widgets, appended to parent's sizer."""
    pw = _wxof(parent)
    if not _is_alive(pw):
        return None
    try:
        row = wx.BoxSizer(wx.HORIZONTAL)
        for wd in widgets:
            row.Add(_wxof(wd), 0, wx.ALIGN_CENTRE_VERTICAL | wx.ALL,
                    _scale(_safe_int(padding, 5)))
        ps = pw.GetSizer()
        if ps is not None:
            ps.Add(row, 1 if expand else 0, wx.EXPAND)
            ps.Layout()
        return row
    except (RuntimeError, Exception) as e:
        _log.error("ui_row: %s", e)
        return None


def _safe_layout_parent_refresh(sz):
    """Layout the window a sizer is attached to (best effort)."""
    try:
        containing = sz.GetContainingWindow()
        if containing is not None:
            _safe(containing.Layout)
    except Exception:
        pass


# ==================== GAP COVERAGE: SCROLLAREA ====================
def scrollarea(parent, scroll_x=True, scroll_y=True):
    return scrollpanel(parent, scroll_x=scroll_x, scroll_y=scroll_y)


def _scrollarea_alive(h):
    w = _wxof(h)
    return _is_alive(w) and hasattr(w, "GetScrollPixelsPerUnit")


def scrollarea_scroll_to(h, x, y):
    scrollpanel_scroll_to(h, x, y)


def scrollarea_scroll_by(h, dx, dy):
    sp = _wxof(h)
    if not _scrollarea_alive(sp):
        return
    try:
        ux, uy = sp.GetScrollPixelsPerUnit()
        vx, vy = sp.GetViewStart()
        sp.Scroll(vx + _safe_int(dx) // max(ux, 1), vy + _safe_int(dy) // max(uy, 1))
    except RuntimeError:
        pass


def scrollarea_scroll_top(h):
    scrollpanel_scroll_top(h)


def scrollarea_scroll_bottom(h):
    scrollpanel_scroll_bottom(h)


def scrollarea_get_view_start(h):
    sp = _wxof(h)
    if not _scrollarea_alive(sp):
        return (0, 0)
    try:
        vx, vy = sp.GetViewStart()
        return (vx, vy)
    except RuntimeError:
        return (0, 0)


def scrollarea_get_virtual_size(h):
    sp = _wxof(h)
    if not _scrollarea_alive(sp):
        return (0, 0)
    try:
        vs = sp.GetVirtualSize()
        return (vs.width, vs.height)
    except RuntimeError:
        return (0, 0)


def scrollarea_set_virtual_size(h, width, height):
    sp = _wxof(h)
    if _scrollarea_alive(sp):
        _safe(sp.SetVirtualSize, wx.Size(_safe_int(width), _safe_int(height)))


def scrollarea_set_scroll_rate(h, x_rate, y_rate):
    sp = _wxof(h)
    if _scrollarea_alive(sp):
        _safe(sp.SetScrollRate, _scale(_safe_int(x_rate, 5)), _scale(_safe_int(y_rate, 5)))
        try:
            if _scrolledpanel is not None and isinstance(sp, _scrolledpanel.ScrolledPanel):
                sp.SetupScrolling(scroll_x=_safe_int(x_rate, 5) > 0,
                                  scroll_y=_safe_int(y_rate, 5) > 0)
        except RuntimeError:
            pass


def scrollarea_fit_inside(h):
    sp = _wxof(h)
    if _scrollarea_alive(sp) and hasattr(sp, "FitInside"):
        _safe(sp.FitInside)


def scrollarea_horizontal(h, rate=15):
    scrollarea_set_scroll_rate(h, rate, 0)


def scrollarea_vertical(h, rate=15):
    scrollarea_set_scroll_rate(h, 0, rate)


# ==================== GAP COVERAGE: LEAF CONSTRUCTORS ====================
def panel(parent):
    w = wx.Panel(_wxof(parent))
    _registry.register("panel", w)
    return w


def panel_clear(h):
    destroy_all_children(h)


def frame(parent=None, title="", width=400, height=300):
    w = wx.Frame(None if parent is None else _wxof(parent),
                 title=str(title),
                 size=wx.Size(_scale(_safe_int(width, 400)), _scale(_safe_int(height, 300))))
    _registry.register("frame", w)
    return w


def groupbox(parent, title=""):
    pw = _wxof(parent)
    box = wx.StaticBox(pw, label=str(title))
    inner = wx.Panel(pw)
    sz = wx.StaticBoxSizer(box, wx.VERTICAL)
    sz.Add(inner, 1, wx.EXPAND)
    pw.SetSizer(sz) if pw.GetSizer() is None else pw.GetSizer().Add(sz, 1, wx.EXPAND)
    inner._pylua_staticbox = box
    _registry.register("groupbox", inner)
    return inner


def window_title_set(w, title):
    window_title(w, title)


# ==================== GAP COVERAGE: HANDLE METHOD DISPATCH ====================
# Method-style calls on widget handles (t.EXPAND_ALL(), wv.BACK(), ...).  Maps
# (KIND, METHOD) -> module function; the handle itself is passed as first arg.
# ==================== EDITOR FIND MARKS / CARET ====================

_EDITOR_INDIC_MARK = 8
_EDITOR_MARGIN_FOLD = 1


def _editor_define_mark_indicator(e):
    _safe(e.IndicatorSetStyle, _EDITOR_INDIC_MARK, stc.STC_INDIC_ROUNDBOX)
    _safe(e.IndicatorSetForeground, _EDITOR_INDIC_MARK, wx.Colour(255, 200, 0))
    _safe(e.IndicatorSetUnder, _EDITOR_INDIC_MARK, True)


def editor_mark_all(h, pattern, case_insensitive=False):
    """Highlight every occurrence of pattern; returns the number marked."""
    e = _wxof(h)
    if not _editor_alive(e):
        return 0
    text = str(pattern)
    if not text:
        return 0
    try:
        _editor_define_mark_indicator(e)
        _safe(e.IndicatorClearRange, 0, e.GetLength())
        flags = 0 if case_insensitive else stc.STC_FIND_MATCHCASE
        count = 0
        pos = _stc_find_pos(e.FindText(0, e.GetLength(), text, flags))
        while pos >= 0 and count < 100000:
            count += 1
            _safe(e.IndicatorFillRange, pos, len(text))
            pos = _stc_find_pos(e.FindText(pos + len(text), e.GetLength(), text, flags))
        return count
    except RuntimeError:
        return 0


def editor_clear_marks(h):
    e = _wxof(h)
    if not _editor_alive(e):
        return
    try:
        _safe(e.IndicatorClearRange, 0, e.GetLength())
    except RuntimeError:
        pass


def editor_set_caret_style(h, style="LINE"):
    e = _wxof(h)
    if not _editor_alive(e):
        return
    try:
        if str(style).upper() == "BLOCK":
            _safe(e.SetCaretStyle, stc.STC_CARETSTYLE_BLOCK)
        else:
            _safe(e.SetCaretStyle, stc.STC_CARETSTYLE_LINE)
    except RuntimeError:
        pass


def _editor_define_folder_markers(e):
    grey = wx.Colour(160, 160, 160)
    white = wx.Colour(255, 255, 255)
    marks = (
        (stc.STC_MARKNUM_FOLDEROPEN, stc.STC_MARK_BOXMINUS),
        (stc.STC_MARKNUM_FOLDER, stc.STC_MARK_BOXPLUS),
        (stc.STC_MARKNUM_FOLDERSUB, stc.STC_MARK_VLINE),
        (stc.STC_MARKNUM_FOLDERTAIL, stc.STC_MARK_LCORNER),
        (stc.STC_MARKNUM_FOLDEREND, stc.STC_MARK_BOXPLUSCONNECTED),
        (stc.STC_MARKNUM_FOLDEROPENMID, stc.STC_MARK_BOXMINUSCONNECTED),
        (stc.STC_MARKNUM_FOLDERMIDTAIL, stc.STC_MARK_TCORNER),
    )
    for num, mark in marks:
        _safe(e.MarkerDefine, num, mark, white, grey)


def _editor_fold_margin_click(event):
    try:
        e = event.GetEventObject()
        if e.GetMarginSensitive(_EDITOR_MARGIN_FOLD):
            line = e.LineFromPosition(event.GetPosition())
            if e.GetFoldLevel(line) & stc.SC_FOLDLEVELHEADERFLAG:
                e.ToggleFold(line)
                return
    except Exception:
        pass
    event.Skip()


def editor_set_folding(h, flag=True):
    """Toggle a code-folding margin between the line numbers and the text
    (margin 1).  Click a folder marker to fold/unfold the block."""
    e = _wxof(h)
    if not _editor_alive(e):
        return
    try:
        if flag:
            _safe(e.SetProperty, "fold", "1")
            _safe(e.SetProperty, "fold.compact", "0")
            _safe(e.SetMarginType, _EDITOR_MARGIN_FOLD, stc.STC_MARGIN_SYMBOL)
            _safe(e.SetMarginMask, _EDITOR_MARGIN_FOLD, stc.STC_MASK_FOLDERS)
            _safe(e.SetMarginWidth, _EDITOR_MARGIN_FOLD, _scale(14))
            _safe(e.SetMarginSensitive, _EDITOR_MARGIN_FOLD, True)
            _editor_define_folder_markers(e)
            _safe(e.SetFoldFlags, stc.STC_FOLDFLAG_LINEBEFORE_CONTRACTED
                  | stc.STC_FOLDFLAG_LINEAFTER_CONTRACTED)
            _bind_safe(e, stc.EVT_STC_MARGINCLICK, _editor_fold_margin_click)
        else:
            _safe(e.SetMarginWidth, _EDITOR_MARGIN_FOLD, 0)
            _safe(e.SetMarginSensitive, _EDITOR_MARGIN_FOLD, False)
    except RuntimeError:
        pass


def editor_set_current_line(h, flag=True, color=None):
    """Highlight the line the caret is on (ABASIC-style editing aid)."""
    e = _wxof(h)
    if not _editor_alive(e):
        return
    try:
        if flag:
            _safe(e.SetCaretLineVisible, True)
            if color:
                _safe(e.SetCaretLineBackground, _to_wx_color(color))
            else:
                pal = getattr(e, "_sc_palette", None) or _editor_theme_palette(
                    getattr(e, "_sc_theme_name", "dark"))
                c = _to_wx_color(pal.get("caretline", "#3a3d41"))
                _safe(e.SetCaretLineBackground, c or wx.Colour(58, 61, 65))
        else:
            _safe(e.SetCaretLineVisible, False)
    except RuntimeError:
        pass


_HANDLE_METHODS = {
    ("CANVAS", "POLYGON"): canvas_polygon,
    ("CANVAS", "CLEAR_RECT"): canvas_clear_rect,
    ("CANVAS", "LINE_WIDTH"): canvas_line_width,
    ("CANVAS", "IMAGE"): canvas_image,
    ("TABLE", "ROW_COUNT"): table_row_count,
    ("TABLE", "COLUMN_COUNT"): table_column_count,
    ("TABLE", "GET_ROW"): table_get_row,
    ("TABLE", "REMOVE_ROW"): table_remove_row,
    ("TABLE", "UPDATE_ROW"): table_update_row,
    ("TABLE", "SELECT"): table_select,
    ("TABLE", "SELECT_ALL"): table_select_all,
    ("TABLE", "DESELECT_ALL"): table_deselect_all,
    ("TABLE", "ENSURE_VISIBLE"): table_ensure_visible,
    ("TABLE", "SET_ROW_BG"): table_set_row_bg,
    ("TABLE", "SET_ROW_FG"): table_set_row_fg,
    ("TABLE", "SORT"): table_sort,
    ("TABLE", "AUTOSIZE"): table_autosize,
    ("TABLE", "COLUMN_WIDTH"): table_column_width,
    ("TREEVIEW", "EXPAND"): tree_expand,
    ("TREEVIEW", "COLLAPSE"): tree_collapse,
    ("TREEVIEW", "EXPAND_ALL"): tree_expand_all,
    ("TREEVIEW", "COLLAPSE_ALL"): tree_collapse_all,
    ("TREEVIEW", "COUNT"): tree_count,
    ("TREEVIEW", "PARENT"): tree_parent,
    ("TREEVIEW", "CHILDREN"): tree_children,
    ("TREEVIEW", "GET_TEXT"): tree_get_text,
    ("TREEVIEW", "SET_DATA"): tree_set_data,
    ("TREEVIEW", "GET_DATA"): tree_get_data,
    ("TREEVIEW", "SELECT_ALL"): tree_select_all,
    ("TREEVIEW", "ENSURE_VISIBLE"): tree_ensure_visible,
    ("NOTEBOOK", "PAGE"): tabs_page,
    ("NOTEBOOK", "PAGE_TITLE"): tabs_page_title,
    ("NOTEBOOK", "SELECT_TITLE"): tabs_select_title,
    ("NOTEBOOK", "FIND"): tabs_find,
    ("NOTEBOOK", "FIRST"): tabs_first,
    ("NOTEBOOK", "LAST"): tabs_last,
    ("NOTEBOOK", "NEXT"): tabs_next,
    ("NOTEBOOK", "PREV"): tabs_prev,
    ("NOTEBOOK", "REMOVE_ALL"): tabs_remove_all,
    ("NOTEBOOK", "ENABLE_PAGE"): tabs_enable_page,
    ("MENU", "ITEM_CHECK"): menu_item_check,
    ("MENU", "ITEM_IS_CHECKED"): menu_item_is_checked,
    ("MENU", "ITEM_ENABLE"): menu_item_enable,
    ("MENU", "ITEM_DISABLE"): menu_item_disable,
    ("MENU", "ITEM_IS_ENABLED"): menu_item_is_enabled,
    ("MENU", "ITEM_TEXT"): menu_item_text,
    ("MENU", "ITEM_GET_TEXT"): menu_item_get_text,
    ("MENU", "ITEM_ID"): menu_item_id,
    ("MENU", "REMOVE"): menu_remove,
    ("MENU", "CLEAR"): menu_clear,
    ("MENU", "ADD"): menu_add,
    ("MENU", "ADD_SEPARATOR"): menu_add_separator,
    ("MENU", "ADD_SUBMENU"): menu_add_submenu,
    ("NOTEBOOK", "ADD_EDITOR"): tabs_add_editor,
    ("NOTEBOOK", "ADD"): tabs_add,
    ("NOTEBOOK", "SELECT"): tabs_select,
    ("NOTEBOOK", "SELECTED"): tabs_selected,
    ("NOTEBOOK", "COUNT"): tabs_count,
    ("NOTEBOOK", "REMOVE"): tabs_remove,
    ("NOTEBOOK", "SET_TITLE"): tabs_set_title,
    ("NOTEBOOK", "ON_CHANGE"): tabs_on_change,
    ("TOOLBAR", "ADD"): toolbar_add_button,
    ("TOOLBAR", "ADD_TOGGLE"): toolbar_add_toggle,
    ("TOOLBAR", "ADD_SEPARATOR"): toolbar_add_separator,
    ("TOOLBAR", "ADD_CONTROL"): toolbar_add_control,
    ("MENUBAR", "REMOVE"): menubar_remove,
    ("MENUBAR", "CLEAR"): menubar_clear,
    ("MENUBAR", "ENABLE"): menubar_enable,
    ("MENUBAR", "FIND"): menubar_find,
    ("STATUS_BAR", "CLEAR"): statusbar_clear,
    ("STATUS_BAR", "FIELDS"): statusbar_get_fields,
    ("STATUS_BAR", "GET_WIDTHS"): statusbar_get_widths,
    ("STATUS_BAR", "SET_STYLE"): statusbar_set_style,
    ("STATUS_BAR", "TEXT_COLOR"): statusbar_set_text_color,
    ("SPLITTER", "SASH_GRAVITY"): splitter_sash_gravity,
    ("SPLITTER", "GET_SASH_GRAVITY"): splitter_get_sash_gravity,
    ("SPLITTER", "SASH"): splitter_set_sash,
    ("SPLITTER", "GRAVITY"): splitter_sash_gravity,
    ("SPLITTER", "MIN_PANE"): splitter_min_size,
    ("SPLITTER", "IS_SPLIT"): splitter_is_split,
    ("SPLITTER", "MIN_SIZE"): splitter_min_size,
    ("SPLITTER", "GET_MIN_SIZE"): splitter_get_min_size,
    ("PROGRESS", "RANGE"): progress_range,
    ("PROGRESS", "INDETERMINATE"): progress_indeterminate,
    ("PROGRESS", "IS_INDETERMINATE"): progress_is_indeterminate,
    ("PROGRESS", "START_PULSE"): progress_start_pulse,
    ("PROGRESS", "STOP_PULSE"): progress_stop_pulse,
    ("PROGRESS", "ORIENTATION"): progress_orientation,
    ("IMAGE", "ROTATE"): image_rotate,
    ("IMAGE", "FLIP_HORIZONTAL"): image_flip_horizontal,
    ("IMAGE", "FLIP_VERTICAL"): image_flip_vertical,
    ("IMAGE", "SAVE"): image_save,
    ("IMAGE", "SET_OPACITY"): image_set_opacity,
    ("IMAGE", "SCALE_TO_WIDTH"): image_scale_to_width,
    ("IMAGE", "SCALE_TO_HEIGHT"): image_scale_to_height,
    ("IMAGE", "FIT"): image_fit,
    ("IMAGE", "CLEAR"): image_clear,
    ("EDITOR", "GET_SELECTED_TEXT"): editor_get_selected_text,
    ("EDITOR", "GET_SELECTION"): editor_get_selection,
    ("EDITOR", "SET_SELECTION"): editor_set_selection,
    ("EDITOR", "GET_SELECTED_OR_WORD"): editor_get_selected_or_word,
    ("EDITOR", "SELECT_ALL_TEXT"): editor_select_all_text,
    ("EDITOR", "DELETE"): editor_delete,
    ("EDITOR", "INDENT"): editor_indent,
    ("EDITOR", "UNINDENT"): editor_unindent,
    ("EDITOR", "TO_UPPER"): editor_to_upper,
    ("EDITOR", "TO_LOWER"): editor_to_lower,
    ("EDITOR", "DUPLICATE_LINE"): editor_duplicate_line,
    ("EDITOR", "DELETE_LINE"): editor_delete_line,
    ("EDITOR", "MOVE_LINE_UP"): editor_move_line_up,
    ("EDITOR", "MOVE_LINE_DOWN"): editor_move_line_down,
    ("EDITOR", "SET_TAB_WIDTH"): editor_set_tab_width,
    ("EDITOR", "SET_USE_TABS"): editor_set_use_tabs,
    ("EDITOR", "GET_FIRST_VISIBLE_LINE"): editor_get_first_visible_line,
    ("EDITOR", "SCROLL_TO_LINE"): editor_scroll_to_line,
    ("EDITOR", "GET_LINE"): editor_get_line,
    ("EDITOR", "SET_MODIFIED"): editor_set_modified,
    ("EDITOR", "GET_MODIFIED"): editor_get_modified,
    ("EDITOR", "CAN_UNDO"): editor_can_undo,
    ("EDITOR", "CAN_REDO"): editor_can_redo,
    ("EDITOR", "COUNT_MATCHES"): editor_count_matches,
    ("EDITOR", "SET_EOL_MODE"): editor_set_eol_mode,
    ("EDITOR", "CONVERT_EOLS"): editor_convert_eols,
    ("EDITOR", "SET_LANGUAGE"): editor_set_language,
    ("EDITOR", "GOTO_LINE"): editor_goto_line,
    ("EDITOR", "FIND"): editor_find,
    ("EDITOR", "REPLACE_ALL"): editor_replace_all,
    ("EDITOR", "SELECT_POS"): editor_select_pos,
    ("EDITOR", "REPLACE_SELECTION"): editor_replace_selection,
    ("EDITOR", "GET_SEL_RANGE"): editor_get_sel_range,
    ("EDITOR", "SET_WRAP"): editor_set_wrap,
    ("EDITOR", "SET_LINE_NUMBERS"): editor_set_line_numbers,
    ("EDITOR", "SET_FONT"): editor_set_font,
    ("EDITOR", "SELECT_ALL"): editor_select_all,
    ("EDITOR", "UNDO"): editor_undo,
    ("EDITOR", "REDO"): editor_redo,
    ("EDITOR", "CUT"): editor_cut,
    ("EDITOR", "COPY"): editor_copy,
    ("EDITOR", "PASTE"): editor_paste,
    ("EDITOR", "ON_CURSOR"): editor_on_cursor,
    ("EDITOR", "ON_CHANGE"): editor_on_change,
    ("EDITOR", "INSERT_TEXT"): editor_insert_text,
    ("EDITOR", "MARK_ALL"): editor_mark_all,
    ("EDITOR", "CLEAR_MARKS"): editor_clear_marks,
    ("EDITOR", "SET_CARET"): editor_set_caret_style,
    ("EDITOR", "SET_FOLDING"): editor_set_folding,
    ("EDITOR", "SET_CURRENT_LINE"): editor_set_current_line,
    ("EDITOR", "SET_BOOKMARK"): editor_set_bookmark,
    ("EDITOR", "CLEAR_BOOKMARKS"): editor_clear_bookmarks,
    ("EDITOR", "SET_BREAKPOINT"): editor_set_breakpoint,
    ("EDITOR", "CLEAR_BREAKPOINTS"): editor_clear_breakpoints,
    ("EDITOR", "TOGGLE_FOLD"): editor_toggle_fold,
    ("EDITOR", "SET_AUTOCOMPLETE"): editor_set_autocomplete,
    ("EDITOR", "RESET_COLORS"): editor_reset_colors,
    ("WEBVIEW", "BACK"): webview_back,
    ("WEBVIEW", "LOAD_HTML"): webview_load_html,
    ("WEBVIEW", "LOAD_URL"): webview_load_url,
    ("WEBVIEW", "GET_URL"): webview_get_url,
    ("WEBVIEW", "ROUTE_SCHEME"): webview_route_scheme,
    ("WEBVIEW", "FORWARD"): webview_forward,
    ("WEBVIEW", "RELOAD"): webview_reload,
    ("WEBVIEW", "STOP"): webview_stop,
    ("WEBVIEW", "CAN_GO_BACK"): webview_can_go_back,
    ("WEBVIEW", "CAN_GO_FORWARD"): webview_can_go_forward,
    ("WEBVIEW", "SET_ZOOM"): webview_set_zoom,
    ("WEBVIEW", "GET_ZOOM"): webview_get_zoom,
    ("WEBVIEW", "FIND"): webview_find,
    ("WEBVIEW", "PRINT"): webview_print,
    ("WEBVIEW", "SET_USER_AGENT"): webview_set_user_agent,
    ("WEBVIEW", "RUN_SCRIPT_ASYNC"): webview_run_script_async,
    ("WEBVIEW", "SET_EDITABLE"): webview_set_editable,
    ("WEBVIEW", "IS_EDITABLE"): webview_is_editable,
    ("WEBVIEW", "GET_TITLE"): webview_get_title,
    ("WEBVIEW", "GET_STATUS"): webview_get_status,
    ("WEBVIEW", "CLEAR_CACHE"): webview_clear_cache,
    ("SCROLLAREA", "SCROLL_TO"): scrollarea_scroll_to,
    ("SCROLLAREA", "SCROLL_BY"): scrollarea_scroll_by,
    ("SCROLLAREA", "SCROLL_TOP"): scrollarea_scroll_top,
    ("SCROLLAREA", "SCROLL_BOTTOM"): scrollarea_scroll_bottom,
    ("SCROLLAREA", "GET_VIEW_START"): scrollarea_get_view_start,
    ("SCROLLAREA", "GET_VIRTUAL_SIZE"): scrollarea_get_virtual_size,
    ("SCROLLAREA", "SET_VIRTUAL_SIZE"): scrollarea_set_virtual_size,
    ("SCROLLAREA", "SET_SCROLL_RATE"): scrollarea_set_scroll_rate,
    ("SCROLLAREA", "FIT_INSIDE"): scrollarea_fit_inside,
    ("SCROLLAREA", "HORIZONTAL"): scrollarea_horizontal,
    ("SCROLLAREA", "VERTICAL"): scrollarea_vertical,
    ("SCROLLFRAME", "SCROLL_TO"): scrollarea_scroll_to,
    ("SCROLLFRAME", "SCROLL_TOP"): scrollarea_scroll_top,
    ("SCROLLFRAME", "SCROLL_BOTTOM"): scrollarea_scroll_bottom,
    ("PANEL", "CLEAR"): panel_clear,
}


# ==================== HOTKEYS ====================

_HOTKEY_BINDINGS = []
_HOTKEY_KEY_NAMES = {
    wx.WXK_ESCAPE: "ESC", wx.WXK_DELETE: "DEL", wx.WXK_BACK: "BACK",
    wx.WXK_RETURN: "ENTER", wx.WXK_TAB: "TAB", wx.WXK_SPACE: "SPACE",
    wx.WXK_INSERT: "INS", wx.WXK_HOME: "HOME", wx.WXK_END: "END",
    wx.WXK_PAGEUP: "PAGEUP", wx.WXK_PAGEDOWN: "PAGEDOWN",
    wx.WXK_LEFT: "LEFT", wx.WXK_RIGHT: "RIGHT",
    wx.WXK_UP: "UP", wx.WXK_DOWN: "DOWN",
}


def _parse_hotkey_combo(combo):
    """Normalise a hotkey string like "CTRL+SHIFT+S" or "F5" to wx's
    accelerator form ("Ctrl+Shift+S").  Returns None when unparseable."""
    parts = [p.strip().upper() for p in str(combo).split("+") if p.strip()]
    mods = []
    key = None
    for p in parts:
        if p in ("CTRL", "CONTROL"):
            mods.append("Ctrl")
        elif p == "ALT":
            mods.append("Alt")
        elif p == "SHIFT":
            mods.append("Shift")
        else:
            key = p
    if key is None:
        return None
    return "".join(m + "+" for m in mods) + key


def _wx_key_name(key_code):
    if 32 <= key_code < 127:
        return chr(key_code).upper()
    if wx.WXK_F1 <= key_code <= wx.WXK_F24:
        return "F" + str(key_code - wx.WXK_F1 + 1)
    return _HOTKEY_KEY_NAMES.get(key_code, "")


def _hotkey_char_hook(event):
    try:
        key_code = event.GetUnicodeKey()
        if key_code == wx.WXK_NONE:
            key_code = event.GetKeyCode()
        mods = event.GetModifiers()
        parts = []
        if mods & wx.MOD_CONTROL:
            parts.append("Ctrl")
        if mods & wx.MOD_ALT:
            parts.append("Alt")
        if mods & wx.MOD_SHIFT:
            parts.append("Shift")
        name = _wx_key_name(key_code)
        if name:
            combo = "+".join(parts + [name])
            for accel, cb in list(_HOTKEY_BINDINGS):
                if accel == combo:
                    _safe_callback(cb)
                    return
    except Exception:
        pass
    event.Skip()


def _bind_hotkey_hook(win):
    if win is not None and _is_alive(win) and _HOTKEY_BINDINGS:
        _safe(win.Bind, wx.EVT_CHAR_HOOK, _hotkey_char_hook)


def hotkey(combo, callback):
    if _WEB is not None:
        return _WEB.hotkey(combo, callback)
    """Register an application-wide keyboard shortcut, e.g. HOTKEY("CTRL+S", sub)."""
    accel = _parse_hotkey_combo(combo)
    if not accel or not callable(callback):
        return False
    _HOTKEY_BINDINGS.append((accel, callback))
    for top in wx.GetTopLevelWindows():
        _bind_hotkey_hook(top)
    return True


HOTKEY = hotkey


class _GuiModule:
    """The ``gui`` name bound into the PyBASIC environment by ``run_gui``.

    Explicitly binds the core public API; ``__getattr__`` falls through to the
    matching module-level function so EVERY widget factory and lifecycle helper
    (label_text, button_on_click, editor_set_text, richtext_bold,
    datagrid_get_cell, ...) is accessible as ``gui.<name>`` without having to
    enumerate them here.
    """

    def __init__(self):
        # Core public API (preserved verbatim from the original gui.py).
        self.SHOW = _SHOW
        self.RUN = _RUN
        self.CLOSE = _CLOSE
        self.MSG = _MSG
        self.ASK = _ASK
        self.ERROR = _ERROR
        self.INPUT = _INPUT
        self.AWAIT = _AWAIT
        self.FOCUS = _FOCUS
        self.OPENFILE = openfile
        self.SAVEFILE = savefile
        self.ASK_INPUT = ask_input
        self.COLOR_DIALOG = COLOR_DIALOG
        self.FONT_DIALOG = font_dialog
        self.DIR_DIALOG = folder
        self.DATE_DIALOG = ask_date
        self.YES_NO = ask_yesno
        self.MULTILINE_INPUT = ask_multiline
        self.PASSWORD_INPUT = ask_password
        self.CHOICE_DIALOG = ask_choice
        self.NUMBER_INPUT = ask_number
        self.CANVAS_LINE = _CANVAS_LINE
        self.CANVAS_RECT = _CANVAS_RECT
        self.CANVAS_OVAL = _CANVAS_OVAL
        self.CANVAS_TEXT = _CANVAS_TEXT
        self.CANVAS_CLEAR = _CANVAS_CLEAR

    # Internal helpers exposed for the preprocessor's rewritten calls.
    def _CREATE(self, *args):
        return _CREATE(*args)

    def _SET(self, *args):
        return _SET(*args)

    def _ADD(self, *args):
        return _ADD(*args)

    def _ON(self, *args):
        return _ON(*args)

    def __getattr__(self, name):
        # Fall back to a module-level function/constant of the same name so the
        # full widget lifecycle helper surface is reachable as gui.<name>.
        mod = sys.modules[__name__]
        fn = getattr(mod, name, None)
        if fn is not None:
            return fn
        raise AttributeError(name)


_gui_instance = _GuiModule()


# ==================== MODULE-LEVEL PUBLIC API ====================
# `IMPORT gui` binds the *Python module* (per basic.py's _eval_import), so the
# public functions must also exist at module level for gui.SHOW(...) etc. to
# resolve.  These point at the same implementations the _GuiInstance exposes.
SHOW = _SHOW
RUN = _RUN
CLOSE = _CLOSE
MSG = _MSG
ASK = _ASK
ERROR = _ERROR
INPUT = _INPUT
AWAIT = _AWAIT
FOCUS = _FOCUS
CANVAS_LINE = _CANVAS_LINE
CANVAS_RECT = _CANVAS_RECT
CANVAS_OVAL = _CANVAS_OVAL
CANVAS_TEXT = _CANVAS_TEXT
CANVAS_CLEAR = _CANVAS_CLEAR

# Common-dialog aliases (same implementations the no-prefix builtins use).
FONT_DIALOG = font_dialog
DIR_DIALOG = folder
DATE_DIALOG = ask_date
YES_NO = ask_yesno
MULTILINE_INPUT = ask_multiline
PASSWORD_INPUT = ask_password
CHOICE_DIALOG = ask_choice
NUMBER_INPUT = ask_number

# The internal helpers (_CREATE, _SET, _ADD, _ON) are already module-level
# functions; the preprocessor's `gui._CREATE(...)` calls resolve to these.


# ==================== PREPROCESSOR ====================
class _FormBuilder:
    """Walk the PyBASIC source and rewrite CREATE blocks into gui._* calls.

    This is toolkit-independent: it only rewrites source text, so it is carried
    over verbatim from the original gui.py.  ``params_map`` lists the events
    whose ON-body may reference positional parameters; everything else emits a
    no-arg SUB (which is exactly how the original behaved).
    """

    def __init__(self, source, evaluator, env):
        self.source = source
        self.evaluator = evaluator
        self.env = env
        self.lines = source.splitlines()
        self.out = []
        self.i = 0
        self.stack = []
        self.in_handler = False   # True while inside an ON ... DO body
        self.window_count = 0
        self.handler_counter = 0

    def transform(self):
        while self.i < len(self.lines):
            line = self.lines[self.i]
            stripped = line.strip()

            # Inside an ON ... DO handler body: pass every line through
            # verbatim until END ON.  This is essential — otherwise a body
            # line like `clicks = clicks + 1` would be mis-rewritten as a
            # widget property SET (a latent bug in the original preprocessor,
            # which only worked for call-only bodies such as `gui.CLOSE(win)`).
            if self.in_handler:
                m = re.match(r"^(\s*)END\s+ON\s*$", line)
                if m:
                    self._emit_on_end(m.group(1))
                    self.in_handler = False
                    self.i += 1
                    continue
                self.out.append(line)
                self.i += 1
                continue

            m = re.match(r"^(\s*)CREATE\s+(\w+)\s+(\w+)\s*$", line)
            if m:
                indent, kind, wid = m.group(1), m.group(2), m.group(3)
                self._emit_create(indent, kind, wid)
                self.i += 1
                continue

            m = re.match(r"^(\s*)END\s+CREATE\s*$", line)
            if m:
                indent = m.group(1)
                self._emit_end_create(indent)
                self.i += 1
                continue

            # ---- top-level lifecycle keywords (only outside a CREATE block) ----
            if not self.stack:
                m = re.match(r"^(\s*)SHOW\s+(\w+)\s*$", line)
                if m:
                    self.out.append(f"{m.group(1)}gui.SHOW({m.group(2)!r})")
                    self.i += 1
                    continue
                m = re.match(r"^(\s*)RUN\s*$", line)
                if m:
                    self.out.append(f"{m.group(1)}gui.RUN()")
                    self.i += 1
                    continue

            if self.stack:
                m = re.match(r"^(\s*)([A-Za-z_]\w*)\s*=\s*(.+?)\s*$", line)
                if m:
                    indent, prop, value = m.group(1), m.group(2), m.group(3)
                    kind, wid = self.stack[-1]
                    if prop.upper() == "ON":
                        pass
                    else:
                        self._emit_set(indent, wid, prop, value)
                        self.i += 1
                        continue

                m = re.match(r"^(\s*)ON\s+(\w+)\s+DO\s*$", line)
                if m:
                    indent, event = m.group(1), m.group(2)
                    self._emit_on_begin(indent, event)
                    self.in_handler = True
                    self.i += 1
                    continue

                m = re.match(r"^(\s*)END\s+ON\s*$", line)
                if m:
                    indent = m.group(1)
                    self._emit_on_end(indent)
                    self.i += 1
                    continue

            self.out.append(line)
            self.i += 1

        return "\n".join(self.out)

    def _emit_create(self, indent, kind, wid):
        parent_id = self.stack[-1][1] if self.stack else None
        if parent_id is None:
            self.out.append(f"{indent}{wid} = gui._CREATE({kind!r}, {wid!r})")
        else:
            self.out.append(f"{indent}{wid} = gui._CREATE({kind!r}, {wid!r}, {parent_id!r})")
            self.out.append(f"{indent}gui._ADD({parent_id!r}, {wid!r})")
        self.stack.append((kind.upper(), wid))

    def _emit_end_create(self, indent):
        if self.stack:
            self.stack.pop()

    def _emit_set(self, indent, wid, prop, value):
        self.out.append(f"{indent}gui._SET({wid!r}, {prop!r}, {value})")

    def _emit_on_begin(self, indent, event):
        if not self.stack:
            return
        kind, wid = self.stack[-1]
        self.handler_counter += 1
        hid = f"_gui_handler_{self.handler_counter}__"
        ev_up = event.upper()
        params_map = {
            "CLICK_AT": ["x", "y"],
            "MOUSEMOVE": ["x", "y"],
            "RESIZE": ["w", "h"],
            "KEYDOWN": ["key"],
            "KEYUP": ["key"],
            "MOVE": ["x", "y"],
            "ACTIVATE": ["active"],
        }
        params = params_map.get(ev_up, [])
        param_str = ", ".join(params)
        self.out.append(f"{indent}SUB {hid}({param_str})")
        self._current_handler = {"hid": hid, "event": event, "wid": wid,
                                 "indent": indent, "started": True}

    def _emit_on_end(self, indent):
        if not hasattr(self, "_current_handler") or self._current_handler is None:
            return
        h = self._current_handler
        self.out.append(f"{indent}END SUB")
        self.out.append(f"{indent}gui._ON({h['wid']!r}, {h['event']!r}, {h['hid']})")
        self._current_handler = None


def preprocess(source, evaluator, env):
    """Transform CREATE blocks in `source` into gui._* calls."""
    builder = _FormBuilder(source, evaluator, env)
    return builder.transform()


# ==================== RUN ====================
def _script_wants_web(filename):
    """A script whose name is tagged with a trailing 'w' (todow.txt,
    notepadw.bas, ...) is designed for the webgui; run it there unless the
    user explicitly chose a backend via PYBASIC_GUI."""
    if (_env_get("PYBASIC_GUI", "") or "").strip():
        return False
    stem = os.path.splitext(os.path.basename(str(filename or "")))[0].lower()
    return len(stem) > 1 and stem.endswith("w")


def run_gui(source, filename="<gui>"):
    """Parse + run a PyBASIC GUI script with CREATE preprocessing.

    Set PYBASIC_GUI=web (or pass --web to gui.py) to run the same script in a
    browser (WebView2/Chrome/Edge) instead of wx — see webgui.py.  A 'w'
    filename tag (todow.txt, idew.txt, notepadw.txt, ...) selects the web
    backend automatically.
    """
    backend = (_env_get("PYBASIC_GUI", "") or "").strip().lower()
    if not backend and _script_wants_web(filename):
        backend = "web"
    if backend == "nice":
        import nice
        return nice.run_nice_gui(
            source, filename=filename,
            open_browser=(_env_get("PYBASIC_WEB_OPEN", "1") != "0"),
            block=(_env_get("PYBASIC_WEB_BLOCK", "1") != "0"))
    if backend in ("web", "webview", "html"):
        import webgui
        return webgui.run_web_gui(
            source, filename=filename,
            open_browser=(_env_get("PYBASIC_WEB_OPEN", "1") != "0"),
            block=(_env_get("PYBASIC_WEB_BLOCK", "1") != "0"))
    return _run_gui_common(source, filename)


def _run_gui_common(source, filename="<gui>"):
    """The wx-backend implementation of run_gui (also used by webgui)."""
    global _evaluator, _env

    # Relative paths (saves, data files) resolve next to the script.
    basic._chdir_to_script(filename)

    # 1. Reset global state (both the original dicts and the wx registry).
    _windows.clear()
    _widgets.clear()
    _handlers.clear()
    reset_module_state()

    # 2. Make sure the wx.App + DPI awareness are in place before any CREATE.
    if _WEB is None:
        _enable_dpi_awareness()
        _ensure_app()

    # 3. Build the evaluator and bind `gui` in the global env.
    if _WEB is not None:
        _evaluator = basic.Evaluator()
        _evaluator.global_env.variables["gui"] = _gui_instance
        for _name in ("MSG", "ASK", "CLOSE", "SHOW", "RUN", "INPUT", "AWAIT", "ERROR", "HOTKEY",
                      "OPENFILE", "SAVEFILE", "ASK_INPUT", "COLOR_DIALOG",
                      "FONT_DIALOG", "DIR_DIALOG", "DATE_DIALOG", "YES_NO",
                      "MULTILINE_INPUT", "PASSWORD_INPUT", "CHOICE_DIALOG", "NUMBER_INPUT"):
            _evaluator.global_env.variables[_name] = getattr(_gui_instance, _name)
        return _run_gui_common_exec(source, filename)
    try:
        def _dispatch(fn, *a):
            # When an event loop is pumping, marshal to the GUI thread.
            # Before the loop starts (or between loops) nothing would ever
            # deliver a CallAfter, so run the callback inline instead.
            try:
                loop_active = wx.EventLoopBase.GetActive() is not None
            except (RuntimeError, Exception):
                loop_active = False
            if loop_active:
                wx.CallAfter(lambda: _safe(fn, *a))
            else:
                _safe(fn, *a)
        basic.set_main_thread_dispatch(_dispatch)
    except AttributeError:
        pass
    _evaluator = basic.Evaluator()
    _evaluator.global_env.variables["gui"] = _gui_instance
    # Expose the common action helpers as no-prefix builtins so event handlers
    # can write MSG(...) / ASK(...) / CLOSE(win) instead of gui.MSG(...) etc.
    for _name in ("MSG", "ASK", "CLOSE", "SHOW", "RUN", "INPUT", "AWAIT", "ERROR", "HOTKEY",
                  "OPENFILE", "SAVEFILE", "ASK_INPUT", "COLOR_DIALOG",
                  "FONT_DIALOG", "DIR_DIALOG", "DATE_DIALOG", "YES_NO",
                  "MULTILINE_INPUT", "PASSWORD_INPUT", "CHOICE_DIALOG", "NUMBER_INPUT"):
        _evaluator.global_env.variables[_name] = getattr(_gui_instance, _name)

    return _run_gui_common_exec(source, filename)


def _run_gui_common_exec(source, filename="<gui>"):
    """Preprocess + parse + execute (both backends)."""
    global _env
    # 4. Preprocess the source (CREATE -> _CREATE calls).
    rewritten = preprocess(source, _evaluator, _evaluator.global_env)

    # 5. Parse + exec.
    lexer = basic.Lexer(rewritten, filename)
    tokens = lexer.tokenize()
    parser = basic.Parser(tokens, filename, rewritten)
    stmts = parser.parse()

    env = basic.Environment(parent=_evaluator.global_env)
    _env = env
    _evaluator._script_env = env

    try:
        defs, rest = basic.hoist_definitions(stmts)
        _evaluator._execute_block(defs, env)
        _evaluator._execute_block(rest, env)
    except basic.ReturnSignal:
        pass

    return _evaluator


def run_file(path):
    with open(path, "r", encoding="utf-8") as f:
        source = f.read()
    return run_gui(source, filename=path)


def main():
    _enable_dpi_awareness()
    args = list(sys.argv[1:])
    jit_requested = "--jit" in args
    if "--web" in args:
        os.environ["PYBASIC_GUI"] = "web"
        args.remove("--web")
    args = [a for a in args if a != "--jit"]
    if not args:
        print("Usage: python gui.py [--jit] <script.pyb>", file=sys.stderr)
        sys.exit(2)
    if jit_requested:
        print("note: --jit does not apply to GUI-dialect scripts; running interpreted",
              file=sys.stderr)
    path = args[0]
    try:
        source = open(path, "r", encoding="utf-8").read()
    except OSError as e:
        print(f"Cannot read file: {e}", file=sys.stderr)
        sys.exit(1)

    # Scripts that IMPORT gui go through the CREATE preprocessor; plain
    # PyBASIC scripts are handed off to basic.py.
    if "IMPORT gui" in source or "IMPORT GUI" in source:
        try:
            run_gui(source, filename=path)
        except Exception as e:
            print(f"GUI error: {e}", file=sys.stderr)
            traceback.print_exc()
            sys.exit(1)
    else:
        try:
            basic.run_source(source, filename=path)
        except Exception as e:
            print(f"Error: {e}", file=sys.stderr)
            traceback.print_exc()
            sys.exit(1)


if __name__ == "__main__":
    main()








