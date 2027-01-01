"""A tiny stateless-enough mock of wxPython for headless testing.

Lets gui.py programs (and examples/test.bas) run in CI or a sandbox with
no display and no wxPython installed:

    import sys
    sys.path.insert(0, "tools")      # before importing gui
    import mockwx                    # installs fake wx + submodules
    import gui
    gui.run_gui(open("examples/ide.txt").read(), filename="examples/ide.txt")

Stateful where it matters (text, selections, items, trees, grids,
splitters, toolbars, statusbars); anything unknown degrades to a no-op.
Import this BEFORE gui/wx.
"""
import sys, types, itertools


class _Call:
    def __call__(self, *a, **k): return Auto()
    def __repr__(self): return "<mock-call>"


class Auto:
    def __init__(self, *a, **k): pass
    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        if name in ("width", "height", "x", "y"):
            return 0
        v = _Call()
        object.__setattr__(self, name, v)
        return v
    def __call__(self, *a, **k): return Auto()
    def __int__(self): return 0
    def __float__(self): return 1.0
    def __str__(self): return ""
    def __repr__(self): return "<mock>"
    def __iter__(self): return iter(())
    def __bool__(self): return True
    def __add__(s, o): return 0
    __radd__ = __add__
    def __sub__(s, o): return 0
    __rsub__ = __sub__
    def __mul__(s, o): return 0
    __rmul__ = __mul__
    def __truediv__(s, o): return 0.0
    __rtruediv__ = __truediv__
    def __floordiv__(s, o): return 0
    def __mod__(s, o): return 0
    def __or__(s, o): return 0
    __ror__ = __or__
    def __and__(s, o): return 0
    def __xor__(s, o): return 0
    def __invert__(s): return 0
    def __neg__(s): return 0
    def __lt__(s, o): return False
    def __le__(s, o): return False
    def __gt__(s, o): return False
    def __ge__(s, o): return False
    def __eq__(s, o): return False
    def __getitem__(s, i): return Auto()
    def __setitem__(s, i, v): pass
    def __contains__(s, v): return False
    def __len__(self): return 0


class _Stub:
    """Catch-all: any missing method becomes a no-op returning 0."""
    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return lambda *a, **k: 0


class Colour(Auto):
    def __init__(self, *a, **k):
        self.__dict__["_rgb"] = tuple(int(v) for v in a[:3]) if a else (255, 255, 255)
    def IsOk(self): return True
    def Red(self): return self._rgb[0]
    def Green(self): return self._rgb[1]
    def Blue(self): return self._rgb[2]
    def Get(self): return self._rgb

class ColourData(Auto):
    def GetColour(self): return Colour(0, 0, 0)
    def SetColour(self, *a): pass

class Bitmap(Auto):
    def IsOk(self): return True

class Image(Auto):
    def IsOk(self): return True
    def GetWidth(self): return 100
    def GetHeight(self): return 100
    def ConvertToBitmap(self): return Bitmap()

class Font(Auto): pass
class Icon(Auto): pass

_idc = itertools.count(5100)
def NewIdRef(*a): return next(_idc)

def CallAfter(fn, *a, **k):
    if callable(fn):
        fn(*a, **k)

class _Evt:
    def __init__(self, **kw): self.__dict__.update(kw)
    def Skip(self, *a): pass
    def GetEventObject(self): return Auto()
    def GetSelection(self): return 0
    def GetString(self): return ""
    def GetPosition(self): return 0
    def GetInt(self): return 0
    def GetIndex(self): return 0
    def GetColumn(self): return 0
    def GetKeyCode(self): return 0
    def GetKey(self): return 0
    def GetUnicodeKey(self): return 0
    def ControlDown(self): return False
    def ShiftDown(self): return False
    def AltDown(self): return False
    def CmdDown(self): return False
    def Veto(self): pass
    def Allow(self): pass
    def GetId(self): return 0

class EvtHandler:
    def __init__(self, *a, **k): pass
    def Bind(self, *a, **k): pass
    def Unbind(self, *a, **k): return True
    def GetEventHandler(self): return self
    def Connect(self, *a): pass
    def CallAfter(self, fn, *a):
        if callable(fn):
            fn(*a)


class Size(Auto):
    def __init__(self, w=0, h=0):
        self.__dict__["width"] = int(w)
        self.__dict__["height"] = int(h)
    def GetWidth(self): return self.__dict__["width"]
    def GetHeight(self): return self.__dict__["height"]
    def SetWidth(self, w): self.__dict__["width"] = int(w)
    def SetHeight(self, h): self.__dict__["height"] = int(h)
    def __iter__(self): return iter((self.__dict__["width"], self.__dict__["height"]))

class Point(Auto):
    def __init__(self, x=0, y=0):
        self.__dict__["x"] = int(x)
        self.__dict__["y"] = int(y)
    def GetX(self): return self.__dict__["x"]
    def GetY(self): self.__dict__["y"]

class Rect(Auto):
    def __init__(self, x=0, y=0, w=0, h=0):
        self.__dict__.update({"x": x, "y": y, "width": w, "height": h})
    def GetX(self): return self.__dict__["x"]
    def GetY(self): return self.__dict__["y"]
    def GetWidth(self): return self.__dict__["width"]
    def GetHeight(self): return self.__dict__["height"]


class Window(EvtHandler):
    def __init__(self, *a, **k):
        if a and hasattr(a[0], "__dict__") and not isinstance(a[0], (int, float, str)):
            self.__dict__["_parent"] = a[0]
        self.__dict__.setdefault("_id", 0)
    def IsShown(self): return not self.__dict__.get("_destroyed", False)
    def Show(self, on=True): return not self.__dict__.get("_destroyed", on)
    def Hide(self): return True
    def SetSize(self, *a, **k): pass
    def GetSize(self): return Size(800, 600)
    def SetPosition(self, *a): pass
    def GetPosition(self): return Point(0, 0)
    def GetClientSize(self): return Size(780, 560)
    def SetMinSize(self, *a): pass
    def SetMaxSize(self, *a): pass
    def GetMinSize(self): return Size(0, 0)
    def GetBestSize(self): return Size(100, 24)
    def Layout(self): return True
    def Fit(self): pass
    def FitInside(self): pass
    def SetSizer(self, s): self.__dict__["_sizer"] = s
    def GetSizer(self): return self.__dict__.get("_sizer")
    def SetSizerAndFit(self, s): self.__dict__["_sizer"] = s
    def Refresh(self, *a, **k): pass
    def Update(self): pass
    def SetToolTip(self, *a): pass
    def SetToolTipString(self, *a): pass
    def SetForegroundColour(self, *a): pass
    def SetBackgroundColour(self, *a): pass
    def SetOwnBackgroundColour(self, *a): pass
    def GetForegroundColour(self): return Colour(0, 0, 0)
    def GetBackgroundColour(self): return Colour(255, 255, 255)
    def SetFont(self, *a): pass
    def GetFont(self): return Font()
    def SetCursor(self, *a): pass
    def GetParent(self): return self.__dict__.get("_parent")
    def GetTopLevelParent(self):
        p = self.__dict__.get("_parent")
        seen = 0
        while isinstance(p, Window) and seen < 50:
            if isinstance(p, Frame):
                return p
            nxt = p.__dict__.get("_parent")
            if nxt is None:
                return p
            p = nxt
            seen += 1
        return self
    def Reparent(self, new):
        self.__dict__["_parent"] = new
        return True
    def GetId(self): return self.__dict__.get("_id", 0)
    def SetId(self, i): self.__dict__["_id"] = int(i)
    def Freeze(self): pass
    def Thaw(self): pass
    def ClientToScreen(self, *a): return Point(0, 0)
    def ScreenToClient(self, *a): return Point(0, 0)
    def GetScreenPosition(self): return Point(0, 0)
    def GetScreenRect(self): return Rect(0, 0, 100, 24)
    def SetScrollbar(self, *a): pass
    def GetScrollPos(self, *a): return 0
    def SetFocus(self): pass
    def SetFocusFromKbd(self): pass
    def HasFocus(self): return True
    def Enable(self, on=True): self.__dict__["_enabled"] = bool(on)
    def Disable(self): self.__dict__["_enabled"] = False
    def IsEnabled(self): return self.__dict__.get("_enabled", True)
    def GetWindowStyleFlag(self): return 0
    def SetWindowStyleFlag(self, *a): pass
    def SetDropTarget(self, t): self.__dict__["_drop"] = t
    def GetDropTarget(self): return self.__dict__.get("_drop")
    def DragAcceptFiles(self, *a): pass
    def SetBackgroundStyle(self, style): pass
    def Navigate(self, *a): pass
    def IsBeingDeleted(self): return self.__dict__.get("_destroyed", False)
    def Destroy(self, *a, **k):
        self.__dict__["_destroyed"] = True
        return True
    def Close(self, *a, **k):
        self.__dict__["_destroyed"] = True
        return True


class TopLevelWindow(Window): pass

