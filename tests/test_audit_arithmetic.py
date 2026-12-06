"""Arithmetic audit: integers, division, REAL, BOOL, precedence, comparisons, conversions,
function arguments, division by zero and large values, each through the real parser and engine.

A statement with no defined value (x / 0, a conversion out of range, SEL with a non-BOOL
selector, ...) is an explicit runtime error: the engine skips that statement, writes nothing,
records the fault with its file and line, and runs the rest of the scan.

Strict xfails are open defects of the typed-value system (A-3, A-4, A-10, A-18 in
docs/audit/BUG_REGISTER.md): values are not yet held in their declared type.
"""
import math

import pytest
from hypothesis import given
from hypothesis import strategies as st

from plctrace import expr as X
from plctrace.program import ProgramError, build
from plctrace.sim.engine import Engine
from plctrace.st.parser import StParseError, parse_text
from plctrace.why import decisive

TYPED = pytest.mark.xfail(strict=True, reason="A-3/A-4/A-10/A-18: no typed values yet (decision pending)")


def run(decl: str, body: str, scans: int = 1) -> Engine:
    prog = build(parse_text(f"PROGRAM P\nVAR {decl} END_VAR\n{body}\nEND_PROGRAM", "a.st"))
    e = Engine(prog)
    for _ in range(scans):
        e.scan(20)
    return e


def val(expr: str, typ: str = "LINT"):
    """The value of `x := expr;` for x of type `typ`; fails if the statement faulted."""
    e = run(f"x : {typ};", f"x := {expr};")
    assert not e.faults, [f.text() for f in e.faults.values()]
    return e.get("P.x")


def fault(expr: str, typ: str = "LINT") -> str:
    """The runtime error of `x := expr;`; fails if it ran. x keeps its initial value."""
    e = run(f"x : {typ};", f"x := {expr};")
    assert len(e.faults) == 1, f"{expr} ran and gave {e.get('P.x')!r}"
    assert e.get("P.x") == (False if typ == "BOOL" else 0.0 if typ in ("REAL", "LREAL") else 0)
    (f,) = e.faults.values()
    assert (f.file, f.line) == ("a.st", 3)
    return f.message


# --- 1. integer arithmetic and overflow ---------------------------------------------------------

@pytest.mark.parametrize("expr,want", [
    ("2 + 3", 5), ("2 - 3", -1), ("-2 - 3", -5), ("6 * 7", 42), ("-6 * 7", -42), ("-6 * -7", 42),
    ("100 * 100", 10000), ("0 * -5", 0), ("16#FF + 1", 256), ("2#1010", 10), ("1_000 + 1", 1001),
])
def test_integer_arithmetic(expr, want):
    assert val(expr) == want


@pytest.mark.parametrize("decl,body,lo,hi", [   # overflow is a runtime error now
    ("i : INT := 32767;", "i := i + 1;", -2**15, 2**15 - 1),
    ("i : INT := -32768;", "i := i - 1;", -2**15, 2**15 - 1),
    ("i : SINT := 127;", "i := i * 2;", -2**7, 2**7 - 1),
    ("i : DINT := 2147483647;", "i := i + 1;", -2**31, 2**31 - 1),
    ("i : LINT := 9223372036854775807;", "i := i + 1;", -2**63, 2**63 - 1),
    ("i : UINT;", "i := i - 1;", 0, 2**16 - 1),
    ("i : INT := -32768;", "i := ABS(i);", -2**15, 2**15 - 1),
])
def test_integer_overflow_stays_in_the_type_or_is_a_fault(decl, body, lo, hi):
    e = run(decl, body)
    assert e.faults or lo <= e.get("P.i") <= hi


# --- 2. division and modulo with positive and negative values -----------------------------------

@pytest.mark.parametrize("expr,want", [
    ("-7 / 3", -2), ("7 / -3", -2), ("-7 / -3", 2), ("7 / 3", 2), ("6 / 3", 2), ("-6 / 3", -2),
    ("1 / 2", 0), ("-1 / 2", 0),
    ("-7 MOD 3", -1), ("7 MOD -3", 1), ("-7 MOD -3", -1), ("7 MOD 3", 1), ("6 MOD 3", 0), ("-6 MOD 3", 0),
])
def test_iec_integer_division_truncates_toward_zero_and_mod_takes_the_dividend_sign(expr, want):
    assert val(expr) == want


I64 = st.integers(-2**63, 2**63 - 1)


