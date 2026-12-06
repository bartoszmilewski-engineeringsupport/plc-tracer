"""Audit A (parser, program model, expressions): one test per confirmed defect, IDs in docs/audit/BUG_REGISTER.md."""
from pathlib import Path

import pytest

from plctrace import expr as X
from plctrace import graph
from plctrace.plant import Plant
from plctrace.program import ProgramError, build
from plctrace.sim.engine import Engine
from plctrace.sim.run import Demo
from plctrace.st.parser import StParseError, parse_text
from plctrace.why import Tracer, decisive

NO_TYPED_VALUES = pytest.mark.xfail(
    strict=True,
    reason="A-3/A-4/A-10/A-18: no typed values yet (decision pending, see docs/audit/BUG_REGISTER.md)",
)


def eng(src, scans=1):
    e = Engine(build(parse_text(src)))
    for _ in range(scans):
        e.scan(20)
    return e


def tracer(src, steps):
    prog = build(parse_text(src))
    e = Engine(prog)
    for st in steps:
        if isinstance(st, dict):
            for k, v in st.items():
                e.set_input(f"P.{k}", v)
        else:
            for _ in range(st):
                e.scan(20)
    conn = graph.connect()
    graph.load(conn, Demo(Path("."), prog, Plant("test", "P", [], {}, None, [])), e, None)
    return Tracer(conn)


def walk(n):
    yield n
    for c in n.children:
        yield from walk(c)


# A-1
def test_not_equal_operator_parses():
    src = "PROGRAM P\nVAR x : INT := 2; r : BOOL; END_VAR\nr := x <> 3;\nEND_PROGRAM"
    assert eng(src).get("P.r") is True


# A-3
@NO_TYPED_VALUES
def test_bool_initialised_with_1_negates_to_false():
    src = "PROGRAM P\nVAR b : BOOL := 1; nb : BOOL; END_VAR\nnb := NOT b;\nEND_PROGRAM"
    assert eng(src).get("P.nb") is False


# A-4
@NO_TYPED_VALUES
def test_real_variable_with_integer_initial_value_divides_as_real():
    src = "PROGRAM P\nVAR r : REAL := 1; q : REAL; END_VAR\nq := r / 2;\nEND_PROGRAM"
    assert eng(src).get("P.q") == 0.5


# A-5
def test_var_in_out_is_passed_by_reference():
    src = """FUNCTION_BLOCK Inc
VAR_IN_OUT X : INT; END_VAR
X := X + 1;
END_FUNCTION_BLOCK
PROGRAM P
VAR n : INT := 10; I : Inc; END_VAR
I(X := n);
END_PROGRAM"""
    try:
        e = eng(src, scans=3)
    except ProgramError:
        return                      # rejecting VAR_IN_OUT is also acceptable
    assert e.get("P.n") == 13


# A-2
def test_write_after_conditional_return_is_explained_with_the_value_the_return_saw():
    src = """PROGRAM P
VAR Busy, Start, Req, Out : BOOL; END_VAR
IF Busy THEN RETURN; END_IF;
Busy := Start;
Out := Req;
END_PROGRAM"""
    t = tracer(src, [1, {"Start": True, "Req": True}, 3]).why("Out")
    busy = [n for n in walk(t.target) if n.short == "Busy"]
    assert all(n.value is False for n in busy)          # Busy was FALSE when the RETURN was skipped
    assert "Start" not in [c.short for c in t.causes]   # Start has nothing to do with Out


# A-6
@pytest.mark.xfail(strict=True, reason="A-6: decisive() follows one key term per AND (decision pending)")
def test_second_blocker_of_an_and_is_followed():
    src = """PROGRAM P
VAR Fault, Auto, Manual, Run : BOOL; END_VAR
Run := NOT Fault AND (Auto OR Manual);
END_PROGRAM"""
    t = tracer(src, [{"Auto": True}, 50, {"Auto": False}, 50, {"Fault": True}, 50]).why("Run")
    assert "Auto" in [c.short for c in t.causes]       # clearing Fault alone will not start Run


