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
| `bench.txt`   | `python basic.py examples/bench.txt` | nothing (try `--jit` too) |

Also useful:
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
