# test.bas
# Super-comprehensive PyBASIC test suite (ABASIC tier 1-3 features +
# regressions for the earlier releases).  Run with:
#
#     python basic.py examples/test.bas
#
# Same harness style as testsuite.txt: every test SUB raises AssertionError
# on failure; the driver at the bottom prints PASS/FAIL counts.

IMPORT time AS tm

# ---------------------------------------------------------------
# Tiny test harness
# ---------------------------------------------------------------
passed = 0
failed = 0
failures = []

SUB run_test(name, fn)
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

# shared state for event-handler tests (mutated in place)
G = {"done": [], "err": [], "value": NULL}

' a single-quote comment line (apostrophe comments must not break parsing)
PRINT "PyBASIC comprehensive test suite"
PRINT

# ---------------------------------------------------------------
# 1. Classic string builtins (LEFT / RIGHT / MID / INSTR / UPPER / LOWER)
# ---------------------------------------------------------------
SUB test_classic_strings()
    eq(LEFT("hello", 2), "he", "LEFT")
    eq(LEFT("hello", 99), "hello", "LEFT beyond length")
    eq(LEFT("hello", 0), "", "LEFT zero")
    eq(RIGHT("hello", 2), "lo", "RIGHT")
    eq(RIGHT("hello", 99), "hello", "RIGHT beyond length")
    eq(MID("hello", 2, 3), "ell", "MID middle")
    eq(MID("hello", 4), "lo", "MID open-ended")
    eq(MID("hello", 10, 3), "", "MID past end")
    eq(INSTR("hello", "ll"), 3, "INSTR found (1-based)")
    eq(INSTR("hello", "z"), 0, "INSTR absent -> 0")
    eq(INSTR("hello", "h"), 1, "INSTR first char")
    eq(UPPER("aBc1"), "ABC1", "UPPER")
    eq(LOWER("aBc1"), "abc1", "LOWER")
END SUB

# ---------------------------------------------------------------
# 2. Type predicates
# ---------------------------------------------------------------
SUB test_predicates()
    is_true(IS_NULL(NULL), "IS_NULL null")
    is_false(IS_NULL(0), "IS_NULL zero")
    is_false(IS_NULL(""), "IS_NULL empty string")
    is_true(IS_NUMBER(42), "IS_NUMBER int")
    is_true(IS_NUMBER(3.5), "IS_NUMBER float")
    is_false(IS_NUMBER(TRUE), "IS_NUMBER bool is not a number")
    is_false(IS_NUMBER("5"), "IS_NUMBER numeric string")
    is_true(IS_STRING("x"), "IS_STRING")
    is_false(IS_STRING(5), "IS_STRING number")
    is_true(IS_BOOLEAN(TRUE), "IS_BOOLEAN true")
    is_true(IS_BOOLEAN(FALSE), "IS_BOOLEAN false")
    is_false(IS_BOOLEAN(0), "IS_BOOLEAN zero")
    is_true(IS_LIST([1, 2]), "IS_LIST")
    is_false(IS_LIST((1, 2)), "IS_LIST tuple")
    is_false(IS_LIST("ab"), "IS_LIST string")
    is_true(IS_DICT({}), "IS_DICT")
    is_false(IS_DICT([1]), "IS_DICT list")
END SUB

# ---------------------------------------------------------------
# 3. Math builtins (RND / SQR / LOG / LN)
# ---------------------------------------------------------------
SUB test_math()
    r = RND()
    is_true(r >= 0 AND r < 1, "RND in [0,1)")
    is_true(RND(10) < 10, "RND scaled")
    eq(SQR(16), 4.0, "SQR")
    eq(LOG(100), 2.0, "LOG base 10")
    is_true(LN(1) == 0, "LN(1) is 0")
    is_true(LN(2) > 0.69 AND LN(2) < 0.70, "LN(2) approx")
    TRY
        SQR(-1)
        ASSERT FALSE, "SQR(-1) should raise"
    CATCH ValueError AS e
        is_true(TRUE, "SQR(-1) raises ValueError")
    END TRY
    TRY
        LOG(0)
        ASSERT FALSE, "LOG(0) should raise"
    CATCH ValueError AS e
        is_true(TRUE, "LOG(0) raises ValueError")
    END TRY