@pytest.mark.xfail(strict=True, reason="A-6: decisive() follows one key term per AND (decision pending)")
def test_decisive_flip_of_only_key_term_flips_result():
    e = ("bin", "AND", ("not", ("ref", "a")), ("bin", "OR", ("ref", "b"), ("ref", "c")))
    env = {"a": True, "b": False, "c": False}
    keys = [r for r, k in decisive(e, env.__getitem__) if k]
    assert keys == ["a"]
    flipped = dict(env, a=False)
    assert X.evaluate(e, flipped.__getitem__) != X.evaluate(e, env.__getitem__)


# A-7
@pytest.mark.xfail(strict=True, reason="A-7: decisive() marks every term of XOR/=/SEL/MUX as key (decision pending)")
def test_unselected_sel_input_is_not_a_cause():
    src = """PROGRAM P
VAR Manual, AutoRun, ManRun, Run : BOOL; END_VAR
Run := SEL(Manual, AutoRun, ManRun);
END_PROGRAM"""
    t = tracer(src, [{"AutoRun": True}, 5, {"AutoRun": False}, 5]).why("Run")
    assert "ManRun" not in [c.short for c in t.causes]


@pytest.mark.xfail(strict=True, reason="A-7: decisive() marks every term of XOR/=/SEL/MUX as key (decision pending)")
def test_decisive_xor_does_not_mark_irrelevant_true_term():
    e = ("bin", "XOR", ("bin", "AND", ("ref", "a"), ("ref", "b")), ("ref", "c"))
    env = {"a": True, "b": False, "c": False}
    assert ("a", True) not in decisive(e, env.__getitem__)


# A-8
def test_var_temp_is_reinitialised_each_call():
    src = """FUNCTION_BLOCK F
VAR_OUTPUT o : INT; END_VAR
VAR_TEMP t : INT; END_VAR
t := t + 1; o := t;
END_FUNCTION_BLOCK
PROGRAM P
VAR f : F; r : INT; END_VAR
f(o => r);
END_PROGRAM"""
    assert eng(src, scans=3).get("P.r") == 1


# A-9
@pytest.mark.xfail(strict=True, reason="A-9: user FUNCTIONs cannot be called (decision pending)")
def test_user_function_can_be_called():
    src = """FUNCTION Twice : INT
VAR_INPUT x : INT; END_VAR
Twice := x * 2;
END_FUNCTION
PROGRAM P
VAR r : INT; END_VAR
r := Twice(3);
END_PROGRAM"""
    assert eng(src).get("P.r") == 6


# A-10
@pytest.mark.parametrize("decl,body", [
    ("i : INT := 32767;", "i := i + 1;"),
    ("u : USINT;", "u := u - 1;"),
])
def test_integer_results_stay_in_the_type_range(decl, body):  # A-3: fixed, overflow is a runtime error
    e = eng(f"PROGRAM P\nVAR {decl} END_VAR\n{body}\nEND_PROGRAM")
    v = next(iter(e.v[k] for k in e.v if k.startswith("P.")))
    assert (-32768 <= v <= 32767) if "INT :=" in decl else (0 <= v <= 255)


@NO_TYPED_VALUES
def test_not_of_word_is_the_16_bit_complement():
    src = "PROGRAM P\nVAR w : WORD := 16#00FF; v : WORD; END_VAR\nv := NOT w;\nEND_PROGRAM"
    assert eng(src).get("P.v") == 0xFF00


@NO_TYPED_VALUES
def test_int_assigned_a_real_expression_is_rejected_or_converted():
    src = "PROGRAM P\nVAR i : INT; r : REAL := 1.5; END_VAR\ni := r * 3;\nEND_PROGRAM"
    try:
        e = eng(src)
    except ProgramError:
        return
    assert isinstance(e.get("P.i"), int)


# A-11
@pytest.mark.parametrize("expr", ["FbInst", "MUX(5, 1, 2)", "ABS(1, 2)",
                                  pytest.param("NOT r", marks=NO_TYPED_VALUES)])