@given(I64, I64.filter(lambda b: b != 0))
def test_div_and_mod_identity_holds_exactly_over_lint(a, b):
    q = X.evaluate(("bin", "/", ("lit", a, "INT"), ("lit", b, "INT")), {}.get)
    r = X.evaluate(("bin", "MOD", ("lit", a, "INT"), ("lit", b, "INT")), {}.get)
    assert q * b + r == a                       # (a / b) * b + a MOD b = a
    assert abs(r) < abs(b) and (r == 0 or (r < 0) == (a < 0))
    assert abs(q) == abs(a) // abs(b)           # truncation toward zero, no float in between


def test_large_lint_division_keeps_every_digit():
    assert val("9223372036854775807 / 1") == 9223372036854775807
    assert val("9007199254740993 / 1") == 9007199254740993             # 2**53 + 1: not exact as a float
    assert val("9223372036854775807 / 3") == 3074457345618258602
    assert val("-9223372036854775807 / 7") == -1317624576693539401
    assert val("9223372036854775807 MOD 1000") == 807


# --- 3. REAL arithmetic and precision -----------------------------------------------------------

@pytest.mark.parametrize("expr,want", [
    ("7.0 / 2.0", 3.5), ("7 / 2.0", 3.5), ("-7.0 / 2.0", -3.5), ("1.5 * 4", 6.0), ("0.5 + 0.25", 0.75),
    ("1.0e3 * 2.0", 2000.0), ("1.0 / 4.0", 0.25), ("1.0 - 1.0", 0.0),
])
def test_real_arithmetic(expr, want):
    assert val(expr, "LREAL") == want


def test_real_follows_ieee_rounding_so_equality_needs_care():
    assert val("0.1 + 0.2 = 0.3", "BOOL") is False          # as on any IEEE-754 PLC
    assert val("ABS((0.1 + 0.2) - 0.3) < 1.0e-9", "BOOL") is True
    assert val("1.0 / 3.0 * 3.0", "LREAL") == 1.0


def test_integer_division_of_real_operands_is_real():
    assert val("5.0 / 2", "LREAL") == 2.5


@TYPED
def test_real_is_32_bit():
    """REAL is IEC 60559 single precision: 16777217 cannot be held exactly; LREAL can."""
    e = run("r : REAL; l : LREAL;", "r := INT_TO_REAL(16777) * 1000.0 + 217.0;\nl := r;")
    assert e.get("P.r") == 16777216.0


# --- 4. boolean logic and negation --------------------------------------------------------------

B = [False, True]


@pytest.mark.parametrize("a", B)
@pytest.mark.parametrize("b", B)
@pytest.mark.parametrize("op,fn", [("AND", lambda a, b: a and b), ("OR", lambda a, b: a or b),
                                   ("XOR", lambda a, b: a != b), ("=", lambda a, b: a == b),
                                   ("<>", lambda a, b: a != b)])
def test_boolean_truth_tables(a, b, op, fn):
    e = run(f"a : BOOL := {a}; b : BOOL := {b}; x : BOOL;", f"x := a {op} b;")
    assert e.get("P.x") is fn(a, b)


@pytest.mark.parametrize("expr,want", [
    ("NOT TRUE", False), ("NOT FALSE", True), ("NOT NOT TRUE", True), ("TRUE XOR TRUE", False),
    ("TRUE XOR FALSE", True), ("FALSE XOR FALSE", False), ("TRUE & FALSE", False),
])
def test_boolean_literals(expr, want):
    assert val(expr, "BOOL") is want


@given(st.booleans(), st.booleans())
def test_de_morgan(a, b):
    env = {"a": a, "b": b}.__getitem__
    ra, rb = ("ref", "a"), ("ref", "b")
    assert X.evaluate(("not", ("bin", "AND", ra, rb)), env) == X.evaluate(("bin", "OR", ("not", ra), ("not", rb)), env)
    assert X.evaluate(("not", ("bin", "OR", ra, rb)), env) == X.evaluate(("bin", "AND", ("not", ra), ("not", rb)), env)


@pytest.mark.parametrize("expr,want", [
    ("5 AND 3", 1), ("5 OR 3", 7), ("5 XOR 3", 6), ("16#F0 AND 16#3C", 0x30), ("0 OR 0", 0),
    ("-1 AND 255", 255),
])
def test_and_or_xor_on_integers_are_bitwise(expr, want):
    assert val(expr) == want


def test_not_of_a_signed_integer_is_the_twos_complement():
    assert val("NOT 5", "DINT") == -6
    assert val("NOT 0", "DINT") == -1