END SUB

# ---------------------------------------------------------------
# 4. Regular expressions
# ---------------------------------------------------------------
SUB test_regex()
    is_true(REGEX_MATCH("[0-9]+", "123abc"), "REGEX_MATCH prefix hit")
    is_false(REGEX_MATCH("[0-9]+", "abc123"), "REGEX_MATCH miss (anchored)")
    eq(REGEX_FIND("[0-9]+", "ab12cd34"), "12", "REGEX_FIND first")
    eq(REGEX_FIND("[0-9]+", "abcd"), NULL, "REGEX_FIND none -> NULL")
    eq(REGEX_FINDALL("[0-9]+", "ab12cd34"), ["12", "34"], "REGEX_FINDALL")
    eq(REGEX_REPLACE("[0-9]+", "#", "a1b22"), "a#b#", "REGEX_REPLACE")
END SUB

# ---------------------------------------------------------------
# 5. Password helpers
# ---------------------------------------------------------------
SUB test_password()
    is_true(PASSWORD_STRENGTH("abc") < PASSWORD_STRENGTH("Str0ng!Pass"), "strength ordering")
    eq(PASSWORD_LABEL("abc"), "VERY WEAK", "label weak")
    is_true(PASSWORD_VALID("Str0ng!Pass", 8), "VALID strong")
    is_false(PASSWORD_VALID("abc", 8), "INVALID short")
    is_false(PASSWORD_VALID("onlylowercase", 8), "INVALID one class")
END SUB

# ---------------------------------------------------------------
# 6. Zip archives
# ---------------------------------------------------------------
SUB test_zip()
    data1 = "alpha"
    data2 = "beta"
    f = OPEN("tzip_a.txt", "w")
    f.write(data1)
    f.close()
    f = OPEN("tzip_b.txt", "w")
    f.write(data2)
    f.close()
    DELETE_FILE("tzip.arc")
    ZIP_CREATE("tzip.arc", "tzip_a.txt")
    ZIP_ADD("tzip.arc", "tzip_b.txt")
    names = ZIP_LIST("tzip.arc")
    is_true("tzip_a.txt" IN names AND "tzip_b.txt" IN names, "ZIP_LIST")
    MAKE_DIRECTORY("tzout")
    ZIP_EXTRACT("tzip.arc", "tzout")
    eq(read_small("tzout/tzip_a.txt"), "alpha", "ZIP_EXTRACT round trip")
    DELETE_FILE("tzip.arc")
    DELETE_FILE("tzout/tzip_a.txt")
    DELETE_FILE("tzout/tzip_b.txt")
    REMOVE_DIRECTORY("tzout")
    DELETE_FILE("tzip_a.txt")
    DELETE_FILE("tzip_b.txt")
END SUB

SUB read_small(path)
    f = OPEN(path, "r")
    t = f.read()
    f.close()
    RETURN t
END SUB

# ---------------------------------------------------------------
# 7. Printed reports -> PDF
# ---------------------------------------------------------------
SUB test_print_pdf()
    PRINT_CLEAR()
    PRINT_TEXT("page one line")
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
# 8. Persistent config
# ---------------------------------------------------------------
SUB test_config()
    CONFIG_USE("pybasic-test-suite")
    CONFIG_DELETE("volume")  ' clean slate
    is_false(CONFIG_HAS("volume"), "CONFIG_HAS before SET")
    CONFIG_SET("volume", 7)
    is_true(CONFIG_HAS("volume"), "CONFIG_HAS after SET")
    eq(CONFIG_GET("volume", 0), 7, "CONFIG_GET round trip")
    eq(CONFIG_GET("missing", "dflt"), "dflt", "CONFIG_GET default")
    CONFIG_SET("volume", 9)
    eq(CONFIG_GET("volume", 0), 9, "CONFIG_SET overwrite")
    CONFIG_DELETE("volume")
    is_false(CONFIG_HAS("volume"), "CONFIG_DELETE")
