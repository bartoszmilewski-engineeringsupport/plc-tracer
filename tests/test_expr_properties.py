"""Property tests: random Structured Text expressions, compiled and run by the scan engine, against an
independent reference evaluator written from the IEC 61131-3 rules.

Each generated expression is printed as ST text twice: fully parenthesised, and with the fewest
parentheses the IEC precedence table allows. Both must give the reference value, so a parser
precedence or associativity bug, an evaluator bug, or a printer bug shows up as a counterexample.

IEC rules the reference uses: integer division truncates toward zero; MOD takes the dividend's sign
(a = (a / b) * b + a MOD b); AND / OR / XOR on integers are bitwise; division and MOD by zero are
runtime errors; precedence, highest first: unary - and NOT, * / MOD, + -, < > <= >=, = <>, AND,
XOR, OR, all binary operators left-associative. A Boolean AND / OR may stop after its left operand
when that decides the result (the standard allows evaluating "only to the extent necessary"), so
FALSE AND (1 / 0 = 0) is FALSE, not a runtime error."""
from dataclasses import dataclass

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from plctrace.program import build
from plctrace.sim.engine import Engine
from plctrace.st.parser import parse_text

PREC = {"OR": 1, "XOR": 2, "AND": 3, "=": 4, "<>": 4, "<": 5, ">": 5, "<=": 5, ">=": 5,
        "+": 6, "-": 6, "*": 7, "/": 7, "MOD": 7}
UNARY = 8
INT_VARS = {"a": 7, "b": -3, "c": 0}
BOOL_VARS = {"p": True, "q": False}


class Undefined(Exception):
    """The expression has no value (division or MOD by zero): the PLC must flag a runtime error."""


@dataclass(frozen=True)
class E:
    op: str              # lit, var, neg, not, or a binary operator
    args: tuple = ()
    value: object = None


def trunc_div(a: int, b: int) -> int:
    if b == 0:
        raise Undefined
    q = abs(a) // abs(b)
    return q if (a < 0) == (b < 0) else -q


def ref(e: E):
    if e.op == "lit":
        return e.value
    if e.op == "var":
        return {**INT_VARS, **BOOL_VARS}[e.value]
    if e.op == "neg":
        return -ref(e.args[0])
    if e.op == "not":
        return not ref(e.args[0])
    a = ref(e.args[0])
    if isinstance(a, bool) and (e.op, a) in (("AND", False), ("OR", True)):
        return a          # IEC: a Boolean expression may be evaluated only as far as its result needs
    b = ref(e.args[1])
    if e.op == "+":
        return a + b
    if e.op == "-":
        return a - b
    if e.op == "*":
        return a * b
    if e.op == "/":
        return trunc_div(a, b)
    if e.op == "MOD":
        return a - b * trunc_div(a, b)
    if e.op in ("AND", "OR", "XOR"):
        if isinstance(a, bool):
            return {"AND": a and b, "OR": a or b, "XOR": a != b}[e.op]
        return {"AND": a & b, "OR": a | b, "XOR": a ^ b}[e.op]      # bitwise on integers
    return {"=": a == b, "<>": a != b, "<": a < b, ">": a > b, "<=": a <= b, ">=": a >= b}[e.op]


def full(e: E) -> str:
    """Every operation in parentheses."""
    if e.op == "lit":
        return ("TRUE" if e.value else "FALSE") if isinstance(e.value, bool) else str(e.value)
    if e.op == "var":
        return e.value
    if e.op == "neg":
        return f"(-{full(e.args[0])})"
    if e.op == "not":
        return f"(NOT {full(e.args[0])})"
    return f"({full(e.args[0])} {e.op} {full(e.args[1])})"


def prec(e: E) -> int:
    return 9 if e.op in ("lit", "var") else UNARY if e.op in ("neg", "not") else PREC[e.op]


