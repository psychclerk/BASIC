# benchmark.bas
# PyBASIC benchmark suite — language core + extended builtins.
#
#     python basic.py examples/benchmark.bas
#     python basic.py --jit examples/benchmark.bas      (compare JIT)
#
# Each benchmark runs once as a warm-up, then is timed once; the summary
# table at the end collects all results.  Lower is better.  For a quick
# language-only check use examples/bench.txt; this file adds the extended
# builtin surface (regex, JSON, dates, files, SQLite, tasks) so it measures
# the whole runtime, not just the evaluator.
#
# Total runtime is tuned to a few seconds.

IMPORT time AS tm
IMPORT math
IMPORT json

# ---------------------------------------------------------------
# Timing harness
# ---------------------------------------------------------------
results = []

SUB bench(name, fn)
    fn()
    start = tm.perf_counter()
    fn()
    elapsed = tm.perf_counter() - start
    results = results + [(name, elapsed)]
    PRINT "  " + name + "  " + str(round(elapsed * 1000.0, 1)) + " ms"
END SUB

SUB fib(n)
    IF n < 2 THEN
        RETURN n
    END IF
    RETURN fib(n - 1) + fib(n - 2)
END SUB

SUB make_adder(n)
    RETURN LAMBDA x: x + n
END SUB

CLASS Counter
    SUB new()
        self.n = 0
    END SUB
    SUB inc()
        self.n = self.n + 1
        RETURN self.n
    END SUB
END CLASS

CLASS Named EXTENDS Counter
    SUB new(name)
        self.n = 0
        self.name = name
    END SUB
END CLASS

SUB task_sum(n)
    total = 0
    FOR i = 1, n DO
        total = total + i
    END FOR
    RETURN total
END SUB

# ---------------------------------------------------------------
# 1. Language core
# ---------------------------------------------------------------

SUB bench_int_loop()
    total = 0
    FOR i = 1, 200000 DO
        total = total + i
    END FOR
END SUB

SUB bench_while_loop()
    i = 0
    total = 0
    WHILE i < 200000 DO
        total = total + i
        i = i + 1
    END WHILE
END SUB

SUB bench_for_step()
    total = 0
    FOR i = 0, 100000, 2 DO
        total = total + i
    END FOR
END SUB

SUB bench_nested_loops()
    total = 0
    FOR i = 1, 300 DO
        FOR j = 1, 100 DO
            total = total + 1
        END FOR
    END FOR
END SUB

SUB bench_func_calls()
    total = 0
    FOR i = 1, 50000 DO
        total = total + fib(1)
    END FOR
END SUB

SUB bench_recursion()
    FOR i = 1, 3 DO
        fib(20)
    END FOR
END SUB

SUB bench_closures()
    total = 0
    FOR i = 1, 10000 DO
        f = make_adder(i)
        total = total + f(1)
    END FOR
END SUB

SUB bench_lambda_calls()
    f = LAMBDA x: x * 2 + 1
    total = 0
    FOR i = 1, 20000 DO
        total = total + f(i)
    END FOR
END SUB

SUB bench_switch()
    total = 0
    FOR i = 1, 20000 DO
        SWITCH i % 4
            CASE 0
                total = total + 1
            CASE 1, 2
                total = total + 2
            CASE ELSE
                total = total + 3
        END SWITCH
    END FOR
END SUB

SUB bench_exceptions()
    total = 0
    FOR i = 1, 10000 DO
        TRY
            RAISE ValueError("x")
        CATCH ValueError AS e
            total = total + 1
        END TRY
    END FOR
END SUB

# ---------------------------------------------------------------
# 2. Numbers and math
# ---------------------------------------------------------------

SUB bench_float_math()
    total = 0.0
    FOR i = 1, 100000 DO
        total = total + math.sqrt(i * 1.0) + math.sin(i * 0.001)
    END FOR
END SUB

SUB bench_bitwise()
    # PyBASIC supports the | bitwise operator.
    x = 0
    FOR i = 1, 100000 DO
        x = x | i
        x = x | (i * 7)
    END FOR