END SUB

# ---------------------------------------------------------------
# 9. Processes
# ---------------------------------------------------------------
SUB test_process_run()
    out = PROCESS_OUTPUT("python3", ["-c", "print(7)"])
    eq(out.strip(), "7", "PROCESS_OUTPUT captures stdout")
    rc = PROCESS_RUN("python3", ["-c", "print(7)"])
    eq(rc, 0, "PROCESS_RUN returns exit code")
END SUB

SUB test_process_start()
    job = PROCESS_START("python3", ["-c", "print(11)"])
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
END SUB

# ---------------------------------------------------------------
# 10. Background tasks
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
    G["done"].append(value)
END SUB

SUB on_task_error(msg)
    G["err"].append(msg)
END SUB

SUB test_task_await()
    TASK_RUN("t1", "task_compute", 6, 7)
    is_true(TASK_COUNT() >= 1, "TASK_COUNT while running")
    eq(AWAIT("t1"), 42, "TASK_RUN + AWAIT string id")
    is_true(TASK_DONE("t1"), "TASK_DONE")
    is_false(TASK_RUNNING("t1"), "TASK_RUNNING false after done")
    eq(TASK_RESULT("t1"), 42, "TASK_RESULT")
    eq(TASK_COUNT(), 0, "TASK_COUNT 0 when idle")
END SUB

SUB test_task_error()
    TASK_RUN("t2", "task_boom")
    TRY
        AWAIT("t2")
        ASSERT FALSE, "AWAIT on failed task should raise"
    CATCH RuntimeError AS e
        is_true(TASK_ERROR("t2") != NULL, "TASK_ERROR message set")
    END TRY
    is_true(TASK_DONE("t2"), "failed task is done")
END SUB

SUB test_task_on_done()
    TASK_ON("t3", "DONE", on_task_done)
    TASK_RUN("t3", "task_compute", 5, 5)
    FOR i = 1, 100 DO
        IF LEN(G["done"]) > 0 THEN
            BREAK
        END IF
        tm.sleep(0.02)
    END FOR
    eq(G["done"], [25], "TASK_ON DONE fires handler(value)")
END SUB

SUB test_task_cancel()
    TASK_RUN("t4", "task_loop")
    tm.sleep(0.15)
    is_true(TASK_RUNNING("t4"), "task still running before cancel")
    TASK_CANCEL("t4")
    is_true(TASK_WAIT("t4", 5), "TASK_WAIT after cancel")
    is_true(TASK_CANCELLED("t4"), "TASK_CANCELLED")
END SUB

# ---------------------------------------------------------------
# 11. HTTP + WebSocket failure paths (no network in the sandbox)
# ---------------------------------------------------------------
SUB test_http_failure()
    TRY
        HTTP_GET("http://127.0.0.1:1/unreachable", {"TIMEOUT": 2})
        ASSERT FALSE, "HTTP_GET to a dead port should raise"
    CATCH RuntimeError AS e
        is_true(TRUE, "HTTP_GET raises RuntimeError")
    END TRY
END SUB

SUB test_wsocket_failure()
    TRY
        WSOCKET_OPEN("dead", "ws://127.0.0.1:1/ws")
        ASSERT FALSE, "WSOCKET_OPEN to a dead port should raise"
    CATCH RuntimeError AS e
        is_true(TRUE, "WSOCKET_OPEN raises RuntimeError")
    END TRY
    eq(WSOCKET_COUNT(), 0, "WSOCKET_COUNT after failed open")
END SUB