def test_and_of_a_bool_and_a_number_is_a_fault():
    assert "AND of a BOOL and a number" in fault("TRUE AND 3")
    assert "OR of a BOOL and a number" in fault("3 OR FALSE")


def test_decisive_on_a_bitwise_and_names_every_term():
    env = {"a": 4, "b": 3}.__getitem__              # 4 AND 3 = 0: both operands decide it
    assert sorted(decisive(("bin", "AND", ("ref", "a"), ("ref", "b")), env)) == [("a", True), ("b", True)]


# --- 5. operator precedence ---------------------------------------------------------------------

@pytest.mark.parametrize("expr,want", [
    ("2 + 3 * 4", 14), ("(2 + 3) * 4", 20), ("10 - 4 - 3", 3), ("100 / 10 / 5", 2), ("-2 * 3", -6),
    ("2 * 3 MOD 4", 2), ("7 MOD 4 * 2", 6), ("2 + 7 MOD 4", 5), ("-(2 + 3)", -5), ("- -4", 4),
])
def test_arithmetic_precedence(expr, want):
    assert val(expr) == want


@pytest.mark.parametrize("decl,expr,want", [
    ("a : BOOL := TRUE; b : BOOL; c : BOOL;", "a OR b AND c", True),           # AND before OR
    ("a : BOOL := TRUE; b : BOOL := TRUE; c : BOOL;", "a XOR b AND c", True),  # AND before XOR
    ("a : BOOL := TRUE; b : BOOL := TRUE; c : BOOL := TRUE;", "a OR b XOR c", True),  # XOR before OR
    ("a : BOOL; b : BOOL := TRUE;", "NOT a AND b", True),                       # NOT before AND
    ("a : BOOL; b : BOOL;", "NOT a = b", False),                                # NOT before =
    ("i : INT := 2; j : INT := 3;", "i < j AND j < 4", True),                   # < before AND
    ("i : INT := 2; j : INT := 3;", "i + 1 = j", True),                         # + before =
    ("i : INT := 2;", "i * 2 > 3 OR FALSE", True),
])
def test_logic_and_comparison_precedence(decl, expr, want):
    e = run(decl + " x : BOOL;", f"x := {expr};")
    assert e.get("P.x") is want


# --- 6. comparison between numeric types --------------------------------------------------------

@pytest.mark.parametrize("expr,want", [
    ("1 = 1.0", True), ("2 < 2.5", True), ("3 > 2.9", True), ("-1 < 0.0", True), ("2 <> 2.0", False),
    ("3 >= 3.0", True), ("3 <= 2.999", False), ("-32768 < -32767.5", True),
])
def test_integer_real_comparisons(expr, want):
    assert val(expr, "BOOL") is want


def test_int_and_real_variables_compare_by_value():
    e = run("i : INT := 3; r : REAL := 3.0; q : REAL := 3.5; x, y : BOOL;", "x := i = r;\ny := i < q;")
    assert e.get("P.x") is True and e.get("P.y") is True


@TYPED
@pytest.mark.parametrize("expr", ["T#1S = 1000", "TRUE = 1", "TRUE < 2"])
def test_comparing_unrelated_types_is_rejected(expr):
    with pytest.raises((ProgramError, StParseError)):
        run("x : BOOL;", f"x := {expr};")


# --- 7. conversion functions --------------------------------------------------------------------

@pytest.mark.parametrize("expr,typ,want", [
    ("BOOL_TO_INT(TRUE)", "INT", 1), ("BOOL_TO_INT(FALSE)", "INT", 0),
    ("INT_TO_BOOL(0)", "BOOL", False), ("INT_TO_BOOL(1)", "BOOL", True), ("INT_TO_BOOL(-1)", "BOOL", True),
    ("INT_TO_REAL(3)", "REAL", 3.0), ("INT_TO_REAL(-32768)", "REAL", -32768.0),
    ("REAL_TO_INT(1.4)", "INT", 1), ("REAL_TO_INT(1.6)", "INT", 2), ("REAL_TO_INT(-1.6)", "INT", -2),
    ("REAL_TO_INT(-1.4)", "INT", -1), ("REAL_TO_INT(1.5)", "INT", 2), ("REAL_TO_INT(-1.5)", "INT", -2),
    ("REAL_TO_INT(32767.4)", "INT", 32767), ("REAL_TO_INT(-32768.4)", "INT", -32768),
    ("TRUNC(1.9)", "DINT", 1), ("TRUNC(-1.9)", "DINT", -1), ("TRUNC(2147483647.9)", "DINT", 2147483647),
    ("TRUNC(-2147483648.9)", "DINT", -2147483648),
])
def test_conversions_in_range(expr, typ, want):
    got = val(expr, typ)
    assert got == want and type(got) is type(want)