class Frame(TopLevelWindow):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.__dict__["_title"] = ""
    def SetTitle(self, t): self.__dict__["_title"] = str(t)
    def GetTitle(self): return self.__dict__["_title"]
    def GetTopLevelParent(self): return self
    def CreateToolBar(self, *a, **k):
        tb = ToolBar()
        self.__dict__["_tb"] = tb
        return tb
    def GetToolBar(self): return self.__dict__.get("_tb")
    def SetToolBar(self, tb): self.__dict__["_tb"] = tb
    def CreateStatusBar(self, *a, **k):
        sb = StatusBar()
        self.__dict__["_sb"] = sb
        return sb
    def GetStatusBar(self): return self.__dict__.get("_sb")
    def SetStatusBar(self, sb): self.__dict__["_sb"] = sb
    def SetMenuBar(self, mb): self.__dict__["_mb"] = mb
    def GetMenuBar(self): return self.__dict__.get("_mb")
    def SetStatusText(self, t, i=0):
        sb = self.__dict__.get("_sb")
        if sb:
            sb.SetStatusText(t, i)
    def Maximize(self, *a): pass
    def Iconize(self, *a): pass
    def IsMaximized(self): return False
    def Raise(self): pass
    def Lower(self): pass
    def Centre(self, *a): pass
    def Center(self, *a): pass
    def CentreOnScreen(self, *a): pass
    def CenterOnParent(self, *a): pass
    def CentreOnParent(self, *a): pass
    def RequestUserAttention(self, *a): pass
    def SendSizeEvent(self, *a): pass
    def SetIcon(self, *a): pass

class Dialog(TopLevelWindow):
    def ShowModal(self): return 5100
    def EndModal(self, *a): pass

class Panel(Window): pass
class Control(Window): pass

class Button(Control):
    def SetLabel(self, t): self.__dict__["_label"] = str(t)
    def GetLabel(self): return self.__dict__.get("_label", "")
    def SetDefault(self): pass

class ToggleButton(Button):
    def SetValue(self, v): self.__dict__["_checked"] = bool(v)
    def GetValue(self): return bool(self.__dict__.get("_checked", False))

class MockDateTime:
    def __init__(self, *a, **k):
        self.__dict__["_d"] = {"y": 1900, "mo": 0, "d": 1, "h": 0, "mi": 0, "s": 0}
    def Set(self, day=1, month=0, year=1900, hour=0, minute=0, second=0, *a):
        self.__dict__["_d"] = {"y": int(year), "mo": int(month), "d": int(day),
                               "h": int(hour), "mi": int(minute), "s": int(second)}
        return self
    @property
    def Year(self): return self.__dict__["_d"]["y"]
    @property
    def Month(self): return self.__dict__["_d"]["mo"]
    @property
    def Day(self): return self.__dict__["_d"]["d"]
    @property
    def Hour(self): return self.__dict__["_d"]["h"]
    @property
    def Minute(self): return self.__dict__["_d"]["mi"]
    @property
    def Second(self): return self.__dict__["_d"]["s"]
    def Format(self, fmt="%c"):
        d = self.__dict__["_d"]
        return (fmt.replace("%Y", "%04d" % d["y"]).replace("%m", "%02d" % (d["mo"] + 1))
                   .replace("%d", "%02d" % d["d"]).replace("%H", "%02d" % d["h"])
                   .replace("%M", "%02d" % d["mi"]).replace("%S", "%02d" % d["s"]))
    def __str__(self): return self.Format("%Y-%m-%d %H:%M:%S")

class TimePickerCtrl(Control):
    def __init__(self, *a, **k): self.__dict__["_t"] = (0, 0, 0)
    def GetTime(self): return self.__dict__["_t"]
    def SetTime(self, h, m, s=0): self.__dict__["_t"] = (int(h), int(m), int(s))
    def GetValue(self): return MockDateTime().Set(1, 0, 1900, *self.__dict__["_t"])
    def SetValue(self, dt): self.SetTime(dt.Hour, dt.Minute, dt.Second)

class CalendarCtrl(Control):
    def __init__(self, *a, **k): self.__dict__["_date"] = MockDateTime().Set(1, 0, 1900)
    def GetDate(self): return self.__dict__["_date"]
    def SetDate(self, dt): self.__dict__["_date"] = dt

class StaticText(Control):
    def __init__(self, *a, **k): self.__dict__["_label"] = ""
    def SetLabel(self, t): self.__dict__["_label"] = str(t)
    def GetLabel(self): return self.__dict__["_label"]
    def Wrap(self, *a): pass

class TextCtrl(Control):
    def __init__(self, *a, **k): self.__dict__["_value"] = ""
    def SetValue(self, v): self.__dict__["_value"] = str(v)
    def GetValue(self): return self.__dict__["_value"]
    def ChangeValue(self, v): self.__dict__["_value"] = str(v)
    def AppendText(self, v): self.__dict__["_value"] += str(v)
    def WriteText(self, v): self.__dict__["_value"] += str(v)
    def Clear(self): self.__dict__["_value"] = ""
    def SetEditable(self, on=True): self.__dict__["_editable"] = bool(on)
    def IsEditable(self): return self.__dict__.get("_editable", True)
    def SetInsertionPoint(self, *a): pass
    def GetInsertionPoint(self): return 0
    def SetSelection(self, *a): pass
    def SelectAll(self): pass
    def DiscardEdits(self): pass
    def IsModified(self): return False
    def MarkDirty(self): pass
    def GetRange(self, a, b): return self.__dict__["_value"][a:b]

class SearchCtrl(TextCtrl):
    def SetDescriptiveText(self, t): self.__dict__["_hint"] = str(t)
    def ShowSearchButton(self, *a): pass
    def SetCancelButtonVisible(self, *a): pass

class CheckBox(Control):
    def __init__(self, *a, **k): self.__dict__["_checked"] = False
    def SetValue(self, v): self.__dict__["_checked"] = bool(v)
    def GetValue(self): return bool(self.__dict__["_checked"])
    def IsChecked(self): return bool(self.__dict__["_checked"])
    def SetLabel(self, t): self.__dict__["_label"] = str(t)
    def GetLabel(self): return self.__dict__.get("_label", "")

class RadioButton(CheckBox):
    def Set(self, v): self.__dict__["_checked"] = bool(v)

class _ItemsMixin:
    def _get_items(self): return self.__dict__.setdefault("_items", [])
    def GetCount(self): return len(self._get_items())
    def IsEmpty(self): return len(self._get_items()) == 0
    def GetString(self, i):
        items = self._get_items()
        return items[i] if 0 <= i < len(items) else ""
    def Set(self, items):
        self.__dict__["_items"] = [str(x) for x in items]
        self.__dict__["_sel"] = -1
    def FindString(self, s, *a):
        items = self._get_items()
        return items.index(str(s)) if str(s) in items else -1
    def GetStringSelection(self):
        i = self.GetSelection()
        items = self._get_items()
        return items[i] if 0 <= i < len(items) else ""
    def SetStringSelection(self, s):
        i = self.FindString(s)
        if i >= 0:
            self.SetSelection(i)
        return i >= 0
    def Clear(self):
        self.__dict__["_items"] = []
        self.__dict__["_sel"] = -1
    def Delete(self, i):
        items = self._get_items()
        if 0 <= i < len(items):
            items.pop(i)
    def Append(self, item, *a):
        items = self._get_items()
        if isinstance(item, (list, tuple)):
            items.extend(str(x) for x in item)
            return len(items) - 1
        items.append(str(item))
        return len(items) - 1
    def Insert(self, item, pos, *a):
        items = self._get_items()
        items.insert(int(pos), str(item))
        return int(pos)
    def GetStrings(self): return list(self._get_items())

class Choice(_ItemsMixin, Control):
    def __init__(self, *a, **k):
        self.__dict__["_items"] = []
        self.__dict__["_sel"] = -1
    def GetSelection(self): return self.__dict__["_sel"]
    def SetSelection(self, i):
        n = len(self._get_items())
        self.__dict__["_sel"] = int(i) if -1 <= int(i) < n else -1
    def Select(self, i): self.SetSelection(i)

class ComboBox(Choice):
    def GetValue(self):
        i = self.GetSelection()
        items = self._get_items()
        if 0 <= i < len(items):
            return items[i]
        return self.__dict__.get("_text", "")
    def SetValue(self, v):
        self.__dict__["_text"] = str(v)
        self.__dict__["_sel"] = self.FindString(v)
    def ChangeValue(self, v): self.SetValue(v)
    def SetEditable(self, on=True): pass

class ListBox(_ItemsMixin, Control):
    def __init__(self, *a, **k):
        self.__dict__["_items"] = []
        self.__dict__["_sel"] = -1
    def GetSelection(self): return self.__dict__["_sel"]
    def SetSelection(self, i):
        n = len(self._get_items())
        self.__dict__["_sel"] = int(i) if -1 <= int(i) < n else -1
    def Select(self, i): self.SetSelection(i)
    def GetSelections(self):
        i = self.GetSelection()
        return [i] if i >= 0 else []
    def SetFirstItem(self, *a): pass
    def Deselect(self, *a): pass

class CheckListBox(ListBox):
    def IsChecked(self, i): return False
    def Check(self, i, on=True): pass

class SpinCtrl(Control):
    def __init__(self, *a, **k): self.__dict__["_value"] = 0
    def SetValue(self, v): self.__dict__["_value"] = int(v)
    def GetValue(self): return int(self.__dict__["_value"])
    def SetRange(self, *a): pass
    def SetMin(self, v): self.__dict__["_min"] = v
    def SetMax(self, v): self.__dict__["_max"] = v
    def GetMin(self): return self.__dict__.get("_min", 0)
    def GetMax(self): return self.__dict__.get("_max", 100)
    def SetIncrement(self, v): self.__dict__["_inc"] = v
    def GetIncrement(self): return self.__dict__.get("_inc", 1)