# ---------------------------------------------------------------
# 12. Database regression
# ---------------------------------------------------------------
SUB test_database()
    DELETE_FILE("ttest.db")
    OPEN_DATABASE("ttest.db")
    DB_EXECUTE("CREATE TABLE people (id INTEGER PRIMARY KEY, name TEXT, age INT)")
    rid = DB_INSERT("people", {"name": "Ada", "age": 36})
    DB_INSERT("people", {"name": "Ben", "age": 24})
    rows = DB_QUERY("SELECT * FROM people WHERE age > ?", 30)
    eq(LEN(rows), 1, "DB_QUERY parameterised")
    eq(rows[0]["name"], "Ada", "DB_QUERY row content")
    found = DB_FIND("people", {"name": "Ben"})
    eq(LEN(found), 1, "DB_FIND")
    DB_UPDATE("people", {"age": 25}, {"name": "Ben"})
    eq(DB_FIND("people", {"age": 25})[0]["name"], "Ben", "DB_UPDATE")
    DB_DELETE("people", {"name": "Ben"})
    eq(LEN(DB_FIND("people", {"name": "Ben"})), 0, "DB_DELETE")
    DB_CLOSE()
    DELETE_FILE("ttest.db")
END SUB

# ---------------------------------------------------------------
# 13. Filesystem regression
# ---------------------------------------------------------------
SUB test_filesystem()
    MAKE_DIRECTORY("tdir")
    f = OPEN("tdir/x.txt", "w")
    f.write("hello")
    f.close()
    is_true(IS_FILE("tdir/x.txt"), "IS_FILE")
    is_true(IS_DIRECTORY("tdir"), "IS_DIRECTORY")
    eq(FILE_SIZE("tdir/x.txt"), 5, "FILE_SIZE")
    COPY_FILE("tdir/x.txt", "tdir/y.txt")
    is_true(FILE_EXISTS("tdir/y.txt"), "COPY_FILE")
    MOVE_FILE("tdir/y.txt", "tdir/z.txt")
    is_false(FILE_EXISTS("tdir/y.txt"), "MOVE_FILE moved away")
    is_true("z.txt" IN LIST_DIRECTORY("tdir"), "LIST_DIRECTORY")
    here = CURRENT_DIRECTORY()
    CHANGE_DIRECTORY("tdir")
    eq(CURRENT_DIRECTORY()[-4:], "tdir", "CHANGE_DIRECTORY")
    CHANGE_DIRECTORY(here)
    DELETE_FILE("tdir/x.txt")
    DELETE_FILE("tdir/z.txt")
    REMOVE_DIRECTORY("tdir")
    is_false(FILE_EXISTS("tdir"), "REMOVE_DIRECTORY")
END SUB

# ---------------------------------------------------------------
# 14. Dates regression
# ---------------------------------------------------------------
SUB test_dates()
    now = NOW()
    today = TODAY()
    eq(LEN(today), 10, "TODAY length")
    eq(today[4:5], "-", "TODAY dashes")
    is_true(LEN(now) >= 19, "NOW length")
    eq(DATE_ADD("2024-01-31", months=1), "2024-02-29", "DATE_ADD month clamp")
    eq(DATE_ADD("2024-03-10", days=1), "2024-03-11", "DATE_ADD days")
    eq(DATE_DIFF("2024-03-11", "2024-03-01"), 10, "DATE_DIFF")
    eq(DATE_FORMAT("2024-03-11", "%d/%m/%Y"), "11/03/2024", "DATE_FORMAT")
END SUB

# ---------------------------------------------------------------
# 15. String / collection helpers regression
# ---------------------------------------------------------------
SUB test_string_helpers()
    eq(SPLIT("a,b,c", ","), ["a", "b", "c"], "SPLIT")
    eq(JOIN(["a", "b"], "-"), "a-b", "JOIN")
    eq(REPLACE("aaa", "a", "b"), "bbb", "REPLACE")
    eq(TRIM("  x  "), "x", "TRIM")
    eq(AVERAGE([2, 4, 6]), 4.0, "AVERAGE")
    is_true(IS_NUMERIC("42"), "IS_NUMERIC numeric string")
    is_false(IS_NUMERIC("x"), "IS_NUMERIC text")
END SUB

# ---------------------------------------------------------------
# 16. Classes + isinstance / issubclass regression
# ---------------------------------------------------------------
CLASS Animal
    SUB new(name)
        self.name = name
    END SUB
    SUB speak()
        RETURN self.name + " makes a sound"
    END SUB
