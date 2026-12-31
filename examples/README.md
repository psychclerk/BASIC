# PyBASIC Examples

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
| `bench.txt`   | `python basic.py examples/bench.txt` | nothing (try `--jit` too) |

Also useful:
- `python basic.py examples/test.bas` — comprehensive ABASIC-feature suite (24 tests)
- `python basic.py examples/testsuite.txt` — core language test suite (32 tests)
- `python basic.py examples/testsuite1.txt` — edge-case test suite (30 tests)

`demogui.txt` exercises the whole declarative GUI dialect: notebook tabs,
inputs (entry, textarea, spinbox, slider, checkbox, radio, combobox, choice,
datepicker), listbox/table/tree, canvas drawing, rich text with a bold
button, a data grid with `=SUM` formulas, menus and a status bar.

`notes.txt` is a complete multi-feature Notes app: toolbar, search filter,
list + editor panes, JSON persistence, canvas doodling and status updates.

`bench.txt` measures interpreter throughput (loops, calls, collections,
classes, exceptions, string ops) and prints a per-benchmark timing summary.

`ide.txt` is a self-hosted PyBASIC IDE written in the GUI dialect: code
editor with code-navigation outline, Find with Mark-All highlighting,
Go-to-line, syntax check (F6) that bookmarks the offending line using the
real `basic.py` lexer/parser, Run (F5), menu accelerators (Ctrl+S, Ctrl+F)
and a help window that parses `help.txt` plus embedded quick-reference
pages.

`test.bas` is the super-comprehensive suite for the second wave of extended
builtins: background tasks (TASK_RUN/AWAIT/TASK_ON/cancel), HTTP failure
paths, WebSocket failure paths, persistent CONFIG, processes, regex, zip,
password scoring, type predicates, RND/SQR/LOG/LN, classic strings
(LEFT/RIGHT/MID/INSTR/UPPER/LOWER), printed-report PDFs, plus regressions
for the database, filesystem, date, class/hoisting/comment features — and
it even exercises `--compile` and `--build` from within itself.