class SpinCtrlDouble(SpinCtrl):
    def GetValue(self): return float(self.__dict__["_value"])
    def SetValue(self, v): self.__dict__["_value"] = float(v)
    def SetDigits(self, *a): pass

class Slider(Control):
    def __init__(self, *a, **k): self.__dict__["_value"] = 0
    def SetValue(self, v): self.__dict__["_value"] = int(v)
    def GetValue(self): return int(self.__dict__["_value"])
    def SetRange(self, *a): pass
    def SetMin(self, v): self.__dict__["_min"] = v
    def SetMax(self, v): self.__dict__["_max"] = v
    def GetMin(self): return self.__dict__.get("_min", 0)
    def GetMax(self): return self.__dict__.get("_max", 100)
    def SetLineSize(self, *a): pass
    def SetPageSize(self, *a): pass

class Gauge(Control):
    def __init__(self, *a, **k): self.__dict__["_value"] = 0
    def SetValue(self, v): self.__dict__["_value"] = int(v)
    def GetValue(self): return int(self.__dict__["_value"])
    def SetRange(self, r): self.__dict__["_range"] = int(r)
    def GetRange(self): return self.__dict__.get("_range", 100)
    def Pulse(self): pass

class StaticBitmap(Control):
    def SetBitmap(self, *a): pass
    def GetBitmap(self): return Bitmap()

class StaticLine(Control): pass
class StaticBox(Window):
    def SetLabel(self, label):
        self.__dict__["_label"] = str(label)
    def GetLabel(self):
        return self.__dict__.get("_label", "")
class HyperlinkCtrl(Control):
    def SetURL(self, u): self.__dict__["_url"] = str(u)
    def GetURL(self): return self.__dict__.get("_url", "")
    def GetLabel(self): return self.__dict__.get("_label", "")

class ScrolledWindow(Window):
    def SetScrollRate(self, *a): pass
    def SetScrollbars(self, *a): pass
    def Scroll(self, *a): pass
    def SetupScrolling(self, scroll_x=True, scroll_y=True, **k): pass

class SplitterWindow(Window):
    def SplitVertically(self, l, r, pos=0):
        self.__dict__["_panes"] = [l, r]
        self.__dict__["_sash"] = int(pos)
        return True
    def SplitHorizontally(self, t, b, pos=0):
        self.__dict__["_panes"] = [t, b]
        self.__dict__["_sash"] = int(pos)
        return True
    def SetSashGravity(self, g): self.__dict__["_grav"] = float(g)
    def GetSashGravity(self): return self.__dict__.get("_grav", 0.0)
    def SetMinimumPaneSize(self, px): self.__dict__["_minpane"] = int(px)
    def GetMinimumPaneSize(self): return self.__dict__.get("_minpane", 0)
    def SetSashPosition(self, px): self.__dict__["_sash"] = int(px); return int(px)
    def GetSashPosition(self): return self.__dict__.get("_sash", 0)
    def IsSplit(self): return "_panes" in self.__dict__
    def Unsplit(self, *a): self.__dict__.pop("_panes", None)
    def Initialize(self, w): self.__dict__.pop("_panes", None)

class Notebook(Control):
    def __init__(self, *a, **k):
        self.__dict__["_pages"] = []
        self.__dict__["_titles"] = []
        self.__dict__["_sel"] = 0
    def AddPage(self, page, title, select=False, *a):
        self.__dict__["_pages"].append(page)
        self.__dict__["_titles"].append(str(title))
        if select: self.__dict__["_sel"] = len(self.__dict__["_pages"]) - 1
        return True
    def InsertPage(self, i, page, title, select=False, *a):
        self.__dict__["_pages"].insert(int(i), page)
        self.__dict__["_titles"].insert(int(i), str(title))
        if select: self.__dict__["_sel"] = int(i)
        return True
    def RemovePage(self, i):
        if 0 <= i < len(self.__dict__["_pages"]):
            self.__dict__["_pages"].pop(i)
            self.__dict__["_titles"].pop(i)
        return True
    def DeletePage(self, i): return self.RemovePage(i)
    def GetPageCount(self): return len(self.__dict__["_pages"])
    def GetSelection(self): return self.__dict__["_sel"]
    def SetSelection(self, i): self.__dict__["_sel"] = int(i); return i
    def ChangeSelection(self, i): return self.SetSelection(i)
    def GetPageText(self, i): return self.__dict__["_titles"][i]
    def SetPageText(self, i, t): self.__dict__["_titles"][i] = str(t)
    def GetPage(self, i): return self.__dict__["_pages"][i]
    def AdvanceSelection(self, *a): pass

class StatusBar(Window):
    def __init__(self, *a, **k):
        self.__dict__["_texts"] = {}
        self.__dict__["_fields"] = 1
        self.__dict__["_widths"] = []
    def SetStatusText(self, text, i=0): self.__dict__["_texts"][int(i)] = str(text)
    def GetStatusText(self, i=0): return self.__dict__["_texts"].get(int(i), "")
    def SetLabel(self, t): self.SetStatusText(t)
    def GetLabel(self): return self.GetStatusText()
    def SetFieldsCount(self, n, *a): self.__dict__["_fields"] = int(n)
    def GetFieldsCount(self): return self.__dict__["_fields"]
    def SetStatusWidths(self, widths): self.__dict__["_widths"] = list(widths)
    def GetStatusWidths(self): return list(self.__dict__["_widths"])
    def SetStatusStyles(self, styles): self.__dict__["_styles"] = list(styles)
    def PushStatusText(self, t, i=0): pass
    def PopStatusText(self, *a): pass

class ToolBar(Window):
    def __init__(self, *a, **k):
        self.__dict__["_tools"] = []
        self.__dict__["_controls"] = []
        self.__dict__["_labels"] = {}
    def AddTool(self, mid, label, bmp, tip="", *a, **k):
        self.__dict__["_tools"].append((mid, str(label)))
        return None
    def AddCheckTool(self, mid, label, b1, b2, tip="", *a, **k):
        self.__dict__["_tools"].append((mid, str(label)))
    def AddRadioTool(self, mid, label, b1, b2, tip="", *a, **k):
        self.__dict__["_tools"].append((mid, str(label)))
    def SetToolNormalBitmap(self, mid, bmp):
        self.__dict__["_bitmaps"] = self.__dict__.get("_bitmaps", {})
        self.__dict__["_bitmaps"][mid] = bmp
    def Realize(self): return True
    def AddControl(self, w):
        self.__dict__["_controls"].append(w)
        return True
    def AddSeparator(self): pass
    def Realize(self): pass
    def GetToolsCount(self): return len(self.__dict__["_tools"])
    def SetToolBitmapSize(self, *a): pass
    def EnableTool(self, mid, on=True): pass
    def ToggleTool(self, mid, on=True): pass
    def FindById(self, mid): return None
    def SetToolLabel(self, mid, label):
        self.__dict__["_labels"][mid] = str(label)
    def SetToolLongLabel(self, mid, label):
        self.__dict__["_labels"][mid] = str(label)
        return True
    def GetToolLabel(self, mid):
        return self.__dict__["_labels"].get(mid, "")

class MenuItem(Auto):
    def __init__(self, mid=0, text="", kind="item"):
        self.__dict__.update({"_mid": mid, "_text": text, "_kind": kind,
                              "_checked": False, "_enabled": True})
    def GetId(self): return self.__dict__["_mid"]
    def GetItemLabelText(self): return self.__dict__["_text"]
    def GetLabel(self): return self.__dict__["_text"]
    def GetText(self): return self.__dict__["_text"]
    def SetItemLabel(self, t): self.__dict__["_text"] = str(t)
    def SetText(self, t): self.__dict__["_text"] = str(t)
    def SetLabel(self, t): self.__dict__["_text"] = str(t)
    def Check(self, on=True): self.__dict__["_checked"] = bool(on)
    def IsChecked(self): return self.__dict__["_checked"]
    def Enable(self, on=True): self.__dict__["_enabled"] = bool(on)
    def IsEnabled(self): return self.__dict__["_enabled"]
    def IsSeparator(self): return self.__dict__["_kind"] == "sep"
    def GetKind(self): return self.__dict__["_kind"]
    def GetHelp(self): return ""
    def SetBitmap(self, *a): pass
    def GetBitmap(self): return Bitmap()

class AcceleratorEntry:
    def __init__(self, *a, **k):
        self.__dict__["_spec"] = ""
    def FromString(self, spec):
        self.__dict__["_spec"] = str(spec)
        return True
    def ToString(self):
        return self.__dict__.get("_spec", "")

