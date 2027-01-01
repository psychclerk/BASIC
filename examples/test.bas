# test.bas
# Super-comprehensive PyBASIC test suite: exercises every builtin registered
# by basic.py (core names + Extended Builtins I + Extended Builtins II /
# ABASIC tier 1-3) and the gui.py API families, in one file.
#
#     python basic.py examples/test.bas
#
# Because it builds real widgets it is a GUI-dialect script: like the other
# GUI examples it requires wxPython + a display (run it exactly as shown
# above; basic.py routes it through gui.py automatically).  Without wx the
# CREATE blocks cannot be preprocessed and the suite cannot run - use
# testsuite.txt for a purely headless check.

IMPORT gui
IMPORT time AS tm
IMPORT sys

# ---------------------------------------------------------------
# Harness
# ---------------------------------------------------------------
passed = 0
failed = 0
failures = []

SUB run_test(name, fn)
    PRINT "test: " + name
    TRY
        fn()
        passed = passed + 1
    CATCH AssertionError AS e
        failed = failed + 1
        failures = failures + [name + ": " + str(e)]
    CATCH PyBASICException AS e
        failed = failed + 1
        failures = failures + [name + ": unexpected " + str(e)]
    END TRY
END SUB

SUB eq(actual, expected, label)
    IF actual != expected THEN
        ASSERT FALSE, label + " expected " + str(expected) + " got " + str(actual)
    END IF
END SUB

SUB is_true(value, label)
    IF NOT value THEN
        ASSERT FALSE, label
    END IF
END SUB

SUB is_false(value, label)
    IF value THEN
        ASSERT FALSE, label
    END IF
END SUB

SUB near(actual, expected, label)
    IF NOT (ABS(actual - expected) < 0.0001) THEN
        ASSERT FALSE, label + " expected ~" + str(expected) + " got " + str(actual)
    END IF
END SUB

SUB ok(fn)
    TRY
        fn()
    CATCH PyBASICException AS e
        ASSERT FALSE, "unexpected: " + str(e)
    CATCH Exception AS e
        ASSERT FALSE, "unexpected: " + str(e)
    END TRY
END SUB

SUB raises(fn)
    TRY
        fn()
    CATCH Exception AS e
        RETURN
    END TRY
    ASSERT FALSE, "expected an exception"
END SUB

# shared state for the GUI section and event-handler tests
S = {"clicked": 0, "changed": 0, "done": [], "err": [], "topic": [""], "sel": [""]}

' an apostrophe comment line, plus an inline one
PRINT "PyBASIC comprehensive test suite (basic.py + gui.py)"
PRINT

# ================================================================
# PART A1 - LANGUAGE CORE
# ================================================================

# ---------------------------------------------------------------
# 1. Literals and arithmetic
# ---------------------------------------------------------------
SUB test_literals()
    eq(42, 42, "int")
    eq(3.5, 3.5, "float")
    eq("hi", "hi", "string")
    eq(TRUE, TRUE, "true")
    eq(FALSE, FALSE, "false")
    eq(NULL, NULL, "null")
    eq(NOTHING, NULL, "NOTHING alias")
END SUB