END SUB

SUB bench_stat_helpers()
    xs = range(200)
    total = 0
    FOR i = 1, 5000 DO
        total = total + AVERAGE(xs) + IS_NUMERIC("12") + MIN(3, 1, 2) + MAX(3, 1, 2)
    END FOR
END SUB

# ---------------------------------------------------------------
# 3. Strings
# ---------------------------------------------------------------

SUB bench_string_concat()
    s = ""
    FOR i = 1, 20000 DO
        s = s + "x"
    END FOR
END SUB

SUB bench_string_interp()
    s = ""
    FOR i = 1, 20000 DO
        s = "item-${i} of ${10000}"
    END FOR
END SUB

SUB bench_split_join()
    parts = []
    FOR i = 1, 2000 DO
        parts = SPLIT("a,b,c,d,e,f,g,h", ",")
        s = JOIN(parts, "-")
    END FOR
END SUB

SUB bench_replace_trim()
    s = "  the quick brown fox jumps  "
    FOR i = 1, 20000 DO
        t = TRIM(s)
        r = REPLACE(t, "o", "0")
    END FOR
END SUB

# ---------------------------------------------------------------
# 4. Collections
# ---------------------------------------------------------------

SUB bench_list_ops()
    xs = []
    FOR i = 1, 20000 DO
        xs.append(i)
    END FOR
    total = 0
    FOR i = 0, 19999 DO
        total = total + xs[i]
    END FOR
END SUB

SUB bench_comprehension()
    total = 0
    FOR i = 1, 3000 DO
        ys = [x * x FOR x IN range(100) IF x % 2 == 0]
        total = total + ys[5]
    END FOR
END SUB

SUB bench_dict_ops()
    d = {}
    FOR i = 1, 20000 DO
        d[str(i)] = i
    END FOR
    total = 0
    FOR k, v IN d DO
        total = total + v
    END FOR
END SUB

SUB bench_set_ops()
    a = set([])
    FOR i = 1, 2000 DO
        a.add(i % 500)
    END FOR
    total = 0
    FOR i = 1, 1000 DO
        IF i % 7 IN a THEN
            total = total + 1
        END IF
    END FOR
END SUB

SUB bench_sort()
    FOR i = 1, 20 DO
        xs = []
        FOR j = 1, 2000 DO
            xs.append((j * 7919) % 2000)
        END FOR
        ys = SORTED(xs)
    END FOR
END SUB

SUB bench_slices()
    xs = range(20000)
    total = 0
    FOR i = 0, 999 DO
        s = xs[i:i + 100]
        total = total + s[0]
    END FOR
END SUB

SUB bench_nested_data()
    data = {}
    FOR i = 1, 2000 DO
        data[str(i)] = {"a": i, "b": i * 2, "c": [i, i + 1, i + 2]}
    END FOR
    total = 0
    FOR k, v IN data DO
        total = total + v["a"] + v["b"] + v["c"][0]
    END FOR
END SUB

# ---------------------------------------------------------------
# 5. Objects
# ---------------------------------------------------------------

SUB bench_class_methods()
    total = 0
    FOR i = 1, 20000 DO
        c = Counter()
        total = total + c.inc()
    END FOR
END SUB

SUB bench_inheritance()
    total = 0
    FOR i = 1, 10000 DO
        n = Named("obj")
        total = total + n.inc()
    END FOR
END SUB

# ---------------------------------------------------------------
# 6. Extended builtins
# ---------------------------------------------------------------

SUB bench_regex()
    total = 0
    FOR i = 1, 5000 DO
        m = REGEX_MATCH("[0-9]+", "abc123def")
        hits = REGEX_FINDALL("[a-z]+", "one1two2three3")
        total = total + LEN(hits)
    END FOR
END SUB

SUB bench_json()
    total = 0
    FOR i = 1, 2000 DO
        s = json.dumps({"name": "Ada", "age": 36, "tags": ["x", "y"], "n": i})
        d = json.loads(s)
        total = total + d["age"] + d["n"]
    END FOR