def minimal(e: E) -> str:
    """The fewest parentheses: a child is wrapped only if it binds less tightly than its parent
    (or equally, on the right of a left-associative operator)."""
    if e.op in ("lit", "var"):
        return full(e)
    if e.op in ("neg", "not"):
        c = e.args[0]
        inner = minimal(c) if prec(c) > UNARY and not (c.op == "lit" and not isinstance(c.value, bool)
                                                      and c.value < 0) else f"({minimal(c)})"
        return ("-" if e.op == "neg" else "NOT ") + inner
    p = PREC[e.op]
    left, right = e.args
    ls = minimal(left) if prec(left) >= p else f"({minimal(left)})"
    rs = minimal(right) if prec(right) > p else f"({minimal(right)})"
    return f"{ls} {e.op} {rs}"


ints = st.recursive(
    st.one_of(st.integers(0, 40).map(lambda v: E("lit", value=v)), st.sampled_from(sorted(INT_VARS)).map(
        lambda v: E("var", value=v))),
    lambda inner: st.one_of(
        inner.map(lambda x: E("neg", (x,))),
        st.tuples(st.sampled_from(["+", "-", "*", "/", "MOD", "AND", "OR", "XOR"]), inner, inner).map(
            lambda t: E(t[0], (t[1], t[2])))),
    max_leaves=8)


def bools_from(ints_):
    leaf = st.one_of(st.booleans().map(lambda v: E("lit", value=v)),
                     st.sampled_from(sorted(BOOL_VARS)).map(lambda v: E("var", value=v)),
                     st.tuples(st.sampled_from(["=", "<>", "<", ">", "<=", ">="]), ints_, ints_).map(
                         lambda t: E(t[0], (t[1], t[2]))))
    return st.recursive(leaf, lambda inner: st.one_of(
        inner.map(lambda x: E("not", (x,))),
        st.tuples(st.sampled_from(["AND", "OR", "XOR", "=", "<>"]), inner, inner).map(
            lambda t: E(t[0], (t[1], t[2])))), max_leaves=8)


bools = bools_from(ints)


def run(text: str, typ: str):
    decl = "".join(f"{n} : LINT := {v}; " for n, v in INT_VARS.items())
    decl += "".join(f"{n} : BOOL := {'TRUE' if v else 'FALSE'}; " for n, v in BOOL_VARS.items())
    src = f"PROGRAM P\nVAR {decl}x : {typ}; END_VAR\nx := {text};\nEND_PROGRAM"
    e = Engine(build(parse_text(src, "p.st")))
    e.scan(20)
    return e


def check(expr: E, typ: str):
    try:
        want = ref(expr)
    except Undefined:
        want = Undefined
    for text in (full(expr), minimal(expr)):
        e = run(text, typ)
        if want is Undefined:
            assert e.faults, f"{text}: no runtime error for a division by zero"
        else:
            assert not e.faults, f"{text}: {[f.message for f in e.faults.values()]}"
            assert e.get("P.x") == want, f"{text} = {e.get('P.x')!r}, IEC says {want!r}"


SETTINGS = settings(max_examples=400, deadline=None, suppress_health_check=[HealthCheck.too_slow])


@SETTINGS
@given(ints)
def test_random_integer_expressions_follow_iec_rules(expr):
    check(expr, "LINT")


@SETTINGS
@given(bools)
def test_random_boolean_expressions_follow_iec_rules(expr):
    check(expr, "BOOL")


def test_the_printers_agree_with_hand_written_cases():
    """The two printers themselves, so a bug in them cannot hide one in the parser."""
    a, b, c = (E("lit", value=v) for v in (1, 2, 3))
    assert minimal(E("-", (E("-", (a, b)), c))) == "1 - 2 - 3"
    assert minimal(E("-", (a, E("-", (b, c))))) == "1 - (2 - 3)"
    assert minimal(E("*", (E("+", (a, b)), c))) == "(1 + 2) * 3"
    assert minimal(E("neg", (E("+", (a, b)),))) == "-(1 + 2)"
    p, q = E("lit", value=True), E("lit", value=False)
    assert minimal(E("OR", (p, E("AND", (q, p))))) == "TRUE OR FALSE AND TRUE"
    assert minimal(E("AND", (E("OR", (p, q)), p))) == "(TRUE OR FALSE) AND TRUE"
    assert ref(E("MOD", (E("neg", (E("lit", value=7),)), E("lit", value=3)))) == -1
    assert ref(E("/", (E("neg", (E("lit", value=7),)), E("lit", value=3)))) == -2