class Menu(EvtHandler):
    def __init__(self, *a, **k):
        self.__dict__["_items"] = []
    def Append(self, mid, text, help="", kind=0):
        it = MenuItem(mid, str(text))
        self.__dict__["_items"].append(it)
        return it
    def AppendSeparator(self):
        it = MenuItem(-1, "---", "sep")
        self.__dict__["_items"].append(it)
        return it
    def AppendCheckItem(self, mid, text, help=""):
        it = MenuItem(mid, str(text), "check")
        self.__dict__["_items"].append(it)
        return it
    def AppendRadioItem(self, mid, text, help=""):
        it = MenuItem(mid, str(text), "radio")
        self.__dict__["_items"].append(it)
        return it
    def AppendSubMenu(self, sub, text, help=""):
        it = MenuItem(-2, str(text), "sub")
        it.__dict__["_submenu"] = sub
        self.__dict__["_items"].append(it)
        return it
    def GetMenuItems(self): return list(self.__dict__["_items"])
    def GetMenuItemCount(self): return len(self.__dict__["_items"])
    def FindItem(self, arg, *a):
        if isinstance(arg, str):
            for it in self.__dict__["_items"]:
                if it.GetItemLabelText() == arg or it.GetText() == arg:
                    return it.GetId()
            return None
        for it in self.__dict__["_items"]:
            if it.GetId() == arg:
                return it
        return None
    def FindItemByPosition(self, i):
        items = self.__dict__["_items"]
        return items[i] if 0 <= i < len(items) else None
    def FindItemById(self, mid):
        for it in self.__dict__["_items"]:
            if it.GetId() == mid:
                return it
        return None
    def Delete(self, item):
        if isinstance(item, int):
            it = self.FindItemById(item)
            if it is None:
                raise RuntimeError("mock: invalid menu item id")
            item = it
        self.__dict__["_items"].remove(item)
    def Remove(self, item): return self.Delete(item)
    def RemoveItem(self, item): return self.Delete(item)
    def Clear(self): self.__dict__["_items"] = []
    def GetTitle(self): return ""
    def SetTitle(self, *a): pass

class MenuBar(EvtHandler):
    def __init__(self, *a, **k):
        self.__dict__["_menus"] = []
        self.__dict__["_titles"] = []
    def Append(self, menu, title):
        self.__dict__["_menus"].append(menu)
        self.__dict__["_titles"].append(str(title))
    def Insert(self, i, menu, title):
        self.__dict__["_menus"].insert(int(i), menu)
        self.__dict__["_titles"].insert(int(i), str(title))
        return int(i)
    def GetMenuCount(self): return len(self.__dict__["_menus"])
    def GetMenu(self, i):
        menus = self.__dict__["_menus"]
        return menus[i] if 0 <= i < len(menus) else None
    def FindMenu(self, title):
        titles = self.__dict__["_titles"]
        return titles.index(str(title)) if str(title) in titles else -1
    def Replace(self, i, menu, title):
        self.__dict__["_menus"][i] = menu
        self.__dict__["_titles"][i] = str(title)
    def Remove(self, i):
        menus = self.__dict__["_menus"]
        return menus.pop(i) if 0 <= i < len(menus) else None
    def GetMenuLabel(self, i):
        titles = self.__dict__["_titles"]
        return titles[i] if 0 <= i < len(titles) else ""
    def SetMenuLabel(self, i, t):
        self.__dict__["_titles"][i] = str(t)
    def EnableTop(self, i, on=True): pass
    def IsEnabled(self, *a): return True
    def Enable(self, *a): pass


# ---------------- trees ----------------
class TreeItemId:
    _ids = itertools.count(100)
    def __init__(self, id=None):
        self.__dict__["_id"] = id
    def IsOk(self): return self.__dict__["_id"] is not None
    def __bool__(self): return self.IsOk()

class TreeCtrl(Window):
    def __init__(self, *a, **k):
        self.__dict__["_nodes"] = {}
        root = TreeItemId(next(TreeItemId._ids))
        self.__dict__["_root"] = root
        self.__dict__["_nodes"][root] = {"text": "Root", "children": [], "parent": None, "data": None}
        self.__dict__["_sel"] = None
    def AddRoot(self, text, *a, **k):
        self.__dict__["_nodes"][self.__dict__["_root"]]["text"] = str(text)
        return self.__dict__["_root"]
    def GetRootItem(self): return self.__dict__["_root"]
    def AppendItem(self, parent, text, *a, **k):
        node = TreeItemId(next(TreeItemId._ids))
        self.__dict__["_nodes"][node] = {"text": str(text), "children": [],
                                         "parent": parent, "data": None}
        self.__dict__["_nodes"][parent]["children"].append(node)
        return node
    def DeleteItem(self, node, *a, **k):
        nodes = self.__dict__["_nodes"]
        if node in nodes:
            parent = nodes[node]["parent"]
            if parent is not None and parent in nodes:
                nodes[parent]["children"].remove(node)
            nodes.pop(node, None)
    def Delete(self, node): return self.DeleteItem(node)
    def DeleteChildren(self, node):
        for ch in list(self.__dict__["_nodes"].get(node, {}).get("children", [])):
            self.DeleteItem(ch)
    def ItemHasChildren(self, node):
        return bool(self.__dict__["_nodes"].get(node, {}).get("children"))
    def DeleteAllItems(self): self.__dict__["_nodes"].clear()
    def GetCount(self): return len(self.__dict__["_nodes"]) - 1
    def GetItemCount(self): return self.GetCount()
    def GetItemText(self, node):
        return self.__dict__["_nodes"][node]["text"] if node in self.__dict__["_nodes"] else ""
    def SetItemText(self, node, text):
        if node in self.__dict__["_nodes"]:
            self.__dict__["_nodes"][node]["text"] = str(text)
    def GetChildrenCount(self, node, *a):
        return len(self.__dict__["_nodes"][node]["children"]) if node in self.__dict__["_nodes"] else 0
    def GetItemChildren(self, node, recursively=False):
        return list(self.__dict__["_nodes"][node]["children"]) if node in self.__dict__["_nodes"] else []
    def GetItemParent(self, node):
        return self.__dict__["_nodes"][node]["parent"] if node in self.__dict__["_nodes"] else None
    def GetItemData(self, node):
        return self.__dict__["_nodes"][node]["data"] if node in self.__dict__["_nodes"] else None
    def SetItemData(self, node, data):
        if node in self.__dict__["_nodes"]:
            self.__dict__["_nodes"][node]["data"] = data
    def GetSelection(self): return self.__dict__["_sel"]
    def GetSelections(self): return [self.__dict__["_sel"]] if self.__dict__["_sel"] else []
    def SelectItem(self, node, on=True):
        self.__dict__["_sel"] = node if on else None
    def UnselectAll(self): self.__dict__["_sel"] = None
    def IsSelected(self, node): return self.__dict__["_sel"] == node
    def GetFocusedItem(self): return self.__dict__["_sel"]
    def Expand(self, node): pass
    def ExpandAll(self): pass
    def ExpandAllChildren(self, node): pass
    def Collapse(self, node): pass
    def CollapseAll(self): pass
    def CollapseAllChildren(self, node): pass
    def IsExpanded(self, node): return False
    def ScrollTo(self, node): pass
    def EnsureVisible(self, node): pass
    def SetIndent(self, *a): pass
    def GetFirstChild(self, node):
        kids = self.__dict__["_nodes"].get(node, {}).get("children", [])
        return (kids[0], 0) if kids else (TreeItemId(), 0)
    def GetNextChild(self, node, cookie):
        kids = self.__dict__["_nodes"].get(node, {}).get("children", [])
        nxt = cookie + 1
        return (kids[nxt], nxt) if nxt < len(kids) else (TreeItemId(), nxt)
    def GetNextSibling(self, node): return TreeItemId()
    def GetPrevSibling(self, node): return TreeItemId()

# ---------------- list control (table) ----------------
class _ListItem:
    def __init__(self, idx=-1):
        self.__dict__.update({"_id": idx, "_text": {}, "_data": None})
    def SetId(self, i): self.__dict__["_id"] = int(i)
    def GetId(self): return self.__dict__["_id"]
    def SetText(self, t, col=0): self.__dict__["_text"][int(col)] = str(t)
    def GetText(self, col=0): return self.__dict__["_text"].get(int(col), "")
    def SetData(self, d): self.__dict__["_data"] = d
    def GetData(self): return self.__dict__["_data"]

class ListCtrl(Window):
    def __init__(self, *a, **k):
        self.__dict__.update({"_items": {}, "_cols": [], "_sel": -1})
    def InsertColumn(self, col, label, *a, **k):
        cols = self.__dict__["_cols"]
        entry = (str(label), 60)
        if col < len(cols):
            cols[col] = entry
        else:
            cols.append(entry)
        return col
    def SetColumnWidth(self, col, w): pass
    def GetColumnCount(self): return len(self.__dict__["_cols"])
    def InsertItem(self, idx_or_item, *a):
        if isinstance(idx_or_item, _ListItem):
            idx = int(idx_or_item.GetId())
            self.__dict__["_items"][idx] = idx_or_item
            return idx
        idx = int(idx_or_item)
        it = _ListItem(idx)
        it.SetText(str(a[0]) if a else "", 0)
        self.__dict__["_items"][idx] = it
        return idx
    def SetItem(self, idx_or_item, col=0, label="", *a):
        if isinstance(idx_or_item, _ListItem):
            idx_or_item.SetText(label, col)
            return True
        it = self.__dict__["_items"].get(int(idx_or_item))
        if it is not None:
            it.SetText(label, col)
            return True
        return False
    def GetItem(self, idx_or_item, col=0, *a):
        if isinstance(idx_or_item, _ListItem):
            return idx_or_item
        it = self.__dict__["_items"].get(int(idx_or_item))
        if it is None:
            return _ListItem(-1)
        col = int(col or 0)
        return _ColView(it, col)
    def GetItemText(self, idx, col=0):
        it = self.__dict__["_items"].get(int(idx))
        return it.GetText(col) if it is not None else ""
    def SetItemText(self, idx, text, col=0):
        it = self.__dict__["_items"].get(int(idx))
        if it is not None:
            it.SetText(text, col)
    def SetItemData(self, idx, data):
        it = self.__dict__["_items"].get(int(idx))
        if it is not None: it.SetData(data)
    def GetItemData(self, idx):
        it = self.__dict__["_items"].get(int(idx))
        return it.GetData() if it is not None else None
    def DeleteItem(self, idx): self.__dict__["_items"].pop(int(idx), None)
    def DeleteAllItems(self): self.__dict__["_items"].clear()
    def DeleteColumn(self, c):
        if 0 <= c < len(self.__dict__["_cols"]):
            self.__dict__["_cols"].pop(c)
    def DeleteAllColumns(self): self.__dict__["_cols"] = []
    def GetItemCount(self): return len(self.__dict__["_items"])
    def GetFirstSelected(self): return self.__dict__["_sel"] if self.__dict__["_sel"] >= 0 else -1
    def GetNextSelected(self, idx): return -1
    def GetSelectedItemCount(self): return 1 if self.__dict__["_sel"] >= 0 else 0
    def Select(self, idx, on=True): self.__dict__["_sel"] = int(idx) if on else -1
    def SetItemState(self, idx, state, mask):
        if state & 8: self.__dict__["_sel"] = int(idx)
        elif state == 0: self.__dict__["_sel"] = -1
    def EnsureVisible(self, idx): pass
    def SetItemBackgroundColour(self, idx, c): pass
    def SetItemTextColour(self, idx, c): pass
    def SetItemFont(self, idx, f): pass
    def SortItems(self, *a): pass
    def ClearAll(self):
        self.__dict__["_items"].clear()
        self.__dict__["_cols"] = []