END CLASS

CLASS Dog(Animal)
    SUB speak()
        RETURN self.name + " barks"
    END SUB
END CLASS

SUB test_classes()
    d = Dog("Rex")
    eq(d.speak(), "Rex barks", "method override")
    is_true(ISINSTANCE(d, Animal), "ISINSTANCE subclass")
    is_false(ISINSTANCE(d, Dog) == FALSE, "ISINSTANCE exact")
    is_true(ISSUBCLASS(Dog, Animal), "ISSUBCLASS")
    is_false(ISSUBCLASS(Animal, Dog), "ISSUBCLASS reversed")
    a = Animal("Cat")
    eq(a.speak(), "Cat makes a sound", "base method")
END SUB

# ---------------------------------------------------------------
# 17. Hoisting: helpers defined below are callable above
# ---------------------------------------------------------------
early = hoisted_later(21)

SUB test_hoisting()
    eq(early, 42, "FUNCTION hoisted and callable before definition")
END SUB

FUNCTION hoisted_later(x)
    RETURN x * 2
END FUNCTION

# ---------------------------------------------------------------
# 18. Comments regression (apostrophe + hash, inline)
# ---------------------------------------------------------------
SUB test_comments()
    x = 1  ' inline apostrophe comment
    # hash comment
    eq(x, 1, "comments do not affect code")
END SUB

# ---------------------------------------------------------------
# 19. Meta: --compile (precompiled AST) and --build (zipapp)
# ---------------------------------------------------------------
SUB test_compile_and_build()
    here = CURRENT_DIRECTORY()
    interp = here + "/../basic.py"
    is_true(IS_FILE(interp), "basic.py found next to examples/")
    snippet = "test_meta_tmp.pyb"
    f = OPEN(snippet, "w")
    f.write("PRINT \"META_OK\"\n")
    f.close()
    DELETE_FILE("test_meta_tmp.ast.json")
    out = PROCESS_RUN("python3", [interp, "--compile", here + "/" + snippet, "-o", here + "/test_meta_tmp.ast.json"])
    is_true(FILE_EXISTS("test_meta_tmp.ast.json"), "--compile writes .ast.json")
    out = PROCESS_OUTPUT("python3", [interp, "test_meta_tmp.ast.json"])
    is_true("META_OK" IN out, "precompiled .ast.json runs")
    DELETE_FILE("test_meta_tmp.ast.json")
    DELETE_FILE("test_meta_tmp.pyz")
    out = PROCESS_RUN("python3", [interp, "--build", here + "/" + snippet, "-o", here + "/test_meta_tmp.pyz"])
    is_true(FILE_EXISTS("test_meta_tmp.pyz"), "--build writes .pyz")
    out = PROCESS_OUTPUT("python3", ["test_meta_tmp.pyz"])
    is_true("META_OK" IN out, "built .pyz runs")
    DELETE_FILE("test_meta_tmp.pyz")
    DELETE_FILE(snippet)
END SUB

# ---------------------------------------------------------------
# Driver
# ---------------------------------------------------------------
run_test("classic_strings", test_classic_strings)
run_test("predicates", test_predicates)
run_test("math", test_math)
run_test("regex", test_regex)
run_test("password", test_password)
run_test("zip", test_zip)
run_test("print_pdf", test_print_pdf)
run_test("config", test_config)
run_test("process_run", test_process_run)
run_test("process_start", test_process_start)
run_test("task_await", test_task_await)
run_test("task_error", test_task_error)
run_test("task_on_done", test_task_on_done)
run_test("task_cancel", test_task_cancel)
run_test("http_failure", test_http_failure)
run_test("wsocket_failure", test_wsocket_failure)
run_test("database", test_database)
run_test("filesystem", test_filesystem)
run_test("dates", test_dates)
run_test("string_helpers", test_string_helpers)
run_test("classes", test_classes)
run_test("hoisting", test_hoisting)
run_test("comments", test_comments)
run_test("compile_and_build", test_compile_and_build)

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