END SUB

SUB bench_dates()
    total = 0
    FOR i = 1, 2000 DO
        t = TODAY()
        n = NOW()
        d = DATE_ADD("2024-01-31", days = i % 28)
        total = total + LEN(d)
    END FOR
END SUB

SUB bench_file_io()
    path = "benchmark_io.tmp"
    FOR i = 1, 200 DO
        f = OPEN(path, "w")
        f.write("line one\nline two\nvalue ${i}\n")
        f.close()
        f = OPEN(path, "r")
        text = f.read()
        f.close()
    END FOR
    DELETE_FILE(path)
END SUB

SUB bench_sqlite()
    DELETE_FILE("benchmark_db.tmp")
    OPEN_DATABASE("benchmark_db.tmp")
    DB_EXECUTE("CREATE TABLE t (id INTEGER PRIMARY KEY, k INT, s TEXT)")
    FOR i = 1, 500 DO
        DB_INSERT("t", {"k": i, "s": "row-" + str(i)})
    END FOR
    total = 0
    FOR i = 1, 100 DO
        rows = DB_QUERY("SELECT k, s FROM t WHERE k > ?", i * 4)
        total = total + LEN(rows)
    END FOR
    DB_CLOSE()
    DELETE_FILE("benchmark_db.tmp")
END SUB

SUB bench_tasks()
    # 4 parallel background tasks, then wait for all.
    FOR i = 1, 4 DO
        TASK_RUN("bench_" + str(i), "task_sum", 50000)
    END FOR
    total = 0
    FOR i = 1, 4 DO
        total = total + AWAIT("bench_" + str(i))
    END FOR
END SUB

# ---------------------------------------------------------------
# Run
# ---------------------------------------------------------------

PRINT "PyBASIC benchmark — " + NOW()
PRINT "core:"
bench("int_loop", bench_int_loop)
bench("while_loop", bench_while_loop)
bench("for_step", bench_for_step)
bench("nested_loops", bench_nested_loops)
bench("func_calls", bench_func_calls)
bench("recursion_fib20x3", bench_recursion)
bench("closures", bench_closures)
bench("lambda_calls", bench_lambda_calls)
bench("switch", bench_switch)
bench("exceptions", bench_exceptions)
PRINT "numbers:"
bench("float_math", bench_float_math)
bench("bitwise", bench_bitwise)
bench("stat_helpers", bench_stat_helpers)
PRINT "strings:"
bench("string_concat", bench_string_concat)
bench("string_interp", bench_string_interp)
bench("split_join", bench_split_join)
bench("replace_trim", bench_replace_trim)
PRINT "collections:"
bench("list_ops", bench_list_ops)
bench("comprehension", bench_comprehension)
bench("dict_ops", bench_dict_ops)
bench("set_ops", bench_set_ops)
bench("sort_2000x20", bench_sort)
bench("slices", bench_slices)
bench("nested_data", bench_nested_data)
PRINT "objects:"
bench("class_methods", bench_class_methods)
bench("inheritance", bench_inheritance)
PRINT "extended builtins:"
bench("regex", bench_regex)
bench("json_roundtrip", bench_json)
bench("dates", bench_dates)
bench("file_io", bench_file_io)
bench("sqlite", bench_sqlite)
bench("tasks_4x50k", bench_tasks)

# ---------------------------------------------------------------
# Summary
# ---------------------------------------------------------------
PRINT ""
PRINT "=========================="
total_t = 0.0
slowest = ("", 0.0)
FOR name, t IN results DO
    total_t = total_t + t
    IF t > slowest[1] THEN
        slowest = (name, t)
    END IF
END FOR
PRINT "  benchmarks : " + str(LEN(results))
PRINT "  total time : " + str(round(total_t, 3)) + "s"
PRINT "  slowest    : " + slowest[0] + " (" + str(round(slowest[1] * 1000.0, 1)) + " ms)"
PRINT "=========================="
PRINT "Compare: python basic.py examples/benchmark.bas"
PRINT "       : python basic.py --jit examples/benchmark.bas"