class _ColView:
    def __init__(self, it, c): self._it, self._c = it, int(c)
    def GetText(self): return self._it.GetText(self._c)
    def SetText(self, t): self._it.SetText(t, self._c)
    def GetId(self): return self._it.GetId()
    def GetData(self): return self._it.GetData()
    def SetData(self, d): self._it.SetData(d)

# ---------------- data grid ----------------
class GridCellCoords(Auto):
    def __init__(self, r, c): self.__dict__.update({"_r": int(r), "_c": int(c)})
    def GetRow(self): return self.__dict__["_r"]
    def GetCol(self): return self.__dict__["_c"]

class Grid(Window):
    def __init__(self, *a, **k):
        self.__dict__.update({"_rows": 0, "_cols": [], "_labels": [], "_cells": {}})

    def __getattr__(self, name):
        # Tolerant fallback: styling/selection calls real wx.Grid has but the
        # mock does not implement become no-ops.
        if name.startswith("_"):
            raise AttributeError(name)
        d = object.__getattribute__(self, "__dict__")
        if name in d:
            return d[name]
        def _noop(*a, **k):
            return None
        return _noop
    def SetGridLineColour(self, *a): pass
    def SetCellBackgroundColour(self, *a): pass
    def SetCellTextColour(self, *a): pass
    def SetDefaultCellBackgroundColour(self, *a): pass
    def SetDefaultCellTextColour(self, *a): pass
    def SetLabelBackgroundColour(self, *a): pass
    def SetLabelFont(self, *a): pass
    def SetColSize(self, *a): pass
    def SetColSize(self, *a): pass
    def CreateGrid(self, r, c, *a):
        self.__dict__["_rows"] = int(r)
        self.__dict__["_ncols"] = int(c)
        self.__dict__["_cells"] = {}
    def GetNumberRows(self): return self.__dict__["_rows"]
    def GetNumberCols(self): return self.__dict__.get("_ncols", 0)
    def AppendRows(self, n=1, *a, **k):
        self.__dict__["_rows"] += int(n)
        return True
    def InsertRows(self, pos=0, n=1, *a, **k):
        self.__dict__["_rows"] += int(n)
        return True
    def DeleteRows(self, pos=0, n=1, *a, **k):
        self.__dict__["_rows"] = max(0, self.__dict__["_rows"] - int(n))
        return True
    def AppendCols(self, n=1, *a, **k):
        self.__dict__["_ncols"] = self.__dict__.get("_ncols", 0) + int(n)
        return True
    def SetColLabelValue(self, c, label):
        labels = self.__dict__["_labels"]
        while len(labels) <= c:
            labels.append("")
        labels[c] = str(label)
    def GetColLabelValue(self, c):
        labels = self.__dict__["_labels"]
        return labels[c] if 0 <= c < len(labels) else ""
    def SetCellValue(self, r, c, v):
        if isinstance(r, GridCellCoords): r, c = r.GetRow(), r.GetCol()
        self.__dict__["_cells"][(int(r), int(c))] = str(v)
    def GetCellValue(self, r, c=None):
        if isinstance(r, GridCellCoords): r, c = r.GetRow(), r.GetCol()
        return self.__dict__["_cells"].get((int(r), int(c if c is not None else 0)), "")
    def SetGridCursor(self, *a): pass
    def GetGridCursorRow(self): return 0
    def GetGridCursorCol(self): return 0
    def SelectBlock(self, *a, **k): pass
    def SelectAll(self, *a): pass
    def SelectRow(self, *a): pass
    def SelectCol(self, *a): pass
    def GetSelectedCells(self): return []
    def GetSelectionBlockTopLeft(self): return []
    def GetSelectionBlockBottomRight(self): return []
    def GetSelectedRows(self): return []
    def GetSelectedCols(self): return []
    def MakeCellVisible(self, *a): pass
    def ForceRefresh(self): pass
    def ClearGrid(self): self.__dict__["_cells"] = {}
    def GetTable(self): return None
    def SetTable(self, *a, **k): return True
    def GetGridWindow(self): return Window()
    def SetDefaultRowSize(self, *a, **k): pass
    def SetDefaultColSize(self, *a, **k): pass
    def SetColLabelSize(self, h): self.__dict__["_colh"] = h
    def SetRowLabelSize(self, w): self.__dict__["_roww"] = w
    def GetColLabelSize(self): return self.__dict__.get("_colh", 24)
    def GetRowLabelSize(self): return self.__dict__.get("_roww", 24)
    def SetColSize(self, c, w): pass
    def SetRowSize(self, r, h): pass
    def AutosizeColumns(self): pass
    def AutosizeRows(self): pass
    def EnableEditing(self, on=True): pass
    def EnableGridLines(self, on=True): pass
    def SetReadOnly(self, r, c, ro=True): pass

# ---------------- rich text ----------------
class RichTextCtrl(TextCtrl, _Stub):
    pass

# ---------------- Scintilla editor (stateful core + stubs) ----------------
class StyledTextCtrl(Window, _Stub):
    def __init__(self, *a, **k):
        self.__dict__.update({"_text": "", "_sel": (0, 0), "_mod": False,
                              "_line": 0, "_ro": False})
    def SetText(self, t): self.__dict__["_text"] = str(t)
    def GetText(self): return self.__dict__["_text"]
    def GetTextLength(self): return len(self.__dict__["_text"])
    def GetLength(self): return len(self.__dict__["_text"])
    def GetTextRange(self, a, b): return self.__dict__["_text"][int(a):int(b)]
    def InsertText(self, pos, t):
        p = int(pos)
        self.__dict__["_text"] = self.__dict__["_text"][:p] + str(t) + self.__dict__["_text"][p:]
    def AddText(self, t): self.__dict__["_text"] += str(t)
    def AppendText(self, t): self.__dict__["_text"] += str(t)
    def ClearAll(self): self.__dict__["_text"] = ""
    def GetLine(self, i):
        lines = self.__dict__["_text"].split("\n")
        return lines[i] + "\n" if 0 <= i < len(lines) else ""
    def GetLineCount(self): return max(1, len(self.__dict__["_text"].split("\n")))
    def LineFromPosition(self, pos): return self.__dict__["_text"][:int(pos)].count("\n")
    def PositionFromLine(self, line):
        lines = self.__dict__["_text"].split("\n")
        if line <= 0: return 0
        if line >= len(lines): return len(self.__dict__["_text"])
        return sum(len(l) + 1 for l in lines[:line])
    def GetLineEndPosition(self, line):
        return self.PositionFromLine(line) + len(self.GetLine(line).rstrip("\n"))
    def LineLength(self, line): return len(self.GetLine(line).rstrip("\n"))
    def GetCurrentLine(self): return self.__dict__["_line"]
    def GetCurrentPos(self): return 0
    def GetColumn(self, pos): return 0
    def GotoLine(self, line): self.__dict__["_line"] = int(line)
    def GotoPos(self, pos): pass
    def SetSelection(self, a, b): self.__dict__["_sel"] = (int(a), int(b))
    def GetSelection(self): return self.__dict__["_sel"]
    def GetSelectionStart(self): return self.__dict__["_sel"][0]
    def GetSelectionEnd(self): return self.__dict__["_sel"][1]
    def GetSelectedText(self):
        a, b = self.__dict__["_sel"]
        return self.__dict__["_text"][a:b]
    def SelectAll(self): self.__dict__["_sel"] = (0, len(self.__dict__["_text"]))
    def ReplaceSelection(self, t):
        a, b = self.__dict__["_sel"]
        self.__dict__["_text"] = self.__dict__["_text"][:a] + str(t) + self.__dict__["_text"][b:]
    def SetReadOnly(self, on=True): self.__dict__["_ro"] = bool(on)
    def GetReadOnly(self): return self.__dict__["_ro"]
    def SetModified(self, on=False): self.__dict__["_mod"] = bool(on)
    def GetModify(self): return self.__dict__["_mod"]
    def CanUndo(self): return False
    def CanRedo(self): return False
    def FindText(self, a, b, text, flags=0):
        return self.__dict__["_text"].find(str(text), int(a))
    def TextWidth(self, style, text): return 7 * len(str(text))
    def GetFirstVisibleLine(self): return 0
    def LinesOnScreen(self): return 30