SUB test_arithmetic()
    eq(1 + 2, 3, "add")
    eq(5 - 3, 2, "sub")
    eq(4 * 6, 24, "mul")
    eq(7 / 2, 3.5, "truediv")
    eq(7 // 2, 3, "floordiv")
    eq(7 % 2, 1, "mod")
    eq(2 ** 10, 1024, "power")
    eq(-(3 - 5), 2, "unary minus")
    near(1 / 3, 0.333333, "float division")
END SUB

SUB test_comparison_logic()
    is_true(1 < 2 AND 2 <= 2 AND 3 > 2 AND 3 >= 3, "ordering")
    is_true(1 == 1 AND 1 != 2, "equality")
    is_true("a" < "b", "string ordering")
    is_true(TRUE OR FALSE, "or")
    is_false(NOT TRUE, "not")
    is_true(5 IN [1, 5], "in list")
    is_false(5 IN (1, 2), "in tuple")
    is_true("x" IN {"x": 1}, "in dict keys")
    is_true(1 IS 1, "is")
    is_true(1 IS NOT NULL, "is not")
    is_false(3 IN [1, 2], "not in via is_false")
END SUB

SUB test_strings()
    s = "Hello, World"
    eq(s.upper(), "HELLO, WORLD", "str.upper")
    eq(s.lower(), "hello, world", "str.lower")
    eq(s.startswith("Hello"), TRUE, "startswith")
    eq(s.endswith("World"), TRUE, "endswith")
    eq(s.find("World"), 7, "find")
    eq(s.replace("World", "PyBASIC"), "Hello, PyBASIC", "replace")
    eq(s.split(", "), ["Hello", "World"], "split")
    eq(s.strip(), s, "strip no-op")
    eq("-".join(["a", "b"]), "a-b", "join")
    eq("a,b,c".split(","), ["a", "b", "c"], "literal split")
    eq("x" * 3, "xxx", "string repeat")
    eq("abc"[1:], "bc", "slice from")
    eq("abc"[:2], "ab", "slice to")
    eq("abcdef"[1:4], "bcd", "slice range")
    eq("abcdef"[::-1], "fedcba", "reversed slice")
    eq(LEN("abc"), 3, "LEN")
    eq("x is ${s}", "x is ${s}", "no accidental interpolation")
    eq("x is ${1 + 2}", "x is 3", "interpolation")
    eq("tab\tnewline\n", "tab\tnewline\n", "escapes")
END SUB

SUB test_lists()
    a = [3, 1, 2]
    a.append(4)
    eq(a, [3, 1, 2, 4], "append")
    eq(a.pop(), 4, "pop")
    eq(SORTED(a), [1, 2, 3], "sorted")
    a.sort()
    eq(a, [1, 2, 3], "sort in place")
    eq(a.reverse(), NULL, "reverse returns None")
    eq(a, [3, 2, 1], "reversed in place")
    b = [1, 2] + [3]
    eq(b, [1, 2, 3], "concat")
    eq([0] * 3, [0, 0, 0], "repeat")
    eq(LEN(b), 3, "len")
    eq(b[0], 1, "index")
    eq(b[-1], 3, "negative index")
    b[0] = 9
    eq(b[0], 9, "item assign")
    eq(b.index(2), 1, "index of")
    eq(b.count(9), 1, "count")
    b.insert(1, 5)
    eq(b, [9, 5, 2, 3], "insert")
    b.remove(5)
    eq(b, [9, 2, 3], "remove")
    is_true(2 IN b, "contains")
END SUB

SUB test_tuples_dicts_sets()
    t = (1, "two", 3.0)
    eq(t[1], "two", "tuple index")
    eq(LEN(t), 3, "tuple len")
    a, b = 1, 2
    eq(a + b, 3, "multiple assign")
    a, b = b, a
    eq(a * 10 + b, 21, "swap")
    d = {"a": 1, "b": 2}
    eq(d["a"], 1, "dict get")
    d["c"] = 3
    eq(d["c"], 3, "dict set")
    eq(LEN(d), 3, "dict len")
    is_true("a" IN d, "dict in")
    eq(d.get("z", 0), 0, "dict.get default")
    is_true(sorted(d.keys()) == ["a", "b", "c"], "dict keys")
    eq(sorted(d.values()), [1, 2, 3], "dict values")
    d.pop("b")
    is_false("b" IN d, "dict pop")
    s = set([1, 2, 2, 3])
    eq(LEN(s), 3, "set dedupe")
    is_true(2 IN s, "set in")
END SUB

SUB test_slices()
    a = [0, 1, 2, 3, 4, 5]
    eq(a[1:4], [1, 2, 3], "list slice")
    eq(a[::2], [0, 2, 4], "step slice")
    eq(a[-2:], [4, 5], "tail slice")
    eq(a[4:1:-1], [4, 3, 2], "negative step")
END SUB

SUB test_comprehensions()
    eq([x * 2 FOR x IN [1, 2, 3]], [2, 4, 6], "list comp")
    eq([x FOR x IN range(10) IF x % 2 == 0], [0, 2, 4, 6, 8], "filtered comp")
    eq({x: x * x FOR x IN [1, 2, 3]}, {1: 1, 2: 4, 3: 9}, "dict comp")
    eq([[y FOR y IN range(x)] FOR x IN [1, 2, 3]], [[0], [0, 1], [0, 1, 2]], "nested comp")
END SUB

SUB test_control_flow()
    total = 0
    FOR i = 1, 10 DO
        total = total + i
    END FOR
    eq(total, 55, "numeric for")
    total = 0
    FOR x IN [1, 2, 3] DO
        total = total + x
    END FOR
    eq(total, 6, "collection for")
    n = 0
    WHILE n < 5 DO
        n = n + 1
    END WHILE
    eq(n, 5, "while")
    acc = []
    FOR i = 1, 10 DO
        IF i % 2 == 0 THEN
            CONTINUE
        END IF
        IF i > 6 THEN
            BREAK
        END IF
        acc.append(i)
    END FOR
    eq(acc, [1, 3, 5], "break/continue")
    eq(switcher(1), "one", "switch case")
    eq(switcher(3), "small", "multi case")
    eq(switcher(15), "teens", "case range")
    eq(switcher(99), "other", "case default")
END SUB

SUB switcher(n)
    SWITCH n
        CASE 1
            RETURN "one"
        CASE 2, 3
            RETURN "small"
        CASE 10..20
            RETURN "teens"
        CASE ELSE
            RETURN "other"
    END SWITCH
END SUB

SUB test_functions()
    eq(add(2, 3), 5, "positional")
    eq(add(2), 12, "default arg")
    eq(variadic(1, 2, 3), 6, "*args")
    eq(keyworded(1, 2, x = 10), 13, "**kwargs")
    eq(factorial(5), 120, "recursion")
    eq(apply_twice(LAMBDA x: x + 1, 1), 3, "function as value")
END SUB

SUB add(a, b = 10)
    RETURN a + b
END SUB

SUB variadic(*args)
    total = 0
    FOR a IN args DO
        total = total + a
    END FOR
    RETURN total
END SUB

SUB keyworded(a, b, **kw)
    RETURN a + b + kw.get("x", 0)
END SUB

SUB factorial(n)
    IF n <= 1 THEN
        RETURN 1
    END IF
    RETURN n * factorial(n - 1)
END SUB

SUB apply_twice(f, v)
    RETURN f(f(v))
END SUB

SUB test_lambdas_closures()
    double = LAMBDA x: x * 2
    eq(double(5), 10, "lambda")
    eq(sorted([3, 1, 2], key = LAMBDA x: -x), [3, 2, 1], "lambda key")
    SUB make_counter()
        count = 0
        SUB inc()
            count = count + 1
            RETURN count
        END SUB
        RETURN inc
    END SUB
    c = make_counter()
    c()
    eq(c(), 2, "closure state")
END SUB

SUB test_classes()
    CLASS Animal
        SUB new(name)
            self.name = name
        END SUB
        SUB speak()
            RETURN self.name + " makes a sound"
        END SUB
        SUB kind()
            RETURN "animal"
        END SUB
    END CLASS

    CLASS Dog(Animal)
        SUB speak()
            RETURN self.name + " barks"
        END SUB
    END CLASS

    CLASS Puppy EXTENDS Dog
        SUB speak()
            RETURN super.speak() + " softly"
        END SUB
    END CLASS

    CLASS A
        SUB from_a()
            RETURN "a"
        END SUB
    END CLASS
    CLASS B
        SUB from_b()
            RETURN "b"
        END SUB
    END CLASS
    CLASS C EXTENDS A, B
        SUB both()
            RETURN self.from_a() + self.from_b()
        END SUB
    END CLASS

    a = Animal("Cat")
    eq(a.speak(), "Cat makes a sound", "base method")
    eq(a.kind(), "animal", "second method")
    d = Dog("Rex")
    eq(d.speak(), "Rex barks", "override")
    eq(d.kind(), "animal", "inherited method")
    p = Puppy("Bit")
    eq(p.speak(), "Bit barks softly", "super chain")
    is_true(ISINSTANCE(p, Dog) AND ISINSTANCE(p, Animal), "ISINSTANCE chain")
    is_false(ISINSTANCE(a, Dog), "ISINSTANCE negative")
    is_true(ISSUBCLASS(Puppy, Dog) AND ISSUBCLASS(Dog, Animal), "ISSUBCLASS")
    is_false(ISSUBCLASS(Animal, Dog), "ISSUBCLASS negative")
    c = C()
    eq(c.both(), "ab", "multiple inheritance MRO")
END SUB

SUB test_exceptions()
    TRY
        RAISE ValueError("boom")
        ASSERT FALSE, "not reached"
    CATCH ValueError AS e
        eq(str(e), "boom", "raise/catch")
    END TRY
    caught = ""
    TRY
        x = 1 / 0
    CATCH ZeroDivisionError AS e
        caught = "div"
    FINALLY
        caught = caught + "-fin"
    END TRY
    eq(caught, "div-fin", "finally")
    order = []
    TRY
        TRY
            RAISE KeyError("k")
        FINALLY
            order.append("inner-fin")
        END TRY
    CATCH KeyError AS e
        order.append("outer")
    END TRY
    eq(order, ["inner-fin", "outer"], "finally propagates")
    eq(catch_all(LAMBDA: 1 / 0), "caught", "CATCH Exception raw")
    eq(catch_parse(), "caught", "CATCH Exception interop ParseError")
    eq(rethrower(), "rethrown", "re-raise inside CATCH")
END SUB

SUB rethrower()
    TRY
        RAISE ValueError("v1")
    CATCH ValueError AS e
        TRY
            RAISE ValueError("v2")
        CATCH ValueError AS e2
            RETURN "rethrown"
        END TRY
    END TRY
    RETURN "none"
END SUB

SUB catch_all(fn)
    TRY
        fn()
    CATCH Exception AS e
        RETURN "caught"
    END TRY
    RETURN "none"
END SUB

SUB catch_parse()
    TRY
        toks = basic.Lexer("IF TRUE THEN", "t").tokenize()
        p = basic.Parser(toks, "t", "IF TRUE THEN")
        p.parse()
    CATCH Exception AS e
        RETURN "caught"
    END TRY
    RETURN "none"
END SUB

SUB test_imports()
    IMPORT math AS mathmod
    FROM math IMPORT sqrt, pi
    near(mathmod.sqrt(9), 3.0, "aliased module")
    near(sqrt(16), 4.0, "from import")
    is_true(pi > 3.14 AND pi < 3.15, "pi")
    IMPORT json
    eq(json.loads("[1, 2]"), [1, 2], "json.loads")
    eq(json.dumps({"a": 1}), "{\"a\": 1}", "json.dumps")
    IMPORT time
    is_true(time.time() > 1000000000, "time.time")
END SUB

# basic must be importable for the interop test above and the IDE
IMPORT basic

# ---------------------------------------------------------------
# 2. Core builtins
# ---------------------------------------------------------------
SUB test_core_type_builtins()
    eq(TYPE(1), "int", "TYPE int")
    eq(TYPE("s"), "str", "TYPE str")
    eq(TYPE([1]), "list", "TYPE list")
    eq(TYPE({"a": 1}), "dict", "TYPE dict")
    eq(TYPE(NULL), "NoneType", "TYPE null")
    eq(TYPE(TRUE), "bool", "TYPE bool")
    eq(INT("42"), 42, "INT str")
    eq(INT(3.99), 3, "INT truncates")
    eq(INT(TRUE), 1, "INT bool")
    eq(FLOAT("2.5"), 2.5, "FLOAT str")
    eq(STR(12), "12", "STR")
    eq(BOOL(0), FALSE, "BOOL zero")
    eq(BOOL(""), FALSE, "BOOL empty")
    eq(BOOL([]), FALSE, "BOOL empty list")
    eq(BOOL("x"), TRUE, "BOOL truthy")
END SUB

SUB test_core_sequence_builtins()
    eq(LEN([1, 2, 3]), 3, "LEN list")
    eq(MIN(3, 1, 2), 1, "MIN")
    eq(MAX(3, 1, 2), 3, "MAX")
    eq(SUM([1, 2, 3]), 6, "SUM")
    eq(ABS(-7), 7, "ABS")
    eq(ROUND(2.567, 2), 2.57, "ROUND digits")
    eq(ROUND(2.5), 2, "ROUND banker")
    eq(list(RANGE(4)), [0, 1, 2, 3], "RANGE stop")
    eq(list(RANGE(1, 5)), [1, 2, 3, 4], "RANGE start-stop")
    eq(list(RANGE(0, 10, 3)), [0, 3, 6, 9], "RANGE step")
    eq(list(ENUMERATE(["a", "b"])), [(0, "a"), (1, "b")], "ENUMERATE")
    eq(list(ZIP([1, 2], ["a", "b"])), [(1, "a"), (2, "b")], "ZIP")
    eq(list(MAP(LAMBDA x: x + 1, [1, 2])), [2, 3], "MAP")
    eq(list(FILTER(LAMBDA x: x > 1, [1, 2, 3])), [2, 3], "FILTER")
    eq(SORTED([3, 1, 2]), [1, 2, 3], "SORTED")
    eq(list(REVERSED([1, 2, 3])), [3, 2, 1], "REVERSED")
    eq(ANY([0, 1]), TRUE, "ANY")
    eq(ALL([1, 0]), FALSE, "ALL")
    eq(list(ITER([1, 2])), [1, 2], "ITER")
    it = iter([9])
    eq(next(it), 9, "NEXT")
    eq(list(tup([1, 2])), [1, 2], "TUP")
END SUB

SUB tup(x)
    RETURN tuple(x)
END SUB

SUB test_core_value_builtins()
    eq(ORD("A"), 65, "ORD")
    eq(CHR(66), "B", "CHR")
    eq(HEX(255), "0xff", "HEX")
    eq(BIN(5), "0b101", "BIN")
    is_true(CALLABLE(len), "CALLABLE")
    is_false(CALLABLE(3), "CALLABLE negative")
    d = {"k": 5}
    is_true(HASATTR(d, "keys"), "HASATTR")
    eq(GETATTR(d, "k2", 7), 7, "GETATTR default")
    eq(REPR("x"), "'x'", "REPR")
    is_true(ID(1) == ID(1), "ID small ints")
    is_true(HASH("a") == HASH("a"), "HASH stable")
    eq(FORMAT(3.14159, ".2f"), "3.14", "FORMAT spec")
    eq(FORMAT(7, "03d"), "007", "FORMAT pad")
END SUB

SUB test_open_files()
    p = "tfile.txt"
    f = OPEN(p, "w")
    f.write("line1\n")
    f.write("line2\n")
    f.close()
    f = OPEN(p, "r")
    eq(f.readline().strip(), "line1", "readline")
    rest = f.read()
    eq(rest.strip(), "line2", "read rest")
    f.close()
    f = OPEN(p, "r")
    lines = f.readlines()
    f.close()
    eq(LEN(lines), 2, "readlines")
    f = OPEN(p, "a")
    f.write("line3")
    f.close()
    f = OPEN(p, "r")
    eq(LEN(f.read()), 17, "append")
    f.close()
    DELETE_FILE(p)
END SUB

# ---------------------------------------------------------------
# 3. Extended builtins I (SEPL): database, files, strings, dates
# ---------------------------------------------------------------
SUB test_database()
    DELETE_FILE("ttest.db")
    OPEN_DATABASE("ttest.db")
    eq(DB_EXECUTE("CREATE TABLE people (id INTEGER PRIMARY KEY, name TEXT, age INT)"), 0, "DB_EXECUTE ddl")
    rid = DB_INSERT("people", {"name": "Ada", "age": 36})
    is_true(rid > 0, "DB_INSERT rowid")
    DB_INSERT("people", {"name": "Ben", "age": 24})
    rows = DB_QUERY("SELECT * FROM people ORDER BY age DESC")
    eq(LEN(rows), 2, "DB_QUERY all")
    eq(rows[0]["name"], "Ada", "DB_QUERY order")
    rows = DB_QUERY("SELECT * FROM people WHERE age > ?", 30)
    eq(LEN(rows), 1, "DB_QUERY parameter")
    eq(DB_EXECUTE("UPDATE people SET age = ? WHERE name = ?", 37, "Ada"), 1, "DB_EXECUTE update")
    eq(LEN(DB_FIND("people", {"age": 37})), 1, "DB_FIND")
    eq(DB_FIND("people", {"age": 999}), [], "DB_FIND empty")
    eq(DB_FIND("people", {"name": "Ben"}, TRUE)["age"], 24, "DB_FIND single")
    DB_UPDATE("people", {"age": 25}, {"name": "Ben"})
    eq(DB_FIND("people", {"age": 25})[0]["name"], "Ben", "DB_UPDATE")
    DB_ADD_COLUMN("people", "note", "TEXT")
    DB_UPDATE("people", {"note": "x"}, {"name": "Ada"})
    eq(DB_FIND("people", {"note": "x"})[0]["name"], "Ada", "DB_ADD_COLUMN")
    DB_DELETE("people", {"name": "Ben"})
    eq(LEN(DB_FIND("people", {"name": "Ben"})), 0, "DB_DELETE")
    DB_CLOSE()
    DELETE_FILE("ttest.db")
END SUB

SUB test_filesystem()
    MAKE_DIRECTORY("tdir")
    f = OPEN("tdir/x.txt", "w")
    f.write("hello")
    f.close()
    is_true(IS_FILE("tdir/x.txt"), "IS_FILE")
    is_true(IS_DIRECTORY("tdir"), "IS_DIRECTORY")
    is_false(IS_DIRECTORY("tdir/x.txt"), "IS_DIRECTORY negative")
    eq(FILE_SIZE("tdir/x.txt"), 5, "FILE_SIZE")
    COPY_FILE("tdir/x.txt", "tdir/y.txt")
    is_true(FILE_EXISTS("tdir/y.txt"), "COPY_FILE")
    MOVE_FILE("tdir/y.txt", "tdir/z.txt")
    is_false(FILE_EXISTS("tdir/y.txt"), "MOVE_FILE moved away")
    is_true("z.txt" IN LIST_DIRECTORY("tdir"), "LIST_DIRECTORY")
    here = CURRENT_DIRECTORY()
    is_true(CHANGE_DIRECTORY("tdir"), "CHANGE_DIRECTORY in")
    eq(CURRENT_DIRECTORY()[-4:], "tdir", "CURRENT_DIRECTORY follows")
    CHANGE_DIRECTORY(here)
    DELETE_FILE("tdir/x.txt")
    DELETE_FILE("tdir/z.txt")
    REMOVE_DIRECTORY("tdir")
    is_false(FILE_EXISTS("tdir"), "REMOVE_DIRECTORY")
END SUB

SUB test_string_helpers()
    eq(SPLIT("a,b,c", ","), ["a", "b", "c"], "SPLIT")
    eq(JOIN(["a", 1, TRUE], "-"), "a-1-True", "JOIN mixed")
    eq(REPLACE("aaa", "a", "b"), "bbb", "REPLACE")
    eq(TRIM("  x  "), "x", "TRIM")
    eq(AVERAGE([2, 4, 6]), 4.0, "AVERAGE")
    is_true(IS_NUMERIC("42"), "IS_NUMERIC int str")
    is_true(IS_NUMERIC("3.14"), "IS_NUMERIC float str")
    is_false(IS_NUMERIC("x"), "IS_NUMERIC text")
    is_false(IS_NUMERIC(TRUE), "IS_NUMERIC bool")
END SUB

SUB test_dates()
    now = NOW()
    today = TODAY()
    eq(LEN(today), 10, "TODAY length")
    eq(today[4:5], "-", "TODAY dashes")
    is_true(LEN(now) >= 19, "NOW length")
    eq(DATE_ADD("2024-01-31", months = 1), "2024-02-29", "DATE_ADD month clamp")
    eq(DATE_ADD("2024-03-10", days = 1), "2024-03-11", "DATE_ADD days")
    eq(DATE_ADD("2024-03-01", days = -1), "2024-02-29", "DATE_ADD negative days")
    eq(DATE_DIFF("2024-03-11", "2024-03-01"), 10, "DATE_DIFF")
    eq(DATE_DIFF("2024-03-01", "2024-03-11"), -10, "DATE_DIFF negative")
    eq(DATE_FORMAT("2024-03-11", "%d/%m/%Y"), "11/03/2024", "DATE_FORMAT")
    raises(LAMBDA: DATE_ADD("not-a-date"))
END SUB

# ---------------------------------------------------------------
# 4. Extended builtins II (ABASIC tiers 1-3)
# ---------------------------------------------------------------
SUB task_compute(a, b)
    tm.sleep(0.05)
    RETURN a * b
END SUB

SUB task_boom()
    tm.sleep(0.02)
    RAISE ValueError("task exploded")
END SUB

SUB task_loop()
    FOR i = 1, 100 DO
        tm.sleep(0.02)
        TASK_YIELD()
    END FOR
    RETURN "never"
END SUB

SUB on_task_done(value)
    S["done"].append(value)
END SUB

SUB on_task_error(msg)
    S["err"].append(msg)
END SUB

SUB test_task_lifecycle()
    TASK_RUN("t1", "task_compute", 6, 7)
    is_true(TASK_RUNNING("t1"), "TASK_RUNNING")
    is_false(TASK_DONE("t1"), "TASK_DONE false while running")
    is_true(TASK_COUNT() >= 1, "TASK_COUNT running")
    eq(AWAIT("t1"), 42, "AWAIT string id")
    is_true(TASK_DONE("t1"), "TASK_DONE")
    is_false(TASK_RUNNING("t1"), "TASK_RUNNING false after done")
    eq(TASK_RESULT("t1"), 42, "TASK_RESULT")
    eq(TASK_ERROR("t1"), NULL, "TASK_ERROR none")
    eq(TASK_COUNT(), 0, "TASK_COUNT idle")
END SUB

SUB test_task_error()
    TASK_RUN("t2", "task_boom")
    TRY
        AWAIT("t2")
        ASSERT FALSE, "AWAIT on failed task should raise"
    CATCH RuntimeError AS e
        is_true(str(e).find("task exploded") > -1, "error message propagates")
    END TRY
    is_true(TASK_ERROR("t2") != NULL, "TASK_ERROR set")
    is_true(TASK_DONE("t2"), "failed task is done")
END SUB

SUB test_task_on_done()
    TASK_ON("t3", "DONE", on_task_done)
    TASK_RUN("t3", "task_compute", 5, 5)
    FOR i = 1, 100 DO
        IF LEN(S["done"]) > 0 THEN
            BREAK
        END IF
        tm.sleep(0.02)
    END FOR
    eq(S["done"], [25], "TASK_ON DONE fires handler(value)")
END SUB

SUB test_task_on_error()
    TASK_ON("t4", "ERROR", on_task_error)
    TASK_RUN("t4", "task_boom")
    FOR i = 1, 100 DO
        IF LEN(S["err"]) > 0 THEN
            BREAK
        END IF
        tm.sleep(0.02)
    END FOR
    is_true(LEN(S["err"]) == 1, "TASK_ON ERROR fires handler(message)")
END SUB

SUB test_task_cancel()
    TASK_RUN("t5", "task_loop")
    tm.sleep(0.15)
    is_true(TASK_RUNNING("t5"), "still running before cancel")
    TASK_CANCEL("t5")
    is_true(TASK_WAIT("t5", 5), "TASK_WAIT after cancel")
    is_true(TASK_CANCELLED("t5"), "TASK_CANCELLED")
    eq(TASK_RESULT("t5"), NULL, "cancelled task has no result")
END SUB

SUB test_http()
    raises(LAMBDA: HTTP_GET("http://127.0.0.1:1/unreachable", {"TIMEOUT": 2}))
    raises(LAMBDA: HTTP_POST("http://127.0.0.1:1/unreachable", {"a": 1}, {"TIMEOUT": 2}))
    raises(LAMBDA: HTTP_REQUEST("http://127.0.0.1:1/x", {"TIMEOUT": 2}))
    raises(LAMBDA: HTTP_DOWNLOAD("http://127.0.0.1:1/x", "tdl.bin", {"TIMEOUT": 2}))
    is_false(FILE_EXISTS("tdl.bin"), "failed download leaves no file")
    raises(LAMBDA: HTTP_GET("not a url"))
END SUB

SUB test_config()
    CONFIG_USE("pybasic-test-suite")
    CONFIG_DELETE("volume")
    CONFIG_DELETE("nested")
    is_false(CONFIG_HAS("volume"), "CONFIG_HAS before SET")
    CONFIG_SET("volume", 7)
    is_true(CONFIG_HAS("volume"), "CONFIG_HAS after SET")
    eq(CONFIG_GET("volume", 0), 7, "CONFIG_GET round trip")
    eq(CONFIG_GET("missing", "dflt"), "dflt", "CONFIG_GET default")
    CONFIG_SET("volume", 9)
    eq(CONFIG_GET("volume", 0), 9, "CONFIG_SET overwrite")
    CONFIG_SET("label", "hi")
    eq(CONFIG_GET("label", ""), "hi", "CONFIG_GET string")
    CONFIG_SET("flag", FALSE)
    eq(CONFIG_GET("flag", TRUE), FALSE, "CONFIG_GET bool")
    CONFIG_SET("nested", {"a": [1, 2]})
    eq(CONFIG_GET("nested", NULL)["a"], [1, 2], "CONFIG_GET dict/list")
    CONFIG_DELETE("volume")
    CONFIG_DELETE("label")
    CONFIG_DELETE("flag")
    CONFIG_DELETE("nested")
    is_false(CONFIG_HAS("volume"), "CONFIG_DELETE")
END SUB

SUB test_process()
    out = PROCESS_OUTPUT(sys.executable, ["-c", "print(7)"])
    eq(out.strip(), "7", "PROCESS_OUTPUT captures stdout")
    rc = PROCESS_RUN(sys.executable, ["-c", "print(7)"])
    eq(rc, 0, "PROCESS_RUN exit code")
    job = PROCESS_START(sys.executable, ["-c", "print(11)"])
    FOR i = 1, 100 DO
        IF PROCESS_DONE(job) THEN
            BREAK
        END IF
        tm.sleep(0.02)
    END FOR
    is_true(PROCESS_DONE(job), "PROCESS_DONE")
    eq(PROCESS_RESULT(job), 0, "PROCESS_RESULT exit code")
    line = PROCESS_READLINE(job)
    eq(line.strip(), "11", "PROCESS_READLINE first line")
    eq(PROCESS_READLINE(job), NULL, "PROCESS_READLINE drained -> NULL")
    raises(LAMBDA: PROCESS_READLINE("no-such-job"))
END SUB

SUB test_regex()
    is_true(REGEX_MATCH("[0-9]+", "123abc"), "REGEX_MATCH prefix")
    is_false(REGEX_MATCH("[0-9]+", "abc123"), "REGEX_MATCH anchored miss")
    eq(REGEX_FIND("[0-9]+", "ab12cd34"), "12", "REGEX_FIND first")
    eq(REGEX_FIND("[0-9]+", "abcd"), NULL, "REGEX_FIND none -> NULL")
    eq(REGEX_FIND("([a-z])([0-9])", "x5"), "x5", "REGEX_FIND group 0")
    eq(REGEX_FIND("([a-z])([0-9])", "x5", 2), "5", "REGEX_FIND group 2")
    eq(REGEX_FINDALL("[0-9]+", "ab12cd34"), ["12", "34"], "REGEX_FINDALL")
    eq(REGEX_FINDALL("[0-9]+", "abc"), [], "REGEX_FINDALL empty")
    eq(REGEX_REPLACE("[0-9]+", "#", "a1b22"), "a#b#", "REGEX_REPLACE")
END SUB

SUB test_zip()
    f = OPEN("tzip_a.txt", "w")
    f.write("alpha")
    f.close()
    f = OPEN("tzip_b.txt", "w")
    f.write("beta")
    f.close()
    DELETE_FILE("tzip.arc")
    ZIP_CREATE("tzip.arc", "tzip_a.txt")
    ZIP_ADD("tzip.arc", "tzip_b.txt")
    names = ZIP_LIST("tzip.arc")
    eq(LEN(names), 2, "ZIP_LIST count")
    is_true("tzip_a.txt" IN names, "ZIP_LIST names")
    MAKE_DIRECTORY("tzout")
    ZIP_EXTRACT("tzip.arc", "tzout")
    f = OPEN("tzout/tzip_a.txt", "r")
    eq(f.read(), "alpha", "ZIP_EXTRACT round trip")
    f.close()
    DELETE_FILE("tzip.arc")
    DELETE_FILE("tzout/tzip_a.txt")
    DELETE_FILE("tzout/tzip_b.txt")
    REMOVE_DIRECTORY("tzout")
    DELETE_FILE("tzip_a.txt")
    DELETE_FILE("tzip_b.txt")
END SUB

SUB test_password()
    weak = PASSWORD_STRENGTH("abc")
    strong = PASSWORD_STRENGTH("Str0ng!Pass")
    eq(weak, 12, "PASSWORD_STRENGTH single class")
    eq(strong, 100, "PASSWORD_STRENGTH strong")
    eq(PASSWORD_LABEL("abc"), "VERY WEAK", "PASSWORD_LABEL weak")
    is_true(PASSWORD_LABEL("Str0ng!Pass") != "VERY WEAK", "PASSWORD_LABEL strong")
    is_true(PASSWORD_VALID("Str0ng!Pass", 8), "PASSWORD_VALID ok")
    is_false(PASSWORD_VALID("abc", 8), "PASSWORD_VALID short")
    is_false(PASSWORD_VALID("onlylower", 8), "PASSWORD_VALID one class")
END SUB

SUB test_predicates()
    is_true(IS_NULL(NULL), "IS_NULL")
    is_false(IS_NULL(0), "IS_NULL zero")
    is_true(IS_NUMBER(42) AND IS_NUMBER(3.5), "IS_NUMBER")
    is_false(IS_NUMBER(TRUE), "IS_NUMBER excludes bool")
    is_true(IS_STRING("x"), "IS_STRING")
    is_true(IS_BOOLEAN(TRUE) AND IS_BOOLEAN(FALSE), "IS_BOOLEAN")
    is_false(IS_BOOLEAN(0), "IS_BOOLEAN zero")
    is_true(IS_LIST([1]), "IS_LIST")
    is_false(IS_LIST((1,)), "IS_LIST tuple")
    is_true(IS_DICT({}), "IS_DICT")
    is_false(IS_DICT([]), "IS_DICT list")
    is_true(IS_NUMERIC("42"), "IS_NUMERIC")
END SUB

SUB test_math()
    r = RND()
    is_true(r >= 0 AND r < 1, "RND range")
    is_true(RND(10) < 10, "RND scaled")
    eq(SQR(16), 4.0, "SQR")
    near(SQR(2) * SQR(2), 2.0, "SQR irrational")
    eq(LOG(100), 2.0, "LOG base 10")
    eq(LOG(1000), 3.0, "LOG 1000")
    eq(LN(1), 0.0, "LN 1")
    near(LN(2), 0.6931, "LN 2")
    raises(LAMBDA: SQR(-1))
    raises(LAMBDA: LOG(0))
    raises(LAMBDA: LN(0))
END SUB

SUB test_classic_strings()
    eq(LEFT("hello", 2), "he", "LEFT")
    eq(LEFT("hello", 99), "hello", "LEFT beyond length")
    eq(LEFT("hello", 0), "", "LEFT zero")
    eq(RIGHT("hello", 2), "lo", "RIGHT")
    eq(RIGHT("hello", 99), "hello", "RIGHT beyond length")
    eq(MID("hello", 2, 3), "ell", "MID middle")
    eq(MID("hello", 4), "lo", "MID open-ended")
    eq(MID("hello", 10, 3), "", "MID past end")
    raises(LAMBDA: MID("hello", 0))
    eq(INSTR("hello", "ll"), 3, "INSTR 1-based")
    eq(INSTR("hello", "z"), 0, "INSTR absent")
    eq(INSTR("hello", "h"), 1, "INSTR first")
    eq(INSTR("banana", "na", 4), 5, "INSTR from start")
    eq(UPPER("aBc1"), "ABC1", "UPPER")
    eq(LOWER("aBc1"), "abc1", "LOWER")
END SUB

SUB test_wsocket()
    raises(LAMBDA: WSOCKET_OPEN("dead", "ws://127.0.0.1:1/ws"))
    eq(WSOCKET_OPENED("dead"), FALSE, "WSOCKET_OPENED false")
    eq(WSOCKET_COUNT(), 0, "WSOCKET_COUNT zero")
    raises(LAMBDA: WSOCKET_SEND("dead", "x"))
    raises(LAMBDA: WSOCKET_RECV("dead", 1))
    WSOCKET_CLOSE("never-opened")
END SUB

SUB test_print_pdf()
    PRINT_CLEAR()
    PRINT_TEXT("page one line")
    PRINT_TEXT("page one more")
    PRINT_PAGEBREAK()
    PRINT_TEXT("page two line")
    n = PRINT_PDFSAVE("treport.pdf", "Test Report")
    eq(n, 2, "PDF page count")
    f = OPEN("treport.pdf", "rb")
    head = f.read(8)
    f.close()
    eq(head.decode("latin-1"), "%PDF-1.4", "PDF magic header")
    PRINT_CLEAR()
    DELETE_FILE("treport.pdf")
END SUB

# ---------------------------------------------------------------
# 5. Misc regression
# ---------------------------------------------------------------
SUB test_comments()
    x = 1  ' inline apostrophe comment
    # hash comment
    eq(x, 1, "comments ignored")
END SUB

SUB test_hoisting()
    eq(early_value(), 42, "FUNCTION hoisted above its definition")
END SUB

early_value_was_called = FALSE

FUNCTION early_value()
    RETURN 42
END FUNCTION

early = early_value()

SUB do_pass()
    PASS
END SUB

SUB test_assert_pass()
    ASSERT TRUE, "assert passes silently"
    ok(do_pass)
END SUB

# ================================================================
# PART B - GUI API (needs wxPython + a display)
# ================================================================

SUB gui_build()
    CREATE WINDOW gw
        TITLE = "API test window"
        WIDTH = 800
        HEIGHT = 600
        ON CLOSE DO
            nothing()
        END ON

        CREATE MENUBAR mb
            CREATE MENU m1
                TITLE = "File"
                ITEMS = [["Save", on_menu, "CTRL+S"], ["-", nothing], ["Quit", on_menu]]
            END CREATE
        END CREATE

        CREATE VBOX root
            PADDING = 6
            SPACING = 6

            CREATE HBOX row1
                CREATE LABEL lbl
                    TEXT = "label text"
                END CREATE
                CREATE BUTTON btn
                    TEXT = "click me"
                    ON CLICK DO
                        on_click()
                    END ON
                END CREATE
                CREATE ENTRY ent
                    TEXT = "entry"
                    ON CHANGE DO
                        on_change()
                    END ON
                END CREATE
                CREATE SEARCH srch
                    TEXT = "search"
                END CREATE
            END CREATE

            CREATE HBOX row2
                CREATE TEXTAREA txt
                    TEXT = "textarea"
                    ROWS = 3
                END CREATE
                CREATE CHECKBOX chk
                    TEXT = "check"
                    CHECKED = TRUE
                END CREATE
                CREATE RADIO rad
                    TEXT = "radio"
                END CREATE
            END CREATE

            CREATE HBOX row3
                CREATE COMBOBOX cmb
                    ITEMS = ["one", "two", "three"]
                END CREATE
                CREATE CHOICE chc
                    ITEMS = ["alpha", "beta"]
                END CREATE
                CREATE LISTBOX lbx
                    ITEMS = ["l1", "l2", "l3"]
                END CREATE
            END CREATE

            CREATE HBOX row4
                CREATE SPINBOX spb
                    VALUE = 5
                    MIN = 0
                    MAX = 10
                END CREATE
                CREATE SLIDER sld
                    VALUE = 30
                    MIN = 0
                    MAX = 100
                END CREATE
                CREATE PROGRESS prg
                    VALUE = 40
                    MAX = 100
                END CREATE
            END CREATE

            CREATE NOTEBOOK nb
                CREATE TAB tab1
                    TITLE = "Tab One"
                    CREATE RICHTEXT rtf
                        TEXT = "rich text"
                    END CREATE
                END CREATE
                CREATE TAB tab2
                    TITLE = "Tab Two"
                    CREATE LABEL lbl2
                        TEXT = "inside tab"
                    END CREATE
                END CREATE
            END CREATE

            CREATE HBOX row5
                CREATE TREEVIEW tree
                    NODES = ["Root", ["Child A"], ["Child B"]]
                END CREATE
                CREATE TABLE tbl
                END CREATE
                CREATE DATAGRID dg
                    CELLS = [[1, 2], [3, 4]]
                END CREATE
            END CREATE

            CREATE HBOX row6
                CREATE CANVAS cnv
                    WIDTH = 200
                    HEIGHT = 100
                END CREATE
                CREATE GROUPBOX grp
                    TEXT = "Group"
                    CREATE CHECKBOX chk2
                        TEXT = "in group"
                    END CREATE
                END CREATE
                CREATE PANEL pnl
                    CREATE LABEL lbl3
                        TEXT = "panel"
                    END CREATE
                END CREATE
            END CREATE

            CREATE EDITOR ed
                TEXT = "PRINT \"hello\"\nFOR i = 1, 3 DO\n    PRINT i\nEND FOR\n"
                ROWS = 10
            END CREATE

            CREATE STATUS_BAR sb
                TEXT = "ready"
            END CREATE
        END CREATE
    END CREATE

    S["w"] = gw
    S["mb"] = mb
    S["m1"] = m1
    S["lbl"] = lbl
    S["btn"] = btn
    S["ent"] = ent
    S["srch"] = srch
    S["txt"] = txt
    S["chk"] = chk
    S["rad"] = rad
    S["cmb"] = cmb
    S["chc"] = chc
    S["lbx"] = lbx
    S["spb"] = spb
    S["sld"] = sld
    S["prg"] = prg
    S["nb"] = nb
    S["rtf"] = rtf
    S["tree"] = tree
    S["tbl"] = tbl
    S["dg"] = dg
    S["cnv"] = cnv
    S["grp"] = grp
    S["pnl"] = pnl
    S["lbl3"] = lbl3
    S["ed"] = ed
    S["sb"] = sb
END SUB

SUB nothing()
    RETURN
END SUB

SUB on_click()
    S["clicked"] = S["clicked"] + 1
END SUB

SUB on_change()
    S["changed"] = S["changed"] + 1
END SUB

SUB on_menu()
    S["menu_fired"] = TRUE
END SUB

SUB test_gui_window()
    w = S["w"]
    eq(gui.window_is_open(w), TRUE, "window_is_open")
    eq(gui.window_title(w), "API test window", "window_title")
    gui.window_title_set(w, "renamed")
    eq(gui.window_title(w), "renamed", "window_title_set")
    ok(LAMBDA: gui.window_center(w))
    ok(LAMBDA: gui.window_get_size(w))
    ok(LAMBDA: gui.window_client_size(w))
    ok(LAMBDA: gui.window_focus(w))
    ok(LAMBDA: gui.window_raise(w))
    ok(LAMBDA: gui.screen_size())
    ok(LAMBDA: gui.dpi_scale())
    ok(LAMBDA: gui.scale(8))
END SUB

SUB test_gui_label_button()
    eq(S["lbl"].TEXT, "label text", "label TEXT get")
    gui.label_text(S["lbl"], "changed label")
    eq(S["lbl"].TEXT, "changed label", "label_text set")
    ok(LAMBDA: gui.label_bold(S["lbl"]))
    ok(LAMBDA: gui.label_italic(S["lbl"]))
    ok(LAMBDA: gui.label_font(S["lbl"], "Segoe UI", 12))
    eq(S["btn"].TEXT, "click me", "button TEXT get")
    gui.button_text(S["btn"], "pressed")
    eq(S["btn"].TEXT, "pressed", "button_text set")
    gui.button_on_click(S["btn"], LAMBDA e: bump_clicked())
    eq(S["clicked"], 0, "no clicks yet")
END SUB

SUB bump_clicked()
    S["clicked"] = S["clicked"] + 1
END SUB

SUB test_gui_entry_search()
    eq(gui.entry_get(S["ent"]), "entry", "entry_get")
    gui.entry_set(S["ent"], "typed")
    eq(gui.entry_get(S["ent"]), "typed", "entry_set")
    gui.entry_append(S["ent"], " more")
    eq(gui.entry_get(S["ent"]), "typed more", "entry_append")
    gui.entry_clear(S["ent"])
    eq(gui.entry_get(S["ent"]), "", "entry_clear")
    ok(LAMBDA: gui.entry_on_enter(S["ent"], LAMBDA e: 0))
    ok(LAMBDA: gui.entry_on_change(S["ent"], LAMBDA e: 0))
    ok(LAMBDA: gui.entry_font(S["ent"], "Segoe UI", 10))
    gui.entry_set(S["srch"], "find me")
    eq(gui.entry_get(S["srch"]), "find me", "SEARCH value")
END SUB

SUB test_gui_textarea()
    eq(gui.textarea_get(S["txt"]), "textarea", "textarea_get")
    gui.textarea_set(S["txt"], "line1\nline2")
    eq(gui.textarea_get(S["txt"]), "line1\nline2", "textarea_set")
    gui.textarea_append(S["txt"], "\nline3")
    is_true(gui.textarea_get(S["txt"]).find("line3") > -1, "textarea_append")
    gui.textarea_clear(S["txt"])
    eq(gui.textarea_get(S["txt"]), "", "textarea_clear")
    ok(LAMBDA: gui.textarea_on_change(S["txt"], LAMBDA e: 0))
    ok(LAMBDA: gui.textarea_on_focus(S["txt"], LAMBDA e: 0))
END SUB

SUB test_gui_checkbox_radio()
    eq(gui.checkbox_get(S["chk"]), TRUE, "checkbox_get initial")
    gui.checkbox_set(S["chk"], FALSE)
    eq(gui.checkbox_get(S["chk"]), FALSE, "checkbox_set")
    ok(LAMBDA: gui.checkbox_on_click(S["chk"], LAMBDA e: 0))
    ok(LAMBDA: gui.radio_set(S["rad"], TRUE))
    ok(LAMBDA: gui.radio_get(S["rad"]))
    ok(LAMBDA: gui.radio_on_click(S["rad"], LAMBDA e: 0))
END SUB

SUB test_gui_choice_dropdown()
    eq(LEN(gui.choice_items(S["chc"])), 2, "choice_items")
    ok(LAMBDA: gui.choice_select_index(S["chc"], 1))
    ok(LAMBDA: gui.choice_get(S["chc"]))
    ok(LAMBDA: gui.choice_set(S["chc"], "beta"))
    ok(LAMBDA: gui.dropdown_set(S["cmb"], "two"))
    ok(LAMBDA: gui.dropdown_get(S["cmb"]))
    ok(LAMBDA: gui.dropdown_selected_index(S["cmb"]))
    ok(LAMBDA: gui.dropdown_items(S["cmb"]))
    ok(LAMBDA: gui.dropdown_add(S["cmb"], "four"))
    ok(LAMBDA: gui.dropdown_select_index(S["cmb"], 0))
    ok(LAMBDA: gui.dropdown_on_select(S["cmb"], LAMBDA e: 0))
END SUB

SUB test_gui_listbox()
    items = gui.listbox_items(S["lbx"])
    eq(LEN(items), 3, "listbox_items count")
    is_true("l2" IN items, "listbox_items content")
    gui.listbox_add(S["lbx"], "l4")
    eq(LEN(gui.listbox_items(S["lbx"])), 4, "listbox_add")
    gui.listbox_clear(S["lbx"])
    eq(LEN(gui.listbox_items(S["lbx"])), 0, "listbox_clear")
    gui.listbox_add(S["lbx"], "only")
    ok(LAMBDA: gui.listbox_get(S["lbx"]))
    ok(LAMBDA: gui.listbox_on_select(S["lbx"], LAMBDA e: 0))
    ok(LAMBDA: gui.listbox_on_double_click(S["lbx"], LAMBDA e: 0))
END SUB

SUB test_gui_spinbox_slider_progress()
    gui.spinbox_set(S["spb"], 7)
    eq(gui.spinbox_get(S["spb"]), 7, "spinbox round trip")
    ok(LAMBDA: gui.spinbox_min(S["spb"], 0))
    ok(LAMBDA: gui.spinbox_max(S["spb"], 20))
    ok(LAMBDA: gui.spinbox_step(S["spb"], 2))
    ok(LAMBDA: gui.spinbox_on_change(S["spb"], LAMBDA e: 0))
    gui.slider_set(S["sld"], 60)
    eq(gui.slider_get(S["sld"]), 60, "slider round trip")
    ok(LAMBDA: gui.slider_min(S["sld"], 0))
    ok(LAMBDA: gui.slider_max(S["sld"], 200))
    ok(LAMBDA: gui.slider_on_change(S["sld"], LAMBDA e: 0))
    gui.progress_set(S["prg"], 80)
    eq(gui.progress_get(S["prg"]), 80, "progress round trip")
    ok(LAMBDA: gui.progress_range(S["prg"], 200))
    ok(LAMBDA: gui.progress_max(S["prg"], 100))
    ok(LAMBDA: gui.progress_pulse(S["prg"]))
    ok(LAMBDA: gui.progress_indeterminate(S["prg"], TRUE))
    ok(LAMBDA: gui.progress_is_indeterminate(S["prg"]))
    ok(LAMBDA: gui.progress_stop_pulse(S["prg"]))
    ok(LAMBDA: gui.progress_orientation(S["prg"], "vertical"))
END SUB

SUB test_gui_canvas()
    cnv = S["cnv"]
    ok(LAMBDA: gui.canvas_clear(cnv))
    ok(LAMBDA: gui.canvas_line(cnv, 5, 5, 50, 50, "#ff0000"))
    ok(LAMBDA: gui.canvas_rect(cnv, 10, 10, 40, 30, "#00ff00"))
    ok(LAMBDA: gui.canvas_circle(cnv, 60, 40, 15, "#0000ff"))
    ok(LAMBDA: gui.canvas_oval(cnv, 10, 10, 80, 60, "#123456"))
    ok(LAMBDA: gui.canvas_polygon(cnv, [(5, 5), (40, 5), (40, 40)]))
    ok(LAMBDA: gui.canvas_text(cnv, 10, 80, "hello", "#ffffff"))
    ok(LAMBDA: gui.canvas_line_width(cnv, 3))
    ok(LAMBDA: gui.canvas_font(cnv, "Arial", 10))
    ok(LAMBDA: gui.canvas_bgcolor(cnv, "#ffffff"))
    ok(LAMBDA: gui.canvas_clear_rect(cnv, 0, 0, 20, 20))
    ok(LAMBDA: gui.canvas_on_click(cnv, LAMBDA x, y: 0))
    ok(LAMBDA: gui.canvas_on_move(cnv, LAMBDA x, y: 0))
END SUB

SUB test_gui_richtext()
    eq(gui.richtext_get_text(S["rtf"]), "rich text", "richtext_get")
    gui.richtext_set_text(S["rtf"], "hello rich")
    eq(gui.richtext_get_text(S["rtf"]), "hello rich", "richtext_set")
    gui.richtext_append(S["rtf"], " world")
    is_true(gui.richtext_get_text(S["rtf"]).find("world") > -1, "richtext_append")
    ok(LAMBDA: gui.richtext_bold(S["rtf"]))
    ok(LAMBDA: gui.richtext_italic(S["rtf"]))
    ok(LAMBDA: gui.richtext_underline(S["rtf"]))
    ok(LAMBDA: gui.richtext_color(S["rtf"], "#ff0000"))
    ok(LAMBDA: gui.richtext_font(S["rtf"], "Georgia", 12))
    ok(LAMBDA: gui.richtext_align(S["rtf"], "center"))
    ok(LAMBDA: gui.richtext_clear_formatting(S["rtf"]))
    ok(LAMBDA: gui.richtext_select_all(S["rtf"]))
    ok(LAMBDA: gui.richtext_get_cursor(S["rtf"]))
    ok(LAMBDA: gui.richtext_set_cursor(S["rtf"], 0))
    ok(LAMBDA: gui.richtext_clear(S["rtf"]))
    ok(LAMBDA: gui.richtext_on_change(S["rtf"], LAMBDA e: 0))
END SUB

SUB test_gui_tabs()
    nb = S["nb"]
    eq(gui.tabs_count(nb), 2, "tabs_count")
    eq(gui.tabs_find(nb, "Tab Two"), 1, "tabs_find")
    eq(gui.tabs_selected(nb), 0, "tabs_selected first")
    gui.tabs_select(nb, 1)
    eq(gui.tabs_selected(nb), 1, "tabs_select")
    gui.tabs_add(nb, "Tab Three")
    eq(gui.tabs_count(nb), 3, "tabs_add")
    ok(LAMBDA: gui.tabs_page_title(nb, 0))
    ok(LAMBDA: gui.tabs_set_title(nb, 0, "Renamed"))
    ok(LAMBDA: gui.tabs_select_title(nb, "Renamed"))
    ok(LAMBDA: gui.tabs_first(nb))
    ok(LAMBDA: gui.tabs_last(nb))
    ok(LAMBDA: gui.tabs_next(nb))
    ok(LAMBDA: gui.tabs_prev(nb))
    ok(LAMBDA: gui.tabs_enable_page(nb, 2, FALSE))
    ok(LAMBDA: gui.tabs_remove(nb, 2))
    ok(LAMBDA: gui.tabs_page(nb, 0))
    ok(LAMBDA: gui.tabs_on_change(nb, LAMBDA e: 0))
END SUB

SUB test_gui_tree()
    tree = S["tree"]
    is_true(gui.tree_count(tree) >= 1, "tree populated")
    keys = gui.tree_children(tree, NULL)
    is_true(LEN(keys) >= 1, "tree_children roots")
    root = keys[0]
    kids = gui.tree_children(tree, root)
    eq(LEN(kids), 2, "tree_children nested")
    eq(gui.tree_get_text(tree, root), "Root", "tree_get_text")
    eq(gui.tree_text(tree, root), "Root", "tree_text")
    new_key = gui.tree_add(tree, "Child C", root)
    eq(LEN(gui.tree_children(tree, root)), 3, "tree_add")
    gui.tree_select(tree, new_key)
    eq(gui.tree_selected(tree), new_key, "tree_select/selected")
    ok(LAMBDA: gui.tree_expand(tree, root))
    ok(LAMBDA: gui.tree_expand_all(tree))
    ok(LAMBDA: gui.tree_collapse(tree, root))
    ok(LAMBDA: gui.tree_collapse_all(tree))
    ok(LAMBDA: gui.tree_parent(tree, new_key))
    ok(LAMBDA: gui.tree_ensure_visible(tree, new_key))
    ok(LAMBDA: gui.tree_set_data(tree, new_key, {"tag": 1}))
    eq(gui.tree_get_data(tree, new_key)["tag"], 1, "tree data round trip")
    ok(LAMBDA: gui.tree_remove(tree, new_key))
    ok(LAMBDA: gui.tree_on_select(tree, LAMBDA e: 0))
    ok(LAMBDA: gui.tree_on_double_click(tree, LAMBDA e: 0))
    ok(LAMBDA: gui.tree_on_right_click(tree, LAMBDA e: 0))
    ok(LAMBDA: gui.tree_on_expand(tree, LAMBDA e: 0))
END SUB

SUB test_gui_table()
    tbl = S["tbl"]
    gui.table_columns(tbl, ["Name", "Age"])
    eq(gui.table_column_count(tbl), 2, "table_columns")
    gui.table_add_row(tbl, ["Ada", 36])
    gui.table_add_row(tbl, ["Ben", 24])
    eq(gui.table_row_count(tbl), 2, "table_row_count")
    eq(gui.table_column_count(tbl), 2, "table_column_count")
    eq(gui.table_get(tbl, 0, 0), "Ada", "table_get")
    row = gui.table_get_row(tbl, 1)
    eq(row[0], "Ben", "table_get_row")
    gui.table_add_row(tbl, ["Cleo", 19])
    eq(gui.table_row_count(tbl), 3, "table_add_row")
    gui.table_update_row(tbl, 2, ["Cleo", 20])
    eq(gui.table_get(tbl, 2, 1), "20", "table_update_row")
    gui.table_set(tbl, 0, 1, 37)
    eq(gui.table_get(tbl, 0, 1), "37", "table_set")
    gui.table_select(tbl, 1)
    eq(gui.table_selected(tbl), 1, "table_select/selected")
    ok(LAMBDA: gui.table_select_all(tbl))
    ok(LAMBDA: gui.table_deselect_all(tbl))
    ok(LAMBDA: gui.table_ensure_visible(tbl, 0))
    ok(LAMBDA: gui.table_set_row_bg(tbl, 0, "#ffeeee"))
    ok(LAMBDA: gui.table_set_row_fg(tbl, 0, "#333333"))
    ok(LAMBDA: gui.table_sort(tbl, 0))
    ok(LAMBDA: gui.table_autosize(tbl))
    ok(LAMBDA: gui.table_column_width(tbl, 0, 120))
    ok(LAMBDA: gui.table_rows(tbl))
    ok(LAMBDA: gui.table_columns(tbl, ["A", "B"]))
    ok(LAMBDA: gui.table_on_select(tbl, LAMBDA e: 0))
    ok(LAMBDA: gui.table_on_double_click(tbl, LAMBDA e: 0))
    ok(LAMBDA: gui.table_on_right_click(tbl, LAMBDA e: 0))
    ok(LAMBDA: gui.table_on_column_click(tbl, LAMBDA e: 0))
    gui.table_remove_row(tbl, 2)
    eq(gui.table_row_count(tbl), 2, "table_remove_row")
    ok(LAMBDA: gui.table_clear(tbl))
END SUB

SUB test_gui_datagrid()
    dg = S["dg"]
    gui.datagrid_set_all_data(dg, [[10, 20], [30, 40]])
    data = gui.datagrid_get_all_data(dg)
    eq(data[1][0], "30", "datagrid data round trip")
    gui.datagrid_set_cell(dg, 0, 0, 99)
    eq(gui.datagrid_get_cell(dg, 0, 0), "99", "datagrid cell round trip")
    gui.datagrid_set_formula(dg, 1, 1, "=SUM(A1:B1)")
    eq(gui.datagrid_get_formula(dg, 1, 1), "=SUM(A1:B1)", "datagrid formula round trip")
    ok(LAMBDA: gui.datagrid_recalculate(dg))
    ok(LAMBDA: gui.datagrid_select_cell(dg, 0, 1))
    ok(LAMBDA: gui.datagrid_get_selection(dg))
    ok(LAMBDA: gui.datagrid_set_col_label(dg, 0, "X"))
    ok(LAMBDA: gui.datagrid_get_col_label(dg, 0))
    ok(LAMBDA: gui.datagrid_set_col_width(dg, 0, 100))
    ok(LAMBDA: gui.datagrid_append_cols(dg, ["Z"]))
    ok(LAMBDA: gui.datagrid_append_rows(dg, [[5, 6, 7]]))
    ok(LAMBDA: gui.datagrid_on_cell_change(dg, LAMBDA e: 0))
    ok(LAMBDA: gui.datagrid_on_cell_select(dg, LAMBDA e: 0))
END SUB

SUB test_gui_editor()
    ed = S["ed"]
    text = gui.editor_get_text(ed)
    is_true(text.find("PRINT") == 0, "editor_get_text")
    gui.editor_set_text(ed, "one\ntwo\nthree\n")
    eq(gui.editor_get_text(ed), "one\ntwo\nthree\n", "editor_set_text")
    eq(gui.editor_find(ed, "two"), TRUE, "editor_find hit")
    eq(gui.editor_find(ed, "zzz"), FALSE, "editor_find miss")
    eq(gui.editor_replace_all(ed, "two", "TWO"), 1, "editor_replace_all")
    is_true(gui.editor_get_text(ed).find("TWO") > -1, "replace applied")
    eq(gui.editor_count_matches(ed, "e"), 3, "editor_count_matches")
    eq(gui.editor_mark_all(ed, "e"), 3, "editor_mark_all count")
    gui.editor_clear_marks(ed)
    gui.editor_set_bookmark(ed, 0)
    gui.editor_clear_bookmarks(ed)
    gui.editor_set_breakpoint(ed, 1)
    gui.editor_clear_breakpoints(ed)
    gui.editor_set_folding(ed, TRUE)
    gui.editor_set_current_line(ed, TRUE)
    gui.editor_set_caret_style(ed, "BLOCK")
    gui.editor_set_caret_style(ed, "LINE")
    gui.editor_set_font(ed, "Courier New", 10)
    gui.editor_set_theme(ed, "dark")
    gui.editor_set_bgcolor(ed, "#1e1e1e")
    gui.editor_set_fgcolor(ed, "#d4d4d4")
    gui.editor_reset_colors(ed)
    gui.editor_goto_line(ed, 1)
    eq(gui.editor_get_cursor(ed)[0], 1, "editor_get_cursor line")
    gui.editor_set_readonly(ed, TRUE)
    gui.editor_set_readonly(ed, FALSE)
    gui.editor_set_wrap(ed, FALSE)
    gui.editor_set_wrap(ed, TRUE)
    gui.editor_set_line_numbers(ed, TRUE)
    gui.editor_set_line_numbers(ed, FALSE)
    gui.editor_set_line_numbers(ed, TRUE)
    gui.editor_set_tab_width(ed, 4)
    gui.editor_set_use_tabs(ed, FALSE)
    gui.editor_set_eol_mode(ed, "LF")
    gui.editor_convert_eols(ed, "LF")
    gui.editor_set_language(ed, "python")
    gui.editor_set_keywords(ed, ["PRINT", "FOR"])
    is_true("PRINT" IN gui.editor_get_keywords(ed), "editor keywords round trip")
    gui.editor_add_words(ed, ["PyBASIC"])
    gui.editor_set_autocomplete(ed, ["PRINT", "FOR"])
    gui.editor_insert_text(ed, 0, "# header\n")
    is_true(gui.editor_get_text(ed).find("# header") == 0, "editor_insert_text")
    gui.editor_select_all_text(ed)
    eq(gui.editor_get_selected_text(ed).find("header"), 2, "editor_select_all + get_selected")
    gui.editor_set_modified(ed, FALSE)
    eq(gui.editor_get_modified(ed), FALSE, "editor modified flag")
    ok(LAMBDA: gui.editor_can_undo(ed))
    gui.editor_undo(ed)
    gui.editor_redo(ed)
    gui.editor_cut(ed)
    gui.editor_paste(ed)
    gui.editor_copy(ed)
    gui.editor_duplicate_line(ed)
    gui.editor_delete_line(ed)
    gui.editor_move_line_up(ed)
    gui.editor_move_line_down(ed)
    gui.editor_indent(ed)
    gui.editor_unindent(ed)
    gui.editor_to_upper(ed)
    gui.editor_to_lower(ed)
    gui.editor_delete(ed)
    gui.editor_scroll_to_line(ed, 0)
    gui.editor_get_first_visible_line(ed)
    gui.editor_get_line(ed, 0)
    gui.editor_on_change(ed, LAMBDA e: 0)
    gui.editor_on_cursor(ed, LAMBDA l, c: 0)
    gui.editor_toggle_fold(ed, 0)
    gui.editor_show_autocomplete(ed)
    gui.editor_clear_marks(ed)
END SUB

SUB test_gui_menus()
    mb = S["mb"]
    m1 = S["m1"]
    ok(LAMBDA: gui.menubar_find(mb, "File"))
    ok(LAMBDA: gui.menu_item_get_text(m1, 0))
    ok(LAMBDA: gui.menu_item_text(m1, 0, "Save All"))
    ok(LAMBDA: gui.menu_item_check(m1, 0))
    ok(LAMBDA: gui.menu_item_is_checked(m1, 0))
    ok(LAMBDA: gui.menu_item_enable(m1, 0))
    ok(LAMBDA: gui.menu_item_is_enabled(m1, 0))
    ok(LAMBDA: gui.menu_item_id(m1, 0))
    gui.menu_add(m1, "Dynamic Item")
    ok(LAMBDA: gui.menu_add_separator(m1))
    sub = gui.menu()
    gui.menu_add(sub, "recent.txt")
    gui.menu_add_submenu(m1, "Recent", sub)
    ok(LAMBDA: gui.menu_add_checkbox(m1, "Auto-save", LAMBDA e: 0))
    ok(LAMBDA: gui.menu_add_radio(m1, "Mode A", LAMBDA e: 0))
    ok(LAMBDA: gui.menu_item_disable(m1, 0))
    ok(LAMBDA: gui.menu_remove(m1, 0))
    ok(LAMBDA: gui.menubar_add(mb, gui.menu(), "Extra"))
    ok(LAMBDA: gui.menubar_enable(mb, "Extra", FALSE))
END SUB

SUB test_gui_statusbar()
    sb = S["sb"]
    gui.statusbar_set_text(sb, "status line")
    eq(gui.statusbar_get_text(sb), "status line", "statusbar round trip")
    gui.statusbar_set_text(sb, "field1", 1)
    eq(gui.statusbar_get_text(sb, 1), "field1", "statusbar field 1")
    ok(LAMBDA: gui.statusbar_set_widths(sb, [200, -1]))
    ok(LAMBDA: gui.statusbar_set_fields(sb, 2))
    ok(LAMBDA: gui.statusbar_get_fields(sb))
    ok(LAMBDA: gui.statusbar_get_widths(sb))
    ok(LAMBDA: gui.statusbar_set_style(sb, ["flat"]))
    ok(LAMBDA: gui.statusbar_set_text_color(sb, 0, "#ffffff"))
    ok(LAMBDA: gui.statusbar_on_click(sb, LAMBDA e: 0))
    gui.statusbar_clear(sb)
END SUB

SUB test_gui_webview()
    wv = gui.webview(S["w"])
    ok(LAMBDA: gui.webview_available())
    gui.webview_load_html(wv, "<h1>Hello</h1>")
    ok(LAMBDA: gui.webview_load_url(wv, "about:blank"))
    ok(LAMBDA: gui.webview_get_url(wv))
    ok(LAMBDA: gui.webview_get_title(wv))
    ok(LAMBDA: gui.webview_get_status(wv))
    ok(LAMBDA: gui.webview_run_script(wv, "1 + 1"))
    ok(LAMBDA: gui.webview_set_zoom(wv, 1.25))
    ok(LAMBDA: gui.webview_get_zoom(wv))
    ok(LAMBDA: gui.webview_back(wv))
    ok(LAMBDA: gui.webview_forward(wv))
    ok(LAMBDA: gui.webview_can_go_back(wv))
    ok(LAMBDA: gui.webview_reload(wv))
    ok(LAMBDA: gui.webview_stop(wv))
    ok(LAMBDA: gui.webview_clear_cache(wv))
    ok(LAMBDA: gui.webview_find(wv, "x"))
    ok(LAMBDA: gui.webview_set_editable(wv, FALSE))
    ok(LAMBDA: gui.webview_set_user_agent(wv, "PyBASIC"))
    routed = gui.webview_route_scheme(wv, "test", LAMBDA topic: 0)
    is_true(IS_BOOLEAN(routed), "webview_route_scheme returns bool")
    ok(LAMBDA: gui.webview_on_loaded(wv, LAMBDA url: 0))
    ok(LAMBDA: gui.webview_on_navigating(wv, LAMBDA url: 0))
    ok(LAMBDA: gui.webview_on_title(wv, LAMBDA t: 0))
    ok(LAMBDA: gui.webview_on_error(wv, LAMBDA n: 0))
    ok(LAMBDA: gui.webview_on_new_window(wv, LAMBDA url: 0))
    ok(LAMBDA: gui.webview_on_status(wv, LAMBDA s: 0))
    ok(LAMBDA: gui.webview_on_script_message(wv, LAMBDA s: 0))
END SUB

SUB test_gui_layout_helpers()
    tb = gui.toolbar(S["w"])
    ok(LAMBDA: gui.toolbar_add_button(tb, "Tool One", LAMBDA e: 0))
    ok(LAMBDA: gui.toolbar_add_separator(tb))
    ok(LAMBDA: gui.toolbar_add_toggle(tb, "Toggle", LAMBDA e: 0))
    sp = gui.splitter(S["w"])
    ok(LAMBDA: gui.splitter_split_horizontal(sp, S["grp"], S["pnl"], 200))
    ok(LAMBDA: gui.splitter_is_split(sp))
    ok(LAMBDA: gui.splitter_get_position(sp))
    ok(LAMBDA: gui.splitter_sash_gravity(sp, 0.5))
    ok(LAMBDA: gui.splitter_get_sash_gravity(sp))
    ok(LAMBDA: gui.splitter_min_size(sp, 100))
    ok(LAMBDA: gui.splitter_get_min_size(sp))
    ok(LAMBDA: gui.splitter_unsplit(sp))

END SUB

SUB test_gui_widget_generic()
    w = S["w"]
    before = gui.widget_count()
    is_true(before > 10, "widget_count total")
    kinds = gui.widget_kinds()
    is_true("BUTTON" IN kinds OR LEN(kinds) > 0, "widget_kinds")
    first_kind = gui.widget_kinds()[0]
    is_true(gui.widget_count(first_kind) >= 1, "widget_count by kind")
    ok(LAMBDA: gui.widget_enable(S["btn"]))
    ok(LAMBDA: gui.widget_is_enabled(S["btn"]))
    gui.widget_disable(S["btn"])
    eq(gui.widget_is_enabled(S["btn"]), FALSE, "widget_disable")
    gui.widget_enable(S["btn"])
    ok(LAMBDA: gui.widget_tooltip(S["btn"], "tooltip"))
    ok(LAMBDA: gui.widget_bgcolor(S["btn"], "#eeeeee"))
    ok(LAMBDA: gui.widget_fgcolor(S["lbl"], "#333333"))
    ok(LAMBDA: gui.widget_font(S["lbl"], "Segoe UI", 10))
    ok(LAMBDA: gui.widget_hide(S["lbl3"]))
    ok(LAMBDA: gui.widget_show(S["lbl3"]))
    ok(LAMBDA: gui.widget_is_visible(S["lbl3"]))
    ok(LAMBDA: gui.widget_focus(S["ent"]))
    ok(LAMBDA: gui.widget_refresh(S["lbl"]))
    ok(LAMBDA: gui.widget_position(S["lbl"]))
    ok(LAMBDA: gui.widget_size(S["lbl"]))
    ok(LAMBDA: gui.widget_freeze(S["w"]))
    ok(LAMBDA: gui.widget_thaw(S["w"]))
    ok(LAMBDA: gui.widget_center_on_parent(S["w"]))
    ok(LAMBDA: gui.widget_reparent(S["pnl"], S["grp"]))
END SUB

SUB test_gui_misc_helpers()
    html = gui.MARKDOWN_HTML("# Title\n\nSome **bold** and *italic*.\n\n- item one\n- item two")
    is_true(html.find("<h1>") > -1 AND html.find("<b>bold</b>") > -1, "MARKDOWN_HTML structure")
    is_true(html.find("<li>") > -1, "MARKDOWN_HTML list")
    eq(gui.MARKDOWN_HTML("plain"), "<p>plain</p>", "MARKDOWN_HTML paragraph")
    ok(LAMBDA: gui.hotkey("CTRL+SHIFT+T", LAMBDA: 0))
    ok(LAMBDA: gui.bell())
    ok(LAMBDA: gui.app_get_info())
    ok(LAMBDA: gui.app_set_info("name", "PyBASIC test"))
    ok(LAMBDA: gui.screen_work_area())
    ok(LAMBDA: gui.walk_widgets(S["w"]))
    ok(LAMBDA: gui.attach_completion(S["ed"]))
END SUB

SUB test_gui_drop_target()
    w = S["w"]
    dt = gui.drop_target()
    is_true(dt != NULL, "drop target factory")
    gui._wxof(w).SetDropTarget(dt)
    is_true(gui._wxof(w).GetDropTarget() != NULL, "drop target installed")
END SUB

SUB test_gui_splitter_toolbar()
    CREATE WINDOW swin
        WIDTH = 400
        HEIGHT = 300
        CREATE SPLITTER ssp
            SPLIT = "horizontal"
            SASH = 120
            GRAVITY = 0.25
            MIN_PANE = 60
            CREATE PANEL sleft
            END CREATE
            CREATE PANEL sright
            END CREATE
        END CREATE
    END CREATE
    SHOW swin
    is_true(gui.splitter_is_split(ssp), "splitter declarative auto-split")
    eq(gui.splitter_get_sash_gravity(ssp), 0.25, "splitter gravity")
    is_true(gui.splitter_get_min_size(ssp) >= 60, "splitter min pane")
    gui.splitter_set_sash(ssp, 150)
    eq(gui.splitter_get_position(ssp), 150, "splitter set sash")
    tb = gui.toolbar(gui._wxof(swin))
    gui.toolbar_add_button(tb, "T1", NULL, gui.toolbar_icon("run"))
    gui.toolbar_add_toggle(tb, "T2", NULL)
    gui.toolbar_add_separator(tb)
    eq(tb.GetToolsCount(), 2, "toolbar icon tools added")
    gui.window_close(swin)
END SUB

SUB gui_teardown()
    w = S["w"]
    gui.window_close(w)
    is_false(gui.window_is_open(w), "window closed")
END SUB

# ================================================================
# DRIVER
# ================================================================
run_test("literals", test_literals)
run_test("arithmetic", test_arithmetic)
run_test("comparison_logic", test_comparison_logic)
run_test("strings", test_strings)
run_test("lists", test_lists)
run_test("tuples_dicts_sets", test_tuples_dicts_sets)
run_test("slices", test_slices)
run_test("comprehensions", test_comprehensions)
run_test("control_flow", test_control_flow)
run_test("functions", test_functions)
run_test("lambdas_closures", test_lambdas_closures)
run_test("classes", test_classes)
run_test("exceptions", test_exceptions)
run_test("imports", test_imports)

run_test("core_type_builtins", test_core_type_builtins)
run_test("core_sequence_builtins", test_core_sequence_builtins)
run_test("core_value_builtins", test_core_value_builtins)
run_test("open_files", test_open_files)

run_test("database", test_database)
run_test("filesystem", test_filesystem)
run_test("string_helpers", test_string_helpers)
run_test("dates", test_dates)

run_test("task_lifecycle", test_task_lifecycle)
run_test("task_error", test_task_error)
run_test("task_on_done", test_task_on_done)
run_test("task_on_error", test_task_on_error)
run_test("task_cancel", test_task_cancel)
run_test("http", test_http)
run_test("config", test_config)
run_test("process", test_process)
run_test("regex", test_regex)
run_test("zip", test_zip)
run_test("password", test_password)
run_test("predicates", test_predicates)
run_test("math", test_math)
run_test("classic_strings", test_classic_strings)
run_test("wsocket", test_wsocket)
run_test("print_pdf", test_print_pdf)

run_test("comments", test_comments)
run_test("hoisting", test_hoisting)
run_test("assert_pass", test_assert_pass)

run_test("gui_build", gui_build)
run_test("gui_window", test_gui_window)
run_test("gui_label_button", test_gui_label_button)
run_test("gui_entry_search", test_gui_entry_search)
run_test("gui_textarea", test_gui_textarea)
run_test("gui_checkbox_radio", test_gui_checkbox_radio)
run_test("gui_choice_dropdown", test_gui_choice_dropdown)
run_test("gui_listbox", test_gui_listbox)
run_test("gui_spinbox_slider_progress", test_gui_spinbox_slider_progress)
run_test("gui_canvas", test_gui_canvas)
run_test("gui_richtext", test_gui_richtext)
run_test("gui_tabs", test_gui_tabs)
run_test("gui_tree", test_gui_tree)
run_test("gui_table", test_gui_table)
run_test("gui_datagrid", test_gui_datagrid)
run_test("gui_editor", test_gui_editor)
run_test("gui_menus", test_gui_menus)
run_test("gui_statusbar", test_gui_statusbar)
run_test("gui_webview", test_gui_webview)
run_test("gui_layout_helpers", test_gui_layout_helpers)
run_test("gui_widget_generic", test_gui_widget_generic)
run_test("gui_misc_helpers", test_gui_misc_helpers)
run_test("gui_drop_target", test_gui_drop_target)
run_test("gui_splitter_toolbar", test_gui_splitter_toolbar)
run_test("gui_teardown", gui_teardown)

PRINT "=========================================="
PRINT "PyBASIC comprehensive test suite"
PRINT "  passed: " + str(passed)
PRINT "  failed: " + str(failed)
IF failed > 0 THEN
    PRINT "Failures:"
    FOR f IN failures DO
        PRINT "  - " + f
    END FOR
END IF
PRINT "=========================================="
IF failed == 0 THEN
    PRINT "ALL TESTS PASSED"
ELSE
    PRINT "TESTS FAILED"
END IF