def test_bad_expressions_fail_at_build_not_in_the_scan(expr):
    src = f"PROGRAM P\nVAR FbInst : TON; r : REAL; x : INT; END_VAR\nx := {expr};\nEND_PROGRAM"
    with pytest.raises(ProgramError):
        eng(src)


def test_mux_with_a_variable_selector_out_of_range_does_not_stop_the_scan():
    src = "PROGRAM P\nVAR k : INT := 7; x : INT; END_VAR\nx := MUX(k, 10, 20);\nEND_PROGRAM"
    assert eng(src).get("P.x") == 20          # nearest input, documented in KNOWN_LIMITATIONS


# A-12
@pytest.mark.parametrize("lit", ["T#5", "INT#abc"])
def test_bad_literal_gives_a_parse_error_with_line(lit):
    src = f"PROGRAM P\nVAR x : TIME; END_VAR\n\nx := {lit};\nEND_PROGRAM"
    with pytest.raises(StParseError) as ei:
        parse_text(src, "f.st")
    assert ei.value.line == 4


# A-13
@pytest.mark.parametrize("src", [
    "PROGRAM P\nVAR CONSTANT K : INT := 5; END_VAR\nK := 6;\nEND_PROGRAM",
    "PROGRAM P\nVAR T1 : TON; END_VAR\nT1.Q := TRUE;\nEND_PROGRAM",
    "PROGRAM P\nVAR a : BOOL; a : INT; END_VAR\na := 5;\nEND_PROGRAM",
    "VAR_GLOBAL g : INT; END_VAR\nVAR_GLOBAL G : BOOL; END_VAR\nPROGRAM P\nVAR r : INT; END_VAR\nr := g;\nEND_PROGRAM",
    """FUNCTION_BLOCK S
VAR_INPUT i : BOOL; END_VAR VAR_OUTPUT q : BOOL; END_VAR
q := i;
END_FUNCTION_BLOCK
PROGRAM P
VAR s1 : S; END_VAR
s1(q := TRUE);
END_PROGRAM""",
])
def test_invalid_writes_and_duplicate_declarations_are_rejected(src):
    with pytest.raises((ProgramError, StParseError)):
        build(parse_text(src))


# A-14
def test_time_literal_with_decimal_seconds_is_exact():
    from plctrace.st.parser import parse_time
    assert parse_time("T#1.005s") == 1005


# A-15
def test_lint_division_is_exact():
    src = "PROGRAM P\nVAR a : LINT := 9007199254740993; q : LINT; END_VAR\nq := a / 1;\nEND_PROGRAM"
    assert eng(src).get("P.q") == 9007199254740993


# A-16
def test_real_literal_prints_as_valid_st():
    s = X.to_st(("bin", ">", ("ref", "x"), ("lit", 1e-7, "REAL")))
    src = f"PROGRAM P\nVAR x : REAL; r : BOOL; END_VAR\nr := {s};\nEND_PROGRAM"
    parse_text(src)


# A-17
def test_member_init_of_nested_instance_is_a_program_error():
    src = """FUNCTION_BLOCK FI
VAR sub : TON; END_VAR
END_FUNCTION_BLOCK
PROGRAM P
VAR c : FI := (sub := TRUE); END_VAR
END_PROGRAM"""
    with pytest.raises(ProgramError):
        build(parse_text(src))


def test_unknown_member_in_a_standard_fb_initialiser_is_a_program_error():
    src = "PROGRAM P\nVAR t : TON := (PTX := T#1S); END_VAR\nEND_PROGRAM"
    with pytest.raises(ProgramError, match="no member PTX"):
        build(parse_text(src))


# A-18
@NO_TYPED_VALUES
def test_comparison_chain_is_rejected():
    src = "PROGRAM P\nVAR a : INT := 5; b : INT := 3; c : INT := 4; r : BOOL; END_VAR\nr := a < b < c;\nEND_PROGRAM"
    with pytest.raises((ProgramError, StParseError)):
        build(parse_text(src))