# ---------------- misc top-level ----------------
class App(Auto):
    def __init__(self, *a, **k): pass
    def MainLoop(self): pass
    def ProcessPendingEvents(self): pass
    def Yield(self, *a, **k): pass
    def SetTopWindow(self, *a): pass
    def IsMainLoopRunning(self): return False

class Display(Auto):
    @staticmethod
    def GetCount(): return 1
    def GetPPI(self): return (96, 96)
    @staticmethod
    def GetFromPoint(*a): return 0

class MessageDialog(Dialog):
    def __init__(self, parent=None, message="", title="", style=0, *a, **k): pass
    def SetMessage(self, *a): pass
    def SetExtendedMessage(self, *a): pass

class TextEntryDialog(Dialog):
    def __init__(self, parent=None, message="", title="", value="", *a, **k):
        self.__dict__["_value"] = str(value)
    def GetValue(self): return self.__dict__["_value"]
    def SetValue(self, v): self.__dict__["_value"] = str(v)

class PasswordEntryDialog(TextEntryDialog): pass

class SingleChoiceDialog(Dialog):
    def GetStringSelection(self): return ""
    def SetSelection(self, *a): pass

class FileDialog(Dialog):
    def GetPaths(self): return []
    def GetPath(self): return ""
    def SetPath(self, *a): pass
    def SetDirectory(self, *a): pass
    def SetFilename(self, *a): pass
    def SetWildcard(self, *a): pass
    def SetFilterIndex(self, *a): pass

class ColourDialog(Dialog):
    def __init__(self, parent, data=None, *a, **k):
        self.__dict__["_data"] = data if data is not None else ColourData()
    def GetColourData(self): return self.__dict__["_data"]

class FontData(Auto): pass

class FontDialog(Dialog):
    def GetFontData(self): return FontData()
    def GetFont(self): return Font()

class DirDialog(Dialog):
    def GetPath(self): return ""

class FileDropTarget(Auto):
    def __init__(self, *a, **k):
        self.__dict__["FILES"] = []
    def OnDropFiles(self, x, y, files):
        self.__dict__["FILES"] = list(files)
        return True

class Clipboard(Auto):
    _inst = None
    @staticmethod
    def Get():
        if Clipboard._inst is None:
            Clipboard._inst = Clipboard()
        return Clipboard._inst
    def Open(self): return True
    def IsOpened(self): return True
    def Close(self): pass
    def SetData(self, d): return True
    def GetData(self, d): return False
    def IsSupported(self, f): return False
    def Clear(self): pass

class DataObject(Auto): pass
class TextDataObject(DataObject):
    def GetText(self): return ""
    def SetText(self, *a): pass
class BitmapDataObject(DataObject): pass

class MemoryDC(Auto):
    def __enter__(self): return self
    def __exit__(self, *a): return False

class ArtProvider(Auto):
    _requested = []
    @staticmethod
    def GetBitmap(*a, **k):
        try:
            ArtProvider._requested.append(str(a[0]))
        except Exception:
            pass
        return Bitmap(16, 16, 32)
    @staticmethod
    def GetIcon(*a, **k): return Icon()

class StandardPaths(Auto):
    _inst = None
    @staticmethod
    def Get():
        if StandardPaths._inst is None:
            StandardPaths._inst = StandardPaths()
        return StandardPaths._inst
    def GetExecutablePath(self): return "/usr/bin/python3"
    def GetDocumentsDir(self): return "/tmp"

class Log(Auto):
    @staticmethod
    def SetActiveTarget(t): return t
    @staticmethod
    def IsEnabled(): return False

class Timer(EvtHandler):
    def Start(self, ms=0, oneShot=False): pass
    def Stop(self): pass
    def IsRunning(self): return False

class Sizer(Auto):
    def __init__(self, *a, **k): pass
    def Add(self, *a, **k): pass
    def AddSpacer(self, *a): pass
    def AddStretchSpacer(self, *a): pass
    def Insert(self, *a, **k): return 0
    def Remove(self, *a): return True
    def Detach(self, *a): return True
    def Clear(self, *a): pass
    def SetSizer(self, s): self.__dict__["_sizer"] = s
    def GetSizer(self): return self.__dict__.get("_sizer")
    def SetSizerAndFit(self, s): self.__dict__["_sizer"] = s
    def Layout(self): return True
    def Fit(self, *a): pass
    def FitInside(self, *a): pass
    def SetSizeHints(self, *a): pass
    def SetItemMinSize(self, *a): pass
    def Show(self, *a): return True
    def Hide(self, *a): return True
    def GetChildren(self): return []
    def GetItemCount(self): return 0

class BoxSizer(Sizer): pass
class FlexGridSizer(Sizer):
    def AddGrowableRow(self, *a): pass
    def AddGrowableCol(self, *a): pass
    def SetFlexibleDirection(self, *a): pass
class GridBagSizer(FlexGridSizer): pass
class StaticBoxSizer(FlexGridSizer): pass
class WrapSizer(FlexGridSizer): pass
class StdDialogButtonSizer(BoxSizer): pass


class _Module(types.ModuleType):
    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        v = _Call() if name.startswith("EVT_") else Auto()
        globals()[name] = v
        return v


def make_mod(name, **attrs):
    m = _Module(name)
    for k, v in attrs.items():
        setattr(m, k, v)
    sys.modules[name] = m
    return m


wx = make_mod(
    "wx",
    EvtHandler=EvtHandler, Window=Window, TopLevelWindow=TopLevelWindow,
    Frame=Frame, Dialog=Dialog, Panel=Panel, Control=Control,
    Button=Button, StaticText=StaticText, TextCtrl=TextCtrl,
    ToggleButton=ToggleButton, DateTime=MockDateTime,
    SearchCtrl=SearchCtrl, CheckBox=CheckBox, RadioButton=RadioButton,
    Choice=Choice, ComboBox=ComboBox, ListBox=ListBox, CheckListBox=CheckListBox,
    SpinCtrl=SpinCtrl, SpinCtrlDouble=SpinCtrlDouble, Slider=Slider, Gauge=Gauge,
    StaticBitmap=StaticBitmap, StaticLine=StaticLine, StaticBox=StaticBox,
    HyperlinkCtrl=HyperlinkCtrl, ScrolledWindow=ScrolledWindow,
    SplitterWindow=SplitterWindow, Notebook=Notebook, StatusBar=StatusBar,
    ToolBar=ToolBar, MenuItem=MenuItem, Menu=Menu, MenuBar=MenuBar,
    TreeCtrl=TreeCtrl, TreeItemId=TreeItemId, ListCtrl=ListCtrl, Grid=Grid,
    RichTextCtrl=RichTextCtrl, StyledTextCtrl=StyledTextCtrl,
    GridCellCoords=GridCellCoords, FileDropTarget=FileDropTarget,
    App=App, Display=Display, MessageDialog=MessageDialog,
    TextEntryDialog=TextEntryDialog, PasswordEntryDialog=PasswordEntryDialog,
    AcceleratorEntry=AcceleratorEntry, ART_TOOLBAR="ART_TOOLBAR",
    SingleChoiceDialog=SingleChoiceDialog, FileDialog=FileDialog,
    ColourDialog=ColourDialog, ColourData=ColourData, FontDialog=FontDialog,
    FontData=FontData, DirDialog=DirDialog, Clipboard=Clipboard,
    DataObject=DataObject, TextDataObject=TextDataObject,
    BitmapDataObject=BitmapDataObject, MemoryDC=MemoryDC,
    AutoBufferedPaintDC=MemoryDC, PaintDC=MemoryDC, ClientDC=MemoryDC,
    ScreenDC=MemoryDC, BufferedPaintDC=MemoryDC,
    Brush=Auto, Pen=Auto, Bitmap=Bitmap, Image=Image, Font=Font, Icon=Icon,
    ArtProvider=ArtProvider, StandardPaths=StandardPaths, Log=Log,
    Timer=Timer, Size=Size, Point=Point, Rect=Rect, Colour=Colour,
    BoxSizer=BoxSizer, FlexGridSizer=FlexGridSizer,
    GridBagSizer=GridBagSizer, StaticBoxSizer=StaticBoxSizer,
    WrapSizer=FlexGridSizer, Sizer=Sizer, GridSizer=FlexGridSizer,
    StdDialogButtonSizer=StdDialogButtonSizer,
    NewIdRef=NewIdRef, CallAfter=CallAfter,
    NullBitmap=Bitmap(), NullIcon=Icon(), EmptyString="",
    DefaultPosition=Point(-1, -1), DefaultSize=Size(-1, -1),
    RED=Colour(255, 0, 0), BLUE=Colour(0, 0, 255), GREEN=Colour(0, 128, 0),
    BLACK=Colour(0, 0, 0), WHITE=Colour(255, 255, 255), GREY=Colour(128, 128, 128),
    version="mock", VERSION="mock",
)

