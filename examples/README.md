# PyBASIC Examples

## Headless testing without wxPython

`tools/mockwx.py` is a small wx mock so GUI scripts can run with no display
and no wxPython installed (CI, sandboxes):

```python
import sys
sys.path.insert(0, "tools")   # before importing gui
import mockwx, gui
gui.run_gui(open("examples/test.bas").read(), filename="examples/test.bas")
```

It is stateful where it matters (text, selections, items, trees, grids,
splitters, toolbars) and degrades every unknown call to a no-op.

## Windows quick start

- Double-click `ide.bat` to open the IDE, or from a command prompt:
  `basic.bat examples\ide.txt` (any options pass through, e.g. `--jit`).
- `basic.bat` locates Python exactly the way the `.py` file association
  does — `py` launcher first, then `python` — so it works even on a fresh
  machine where `python` is not on PATH and only the Microsoft Store stub
  answers.

## Running the examples

Run each example from the repository root (relative paths — e.g. `notes.json`
in the Notes example — are resolved next to the script's own directory).

The GUI examples are written GUI-first: the CREATE window tree and the
SHOW/RUN lifecycle come before the helper SUB/FUNCTION definitions, which
the interpreter hoists to the top automatically.

| Example | Command | Needs |
|---|---|---|
| `demogui.txt` | `python gui.py examples/demogui.txt` | wxPython + a display |
| `notes.txt`   | `python gui.py examples/notes.txt`   | wxPython + a display |
| `ide.txt`     | `python gui.py examples/ide.txt`     | wxPython + a display |
| `webgui_demo.txt` | `python basic.py examples/webgui_demo.txt` | a browser (or wxPython) |
| `bench.txt`   | `python basic.py examples/bench.txt` | nothing (try `--jit` too) |
| `benchmark.bas` | `python basic.py examples/benchmark.bas` | nothing (try `--jit` too) |

Also useful:
- `python basic.py examples/test.bas` — super-comprehensive suite for the whole
  language + GUI API surface (65 tests). Part A is headless; Part B needs
  wxPython, so run it like the GUI examples (`python gui.py examples/test.bas`
  or `python basic.py examples/test.bas` — the GUI dialect dispatcher routes it)
- `python basic.py examples/testsuite.txt` — core language test suite (32 tests)
- `python basic.py examples/testsuite1.txt` — edge-case test suite (30 tests)

`webgui_demo.txt` is the comprehensive showcase for the web backend (set
`PYBASIC_GUI=web` or just run it — the GUI dialect dispatcher offers the
browser): a centered main window with a docked palette window, four notebook
tabs (live-input feedback, canvas scene/confetti with a palette-coloured
dot pen, table + data grid with `=SUM` + tree + file tree, and a WEBVIEW
rendering rich HTML built in BASIC), every dialog on a menu, menu
accelerators and F1/Ctrl+Q hotkeys. Its Theme menu switches the five named
window themes live; screenshots of each are in `examples/screenshots/`:

![dark](screenshots/theme_dark.png)
![light](screenshots/theme_light.png)
![win7](screenshots/theme_win7.png)
![winxp](screenshots/theme_winxp.png)
![macos](screenshots/theme_macos.png)

Themes are set per window with `THEME = "win7"` / `"winxp"` / `"macos"` /
`"light"` / `"dark"` inside `CREATE WINDOW` (or `win.THEME = "..."` at
runtime); the main window's theme also styles dialogs. Legacy
`THEME = [name, bg, fg]` colour-pair themes still work.

`demogui.txt` exercises the whole declarative GUI dialect: notebook tabs,
inputs (entry, textarea, spinbox, slider, checkbox, radio, combobox, choice,
datepicker), listbox/table/tree, canvas drawing, rich text with a bold
button, a data grid with `=SUM` formulas, menus and a status bar.

`notes.txt` is a complete multi-feature Notes app: toolbar, search filter,
list + editor panes, JSON persistence, canvas doodling and status updates.

`bench.txt` measures interpreter throughput (loops, calls, collections,
classes, exceptions, string ops) and prints a per-benchmark timing summary.

`benchmark.bas` is the fuller suite: 32 benchmarks over the language core
(loops, calls, recursion, closures, switch, exceptions), numbers, strings,
collections, objects **and the extended builtins** — regex, JSON round-trips,
date helpers, file I/O, SQLite (inserts + parameterised queries) and parallel
tasks — ending in a summary table (total time, slowest benchmark).  Run it
plain and with `--jit` to compare the two execution engines.

`ide.txt` is a self-hosted PyBASIC IDE written in the GUI dialect: tabbed
multi-file editing (one buffer per tab, dirty markers in tab titles,
CTRL+W close), code
editor with code-navigation outline, Find with Mark-All highlighting,
Go-to-line, syntax check (F6) that bookmarks the offending line using the
real `basic.py` lexer/parser, Run (F5), menu accelerators (Ctrl+S, Ctrl+F)
and an HTML help window (WEBVIEW) with a QBASIC-style theme: a contents
index of every builtin and gui.py API, live search, history with a Back
button and `help://` topic links served through `gui.webview_route_scheme`.

`test.bas` is the super-comprehensive suite for the whole interpreter: Part A
(headless) covers the language core — literals, operators, strings, lists,
tuples/dicts/sets, slices, comprehensions, control flow, functions, lambdas,
classes, exceptions, imports, every builtin family (core, database,
filesystem, string/date helpers, tasks, HTTP, CONFIG, processes, regex, zip,
password scoring, type predicates, math, classic strings, WebSocket, PDF),
comments/hoisting and asserts — and even exercises `--compile` and `--build`
from within itself. Part B (GUI) builds a window zoo of every widget and
round-trips every `gui.py` setter/getter and event family: menus, toolbars,
status bars, notebook, tree/table/datagrid, canvas, editor, richtext, webview
(including scheme routing), timers, drag & drop, clipboard and dialogs.

## tutorialw.txt — interactive tutorial (web GUI)

A complete self-paced course for PyBASIC and webgui development, written in
PyBASIC itself. 20 lessons (language basics through a full notepad project)
with live demo windows, an editable playground that runs your code in a new
tab, per-lesson quizzes, search, and progress that persists to your user
config. Run: `python basic.py examples/tutorialw.txt`