@pytest.mark.parametrize("expr,typ,msg", [
    # destination INT is -32768..32767
    ("REAL_TO_INT(32767.6)", "INT", "outside INT"), ("REAL_TO_INT(-32768.6)", "INT", "outside INT"),
    ("REAL_TO_INT(1.0e10)", "INT", "outside INT"), ("REAL_TO_INT(-1.0e10)", "INT", "outside INT"),
    ("REAL_TO_INT(40000)", "INT", "outside INT"),
    # destination of TRUNC is DINT
    ("TRUNC(2147483648.0)", "DINT", "outside DINT"), ("TRUNC(-2147483649.0)", "DINT", "outside DINT"),
    ("TRUNC(1.0e300)", "DINT", "outside DINT"),
    # wrong source type
    ("BOOL_TO_INT(5)", "INT", "not a BOOL"), ("INT_TO_BOOL(2.5)", "BOOL", "not an integer"),
    ("INT_TO_BOOL(TRUE)", "BOOL", "not an integer"), ("INT_TO_REAL(TRUE)", "REAL", "not an integer"),
    ("INT_TO_REAL(1.5)", "REAL", "not an integer"), ("REAL_TO_INT(TRUE)", "INT", "not a number"),
])
def test_conversions_out_of_range_are_faults(expr, typ, msg):
    assert msg in fault(expr, typ)


def test_int_to_bool_of_any_nonzero_value_is_true():
    """Destination BOOL has no 'out of range': 0 is FALSE, every other value TRUE (documented)."""
    assert val("INT_TO_BOOL(70000)", "BOOL") is True
    assert val("INT_TO_BOOL(-32768)", "BOOL") is True


@pytest.mark.parametrize("v", [math.nan, math.inf, -math.inf])
@pytest.mark.parametrize("fn", ["REAL_TO_INT", "TRUNC"])
def test_conversion_of_nan_and_infinity_is_an_error(fn, v):
    with pytest.raises(X.EvalError):
        X.evaluate(("call", fn, (("lit", v, "REAL"),)), {}.get)


@TYPED
def test_int_to_real_of_a_value_outside_int_is_a_fault():
    """The source is INT: a value outside -32768..32767 means the INT already overflowed."""
    assert "outside INT" in fault("INT_TO_REAL(70000)", "REAL")


# --- 8. invalid function arguments --------------------------------------------------------------

@pytest.mark.parametrize("expr", [
    "ABS()", "ABS(1, 2)", "LIMIT(1, 2)", "LIMIT(1, 2, 3, 4)", "SEL(TRUE, 1)", "SEL(TRUE, 1, 2, 3)",
    "MAX(1)", "MIN(1)", "MUX(0)", "REAL_TO_INT()", "TRUNC(1.0, 2.0)", "NOSUCH(1)",
    "MUX(2, 10, 20)", "MUX(-1, 10, 20)",
])
def test_wrong_function_calls_fail_at_build(expr):
    with pytest.raises((ProgramError, StParseError)):
        run("x : LINT;", f"x := {expr};")


@pytest.mark.parametrize("expr,msg", [
    ("SEL(2, 10, 20)", "selector 2 is not a BOOL"), ("MUX(TRUE, 10, 20)", "not an integer"),
    ("ABS(TRUE)", "not a number"), ("MAX(1, TRUE)", "not a number"), ("LIMIT(0, FALSE, 9)", "not a number"),
])
def test_wrong_argument_types_are_faults(expr, msg):
    assert msg in fault(expr)


@pytest.mark.parametrize("expr,want", [
    ("SEL(TRUE, 10, 20)", 20), ("SEL(FALSE, 10, 20)", 10), ("MUX(0, 10, 20, 30)", 10), ("MUX(2, 10, 20, 30)", 30),
    ("MAX(3, -7, 5)", 5), ("MIN(3, -7, 5)", -7), ("LIMIT(0, 15, 10)", 10), ("LIMIT(0, -5, 10)", 0),
    ("LIMIT(0, 5, 10)", 5), ("ABS(-9)", 9), ("LIMIT(10, 5, 1)", 10),
])
def test_function_results(expr, want):
    assert val(expr) == want


# --- 9. division by zero ------------------------------------------------------------------------