CONSTS = {
    "ID_OK": 5100, "ID_CANCEL": 5101, "ID_YES": 5102, "ID_NO": 5103,
    "ID_APPLY": 5104, "ID_CLOSE": 5105, "ID_HELP": 5106, "ID_ABOUT": 5107,
    "ID_SAVE": 5108, "ID_OPEN": 5109, "ID_NEW": 5110, "ID_UNDO": 5111,
    "ID_REDO": 5112, "ID_CUT": 5113, "ID_COPY": 5114, "ID_PASTE": 5115,
    "ID_DELETE": 5116, "ID_SELECTALL": 5117, "ID_EXIT": 5180,
    "ID_ANY": -1, "ID_NONE": -2, "ID_DEFAULT": -3,
    "EXPAND": 1, "ALL": 9, "LEFT": 10, "RIGHT": 11, "TOP": 12, "BOTTOM": 13,
    "HORIZONTAL": 14, "VERTICAL": 15, "FIXED_MINSIZE": 16,
    "ALIGN_CENTER": 2, "ALIGN_CENTRE": 2, "ALIGN_CENTER_VERTICAL": 3,
    "ALIGN_CENTRE_VERTICAL": 3, "ALIGN_CENTER_HORIZONTAL": 4,
    "ALIGN_CENTRE_HORIZONTAL": 4, "ALIGN_LEFT": 5, "ALIGN_RIGHT": 6,
    "ALIGN_TOP": 7, "ALIGN_BOTTOM": 8,
    "DEFAULT_FRAME_STYLE": 64, "RESIZE_BORDER": 66, "CAPTION": 67,
    "MINIMIZE_BOX": 68, "MAXIMIZE_BOX": 69, "CLOSE_BOX": 70, "SYSTEM_MENU": 71,
    "CLIP_CHILDREN": 73, "TAB_TRAVERSAL": 74, "WANTS_CHARS": 75,
    "BORDER_NONE": 76, "BORDER_SIMPLE": 77, "BORDER_SUNKEN": 78,
    "BORDER_RAISED": 79, "NO_BORDER": 83,
    "TE_MULTILINE": 89, "TE_PROCESS_ENTER": 90, "TE_READONLY": 91,
    "TE_PROCESS_TAB": 93, "TE_LEFT": 94, "TE_CENTER": 95, "TE_RIGHT": 96,
    "TE_PASSWORD": 97,
    "LB_SINGLE": 101, "LB_MULTIPLE": 102, "LB_EXTENDED": 103, "LB_SORT": 104,
    "CB_SIMPLE": 109, "CB_SORT": 110, "CB_READONLY": 111, "CB_DROPDOWN": 112,
    "LC_REPORT": 117, "LC_LIST": 118, "LC_ICON": 119, "LC_SMALL_ICON": 120,
    "LC_VIRTUAL": 121, "LC_NO_HEADER": 126, "LC_SINGLE_SEL": 127,
    "LIST_STATE_SELECTED": 8, "LIST_STATE_FOCUSED": 16, "LIST_MASK_STATE": 1,
    "LIST_MASK_TEXT": 2, "LIST_MASK_IMAGE": 4, "LIST_MASK_DATA": 8,
    "LIST_FORMAT_LEFT": 9, "LIST_AUTOSIZE": 12,
    "SP_3D": 133, "SP_3DSASH": 134, "SP_3DBORDER": 135, "SP_FULLSASH": 136,
    "SP_BORDER": 137, "SP_NOBORDER": 138, "SP_NOSASH": 139,
    "SP_PERMIT_UNSPLIT": 140, "SP_LIVE_UPDATE": 141,
    "SP_VERTICAL": 142, "SP_HORIZONTAL": 143,
    "NB_TOP": 145, "NB_LEFT": 146, "NB_RIGHT": 147, "NB_BOTTOM": 148,
    "NB_FIXEDWIDTH": 149, "NB_MULTILINE": 150, "NB_NOPAGETHEME": 151,
    "NB_FLAT": 152,
    "OK": 154, "CANCEL": 155, "YES": 156, "NO": 157, "YES_NO": 158,
    "OK_CANCEL": 159, "ICON_ERROR": 164, "ICON_WARNING": 165,
    "ICON_QUESTION": 166, "ICON_INFORMATION": 167, "ICON_EXCLAMATION": 168,
    "ICON_HAND": 169, "ICON_NONE": 4,
    "FD_OPEN": 180, "FD_SAVE": 181, "FD_OVERWRITE_PROMPT": 182,
    "FD_FILE_MUST_EXIST": 183, "FD_MULTIPLE": 184, "FD_CHANGE_DIR": 185,
    "SB_NORMAL": 190, "SB_FLAT": 191, "SB_RAISED": 192, "SB_SUNKEN": 193,
    "SB_DEFAULT": 194,
    "FONTFAMILY_DEFAULT": 200, "FONTFAMILY_SWISS": 204, "FONTFAMILY_TELETYPE": 206,
    "FONTSTYLE_NORMAL": 207, "FONTSTYLE_ITALIC": 208, "FONTSTYLE_SLANT": 209,
    "FONTWEIGHT_NORMAL": 210, "FONTWEIGHT_BOLD": 212,
    "NORMAL": 214, "BOLD": 215, "ITALIC": 216,
    "ART_INFORMATION": 300, "ART_WARNING": 301, "ART_ERROR": 302,
    "ART_QUESTION": 303, "ART_MISSING_IMAGE": 304, "ART_FOLDER": 305,
    "ART_FILE_OPEN": 306, "ART_FILE_SAVE": 307, "ART_FILE_SAVE_AS": 308,
    "ART_DELETE": 309, "ART_COPY": 310, "ART_CUT": 311, "ART_PASTE": 312,
    "ART_UNDO": 313, "ART_REDO": 314, "ART_QUIT": 315, "ART_FIND": 316,
    "ART_HELP": 317, "ART_NEW": 318, "ART_OPEN": 319,
    "TRANSPARENT_BRUSH": 1, "TRANSPARENT_PEN": 2,
    "ITEM_SEPARATOR": 1, "ITEM_CHECK": 2, "ITEM_RADIO": 3, "ITEM_NORMAL": 4,
    "MOD_NONE": 44, "MOD_CONTROL": 45, "MOD_SHIFT": 46, "MOD_ALT": 47,
    "MOD_CMD": 48, "ACCEL_CTRL": 40, "ACCEL_ALT": 39, "ACCEL_SHIFT": 41,
    "ACCEL_NORMAL": 42,
    "GRID_AUTOSIZE": 22, "GRID_AUTOSIZE_USEHEADER": 23,
    "PDF_FILEDIALOG_TITLE": "Save PDF",
}
for _n, _v in CONSTS.items():
    setattr(wx, _n, _v)

# WXK key codes (used as dict keys in gui.py - must be hashable ints)
for _i, _n in enumerate(["BACK", "TAB", "RETURN", "ESCAPE", "SPACE"], 8):
    setattr(wx, "WXK_" + _n, _i)
for _n, _v in {"SHIFT": 306, "CONTROL": 307, "ALT": 307, "MENU": 308,
               "PAUSE": 309, "CAPITAL": 310, "END": 311, "HOME": 312,
               "LEFT": 313, "UP": 314, "RIGHT": 315, "DOWN": 316,
               "SELECT": 317, "PRINT": 318, "EXECUTE": 319, "SNAPSHOT": 320,
               "INSERT": 321, "HELP": 322, "DELETE": 127}.items():
    setattr(wx, "WXK_" + _n, _v)
for _i in range(0, 10):
    setattr(wx, "WXK_NUMPAD%d" % _i, 324 + _i)
for _i in range(1, 25):
    setattr(wx, "WXK_F%d" % _i, 340 + _i - 1)
for _n, _v in {"NUMPAD_ENTER": 364, "NUMPAD_HOME": 365, "NUMPAD_LEFT": 366,
               "NUMPAD_UP": 367, "NUMPAD_RIGHT": 368, "NUMPAD_DOWN": 369,
               "PAGEUP": 370, "PAGEDOWN": 371, "NUMPAD_SPACE": 372,
               "NUMPAD_TAB": 373, "WINDOWS_LEFT": 399, "WINDOWS_RIGHT": 400,
               "START": 300, "LBUTTON": 301, "RBUTTON": 302, "MBUTTON": 304,
               "CLEAR": 305, "CANCEL": 303}.items():
    setattr(wx, "WXK_" + _n, _v)

_stc = make_mod("wx.stc", StyledTextCtrl=StyledTextCtrl)
for _n, _v in {
    "STC_MARK_CIRCLE": 1, "STC_MARK_SMALLRECT": 2, "STC_MARK_ARROW": 3,
    "STC_MARGIN_NUMBER": 1, "STC_MARGIN_SYMBOL": 0, "STC_MASK_FOLDERS": 2,
    "STC_STYLE_LINENUMBER": 33, "STC_STYLE_DEFAULT": 32,
    "STC_LEX_PYTHON": 3, "STC_LEX_CONTAINER": 0, "STC_LEX_NULL": 1,
    "STC_P_DEFAULT": 0, "STC_P_COMMENTLINE": 1, "STC_P_NUMBER": 2,
    "STC_P_STRING": 3, "STC_P_WORD": 5, "STC_P_TRIPLE": 6,
    "STC_P_TRIPLEDOUBLE": 7, "STC_P_CLASSNAME": 8, "STC_P_DEFNAME": 9,
    "STC_P_OPERATOR": 10, "STC_P_IDENTIFIER": 11, "STC_P_COMMENTBLOCK": 12,
    "STC_P_STRINGEOL": 13, "STC_P_DECORATOR": 17, "STC_KEYWORDSET_MAX": 8,
    "STC_EOL_CRLF": 0, "STC_EOL_CR": 1, "STC_EOL_LF": 2,
    "STC_FIND_WHOLEWORD": 2, "STC_FIND_MATCHCASE": 4, "STC_FIND_WORDSTART": 8,
    "STC_FIND_REGEXP": 0x200000, "STC_FIND_POSIX": 0x400000,
    "STC_WRAP_NONE": 0, "STC_WRAP_WORD": 1, "STC_WRAP_CHAR": 2,
    "STC_CARETSTYLE_LINE": 1, "STC_CARETSTYLE_BLOCK": 2, "STC_CARETSTYLE_INVISIBLE": 0,
    "STC_INDIC_PLAIN": 0, "STC_INDIC_SQUIGGLE": 1, "STC_INDIC_TT": 2,
    "STC_INDIC_DIAGONAL": 3, "STC_INDIC_STRIKE": 4, "STC_INDIC_BOX": 6,
    "STC_INDIC_ROUNDBOX": 7, "STC_INDIC_STRAIGHTBOX": 8, "STC_INDIC_FULLBOX": 16,
    "STC_INDIC0_MASK": 0x20, "STC_INDIC1_MASK": 0x40, "STC_INDIC2_MASK": 0x80,
    "STC_INDICS_MASK": 0xE0, "STC_FOLDLEVELHEADERFLAG": 0x2000,
    "STC_FOLDLEVELBASE": 1024, "STC_FOLDACTION_CONTRACT": 0,
    "STC_FOLDACTION_EXPAND": 1, "STC_FOLDACTION_TOGGLE": 2,
    "STC_MARKER_MAX": 31, "STC_EDGE_NONE": 0, "STC_EDGE_LINE": 1,
    "STC_EDGE_BACKGROUND": 2,
}.items():
    setattr(_stc, _n, _v)

_grid = make_mod("wx.grid", Grid=Grid, GridCellCoords=GridCellCoords,
                 GridCellBoolEditor=Auto, GridCellStringRenderer=Auto,
                 GridCellBoolRenderer=Auto, GridCellFloatRenderer=Auto,
                 GridCellFloatEditor=Auto, GridCellChoiceEditor=Auto,
                 GridCellEditor=Auto, GridCellRenderer=Auto, GridTableBase=Auto,
                 GridEvent=_Evt, GRID_VALUE_STRING=1, GRID_VALUE_BOOL=2,
                 GRID_VALUE_NUMBER=3, GRID_VALUE_FLOAT=4)

_adv = make_mod("wx.adv", DatePickerCtrl=Auto, DatePickerEvent=_Evt,
                TimePickerCtrl=TimePickerCtrl, CalendarCtrl=CalendarCtrl,
                EVT_TIME_CHANGED=2, EVT_CALENDAR_SEL_CHANGED=3,
                CalendarEvent=_Evt, TimeEvent=_Evt,
                BannerWindow=Auto, EditableListBox=Auto, HyperlinkCtrl=HyperlinkCtrl,
                Sound=Auto, TaskBarIcon=Auto, Wizard=Auto, PseudoDC=Auto,
                RichToolTip=Auto, EVT_DATE_CHANGED=1, DP_DEFAULT=2, DP_SPIN=3,
                DP_DROPDOWN=4, DP_ALLOWNONE=5, DP_SHOWCENTURY=6, DVM_DAY=7)

_rt = make_mod("wx.richtext", RichTextCtrl=RichTextCtrl, RichTextEvent=_Evt,
               RichTextBuffer=Auto, RichTextXMLHandler=Auto, RichTextHTMLHandler=Auto,
               RICHTEXT_TYPE_ANY=1, RICH_TYPE_HTML=2, RICHTEXT_TYPE_HTML=2,
               RICHTEXT_TYPE_PDF=3, RICHTEXT_TYPE_TEXT=4, RICHTEXT_TYPE_XML=5,
               RICHTEXT_ALL=6)

_wv_state = {}

class _WV(_Stub):
    def __init__(self, *a, **k):
        self.__dict__["_url"] = ""
    def LoadURL(self, url, *a, **k): self.__dict__["_url"] = str(url)
    def GetURL(self): return self.__dict__.get("_url", "")
    def GetPageURL(self): return self.GetURL()
    def SetPage(self, html, base="", *a, **k): _wv_state["html"] = html
    def LoadHTML(self, html, *a, **k): _wv_state["html"] = html
    def GetPageTitle(self): return ""
    def GetCurrentTitle(self): return ""
    def GetPageSource(self): return ""
    def GetPageText(self): return ""
    def RunScript(self, js, *a, **k): return None
    def SetZoom(self, z): self.__dict__["_zoom"] = z
    def GetZoom(self): return self.__dict__.get("_zoom", 11)
    def SetZoomFactor(self, z): self.__dict__["_zoomf"] = z
    def GetZoomFactor(self): return self.__dict__.get("_zoomf", 1.0)
    def CanGoBack(self): return False
    def CanGoForward(self): return False
    def AddScriptMessageHandler(self, name): return True
    def RemoveScriptMessageHandler(self, name): return True
    def SetUserAgent(self, ua): self.__dict__["_ua"] = str(ua)
    def GetUserAgent(self): return self.__dict__.get("_ua", "")

_html2 = make_mod("wx.html2", WebView=_WV, WebViewEvent=_Evt,
                  WEBVIEW_NAV_ERR_CONNECTION=1, WEBVIEW_NAV_ERR_CERTIFICATE=2,
                  WEBVIEW_NAV_ERR_AUTH=3, WEBVIEW_NAV_ERR_SECURITY=4,
               WEBVIEW_NAV_ERR_NOT_FOUND=5,
                  WEBVIEW_NAV_ERR_REQUEST=6, WEBVIEW_NAV_ERR_OTHER=7,
                  WEBVIEW_NAV_ERR_USER_CANCELLED=8,
                  WEBVIEW_ZOOM_TINY=9, WEBVIEW_ZOOM_SMALL=10,
                  WEBVIEW_ZOOM_MEDIUM=11, WEBVIEW_ZOOM_LARGE=12,
                  WEBVIEW_ZOOM_LARGEST=13, WEBVIEW_RELOAD_DEFAULT=14,
                  WEBVIEW_RELOAD_NO_CACHE=15, WEBVIEW_FIND_DEFAULT=16,
                  WEBVIEW_FIND_HIGHLIGHT_RESULT=17, WEBVIEW_FIND_BACKWARDS=18,
                  WEBVIEW_FIND_ENTIRE_WORD=19, WEBVIEW_FIND_MATCH_CASE=20,
                  WEBVIEW_FIND_WRAP=21)
# capture the last loaded HTML for tests
_html2.last_html = lambda: _wv_state.get("html", "")

wx.ART_NEW = "ART_NEW"
wx.ART_FILE_OPEN = "ART_FILE_OPEN"
wx.ART_OPEN = "ART_OPEN"
wx.ART_FILE_SAVE = "ART_FILE_SAVE"
wx.ART_SAVE = "ART_SAVE"
wx.ART_FIND = "ART_FIND"
wx.ART_SEARCH = "ART_SEARCH"
wx.ART_JUMP_TO = "ART_JUMP_TO"
wx.ART_GO_FORWARD = "ART_GO_FORWARD"
wx.ART_REFRESH = "ART_REFRESH"
wx.ART_RELOAD = "ART_RELOAD"
wx.ART_TICK_MARK = "ART_TICK_MARK"
wx.ART_APPLY = "ART_APPLY"
wx.ART_MEDIA_PLAY = "ART_MEDIA_PLAY"
wx.ART_CROSS_MARK = "ART_CROSS_MARK"
wx.ART_DELETE = "ART_DELETE"
wx.ART_HELP = "ART_HELP"
wx.ART_HELP_BOOK = "ART_HELP_BOOK"
wx.ART_UNDO = "ART_UNDO"
wx.ART_REDO = "ART_REDO"
wx.ART_GO_BACK = "ART_GO_BACK"
wx.ART_GO_HOME = "ART_GO_HOME"
wx.ART_PLUS = "ART_PLUS"
wx.ART_ADD = "ART_ADD"
wx.ART_MINUS = "ART_MINUS"
wx.ART_REMOVE = "ART_REMOVE"
wx.ART_INFORMATION = "ART_INFORMATION"
wx.ART_TIP = "ART_TIP"
wx.ART_WARNING = "ART_WARNING"
wx.ART_ERROR = "ART_ERROR"
wx.ART_PRINT = "ART_PRINT"
wx.ART_COPY = "ART_COPY"
wx.ART_CUT = "ART_CUT"
wx.ART_PASTE = "ART_PASTE"
wx.ART_GO_UP = "ART_GO_UP"
wx.ART_GO_DOWN = "ART_GO_DOWN"
wx.ART_QUIT = "ART_QUIT"

_lib = make_mod("wx.lib.scrolledpanel", ScrolledPanel=ScrolledWindow)
wx.lib = types.SimpleNamespace(scrolledpanel=_lib)
wx.grid = _grid
wx.adv = _adv
wx.stc = _stc
wx.richtext = _rt
wx.html2 = _html2

# exported for test runners: last html pushed into any webview
last_webview_html = lambda: _wv_state.get("html", "")