@pytest.mark.parametrize("expr,typ", [("7 / 0", "LINT"), ("7 MOD 0", "LINT"), ("7.0 / 0.0", "LREAL"),
                                      ("7 / 0.0", "LREAL"), ("0 / 0", "LINT"), ("0.0 / 0.0", "LREAL")])
def test_division_by_zero_is_an_explicit_error_not_zero(expr, typ):
    assert "division by zero" in fault(expr, typ)


def test_division_by_a_variable_that_becomes_zero():
    prog = build(parse_text("PROGRAM P\nVAR d : INT := 2; q : INT; after : BOOL; END_VAR\n"
                            "q := 10 / d;\nafter := TRUE;\nEND_PROGRAM", "a.st"))
    e = Engine(prog)
    e.scan(20)
    assert e.get("P.q") == 5 and not e.faults
    e.set_input("P.d", 0)
    e.scan(20)
    e.scan(20)
    assert e.get("P.q") == 5                      # kept, not overwritten with 0
    assert e.get("P.after") is True               # the rest of the scan still ran
    (f,) = e.faults.values()
    assert f.count == 2 and f.line == 3 and "10 / 0" in f.message
    e.set_input("P.d", 5)
    e.scan(20)
    assert e.get("P.q") == 2                      # runs again once the divisor is valid
    assert "it ran again since" in f.text(e.t)


def test_division_by_zero_in_an_if_condition_skips_the_whole_if():
    e = run("d : INT; a, b : BOOL;", "IF 10 / d > 1 THEN a := TRUE; ELSE b := TRUE; END_IF;")
    assert e.get("P.a") is False and e.get("P.b") is False and len(e.faults) == 1


def test_division_by_zero_in_a_fb_input_skips_the_call():
    e = run("d : INT; t : TON; go : BOOL := TRUE;", "t(IN := go, PT := 1000 / d);")
    assert e.get("P.t.IN") is False               # no input written, the timer not called
    assert len(e.faults) == 1


def test_mod_of_real_operands_is_a_fault():
    assert "MOD needs integers" in fault("7.5 MOD 2", "LREAL")


# --- 10. large numeric values -------------------------------------------------------------------

def test_largest_integer_literals():
    assert val("9223372036854775807") == 2**63 - 1
    assert val("-9223372036854775807 - 1") == -2**63
    assert val("16#7FFF_FFFF_FFFF_FFFF") == 2**63 - 1


@pytest.mark.parametrize("lit", ["INT#32768", "INT#-32769", "SINT#128", "USINT#256", "UINT#-1",
                                 "DINT#2147483648", "WORD#16#1_0000", "99999999999999999999999"])
def test_integer_literal_outside_its_type_is_a_parse_error(lit):
    with pytest.raises(StParseError, match=r"outside|larger than"):
        parse_text(f"PROGRAM P\nVAR x : LINT; END_VAR\nx := {lit};\nEND_PROGRAM")


@pytest.mark.parametrize("lit,want", [("INT#32767", 32767), ("INT#-32768", -32768), ("USINT#255", 255),
                                      ("WORD#16#FFFF", 0xFFFF), ("BYTE#2#1111_1111", 255), ("8#17", 15),
                                      ("UINT#8#177777", 0xFFFF), ("2#1000_0000", 128)])
def test_integer_literal_at_the_edge_of_its_type(lit, want):
    assert val(lit) == want


def test_real_overflow_is_a_fault_not_infinity():
    assert "REAL overflow" in fault("1.0e308 * 10.0", "LREAL")
    assert "REAL overflow" in fault("-1.0e308 - 1.0e308", "LREAL")


def test_large_real_values_and_tiny_ones():
    assert val("1.0e308 / 10.0", "LREAL") == 1e307
    assert val("1.0e-300 * 1.0e-10", "LREAL") == pytest.approx(1e-310)


# --- the demo line under the stricter rules -----------------------------------------------------

def test_only_the_overflow_scenario_raises_a_runtime_error():
    """The stricter rules must not fault the demo by accident: only load_cell_over_range is meant to,
    and only on the scaling statement."""
    from pathlib import Path

    from plctrace.sim.run import load_demo, run_scenario
    demo = load_demo(Path(__file__).parents[1] / "demo" / "line")
    for name in [None, *demo.scenarios]:
        faults = run_scenario(demo, name).engine.faults
        if name == "load_cell_over_range":
            assert [(f.file, f.line) for f in faults.values()] == [("line.st", 68)]
        else:
            assert not faults, (name, [f.text() for f in faults.values()])
