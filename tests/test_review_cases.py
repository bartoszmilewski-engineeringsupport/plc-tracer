"""Small programs for the cases the code review found: seal-ins, branch bodies that change
their own condition, RETURN, one-scan pulses, timers other than TON, defaults."""

from pathlib import Path

import pytest

from plctrace import expr as X
from plctrace import graph
from plctrace.graph import parse_note
from plctrace.plant import Plant
from plctrace.program import ProgramError, build
from plctrace.sim.engine import Engine
from plctrace.sim.run import Demo
from plctrace.st.parser import parse_text
from plctrace.why import Tracer


def run(src: str, steps: list, **load_kw) -> Tracer:
    """Build `src`, then for each step: a dict sets inputs of program P, an int runs that many 20 ms scans."""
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
    graph.load(conn, Demo(Path("."), prog, Plant("test", "P", [], {}, None, [])), e, None, **load_kw)
    return Tracer(conn)


def walk(n):
    yield n
    for c in n.children:
        yield from walk(c)


SEAL = """PROGRAM P
VAR Start, Stop, Run, Out : BOOL; END_VAR
Run := (Start OR Run) AND NOT Stop;
Out := Run;
END_PROGRAM"""


def test_seal_in_on_is_explained_by_the_start_that_set_it():
    t = run(SEAL, [1, {"Start": True}, 2, {"Start": False}, 5]).why("Out")
    assert t.target.value is True
    assert t.causes[0].short == "Start" and t.causes[0].value is True
    run_node = next(n for n in walk(t.target) if n.short == "Run")
    assert run_node.kind == "latched" and "seal-in" in run_node.text


def test_seal_in_off_is_explained_by_the_stop_that_dropped_it():
    t = run(SEAL, [1, {"Start": True}, 2, {"Start": False}, 5, {"Stop": True}, 2, {"Stop": False}, 3]).why("Out")
    assert t.target.value is False
    assert t.causes[0].short == "Stop" and t.causes[0].value is True
    assert [r.short for r in t.remedies] == ["Start"]


FLAG = """PROGRAM P
VAR Go, Flag, Done : BOOL; END_VAR
IF Go AND NOT Flag THEN
  Flag := TRUE;
  Done := Flag;
END_IF;
END_PROGRAM"""


def test_condition_values_are_the_ones_the_if_saw():
    tr = run(FLAG, [1, {"Go": True}, 3])
    t = tr.why("Done")
    assert t.causes[0].short == "Go"
    assert t.remedies == []                  # no write would change Done back


def test_one_scan_pulse_is_seen_at_its_value():
    t = run("""PROGRAM P
VAR Trip, Latch : BOOL; END_VAR
IF Trip THEN Latch := TRUE; END_IF;
END_PROGRAM""", [1, {"Trip": True}, 1, {"Trip": False}, 3]).why("Latch")
    assert t.causes[0].short == "Trip" and t.causes[0].value is True


def test_history_outside_the_window_is_said_so():
    t = run("""PROGRAM P
VAR Trip, Latch : BOOL; END_VAR
IF Trip THEN Latch := TRUE; END_IF;
END_PROGRAM""", [1, {"Trip": True}, 1, {"Trip": False}, 50], events_window_ms=100).why("Latch")
    assert t.target.kind == "initial" and "not loaded" in t.target.text


def test_default_then_override_follows_the_override_condition():
    t = run("""PROGRAM P
VAR Other, Dflt : BOOL; END_VAR
Dflt := FALSE;
IF Other THEN Dflt := TRUE; END_IF;
END_PROGRAM""", [2]).why("Dflt")
    assert t.causes[0].short == "Other"


def test_tp_pulse_over_is_not_an_interlock():
    t = run("""PROGRAM P
VAR En, Pulse : BOOL; P1 : TP := (PT := T#1S); END_VAR
P1(IN := En);
Pulse := P1.Q;
END_PROGRAM""", [1, {"En": True}, 100]).why("Pulse")
    assert t.target.value is False and t.verdict == "stopped"
    assert "pulse is over" in t.causes[0].text


def test_tof_wording():
    src = """PROGRAM P
VAR En, Out : BOOL; T1 : TOF := (PT := T#1S); END_VAR
T1(IN := En);
Out := T1.Q;
END_PROGRAM"""
    q = lambda t: next(n for n in walk(t.target) if n.short == "T1.Q")  # noqa: E731
    assert "follows IN" in q(run(src, [1, {"En": True}, 3]).why("Out")).text
    assert "off-delay running" in q(run(src, [1, {"En": True}, 3, {"En": False}, 10]).why("Out")).text
    t = run(src, [1, {"En": True}, 3, {"En": False}, 100]).why("Out")
    assert "run out" in q(t).text and t.causes[0].short == "En"


def test_tof_et_holds_pt_after_expiry():
    e = Engine(build(parse_text("""PROGRAM P
VAR En : BOOL; T1 : TOF := (PT := T#100MS); END_VAR
T1(IN := En);
END_PROGRAM""")))
    e.set_input("P.En", True)
    e.scan(20)
    e.set_input("P.En", False)
    for _ in range(10):
        e.scan(20)
    assert e.get("P.T1.Q") is False and e.get("P.T1.ET") == 100


def test_return_guards_the_statements_after_it():
    p = build(parse_text("""PROGRAM P
VAR Stop, Run : BOOL; END_VAR
IF Stop THEN RETURN; END_IF;
Run := TRUE;
END_PROGRAM"""))
    w = next(w for w in p.writes if w.tag == "P.Run")
    assert X.evaluate(w.guard, {"P.Stop": False}.__getitem__) is True
    assert X.evaluate(w.guard, {"P.Stop": True}.__getitem__) is False


@pytest.mark.parametrize("src, msg", [
    ("""FUNCTION_BLOCK F
VAR_INPUT X : BOOL; END_VAR
VAR_OUTPUT Y : BOOL; END_VAR
Y := X;
END_FUNCTION_BLOCK
PROGRAM P
VAR A, B, R1, R2 : BOOL; f : F; END_VAR
f(X := A);
R1 := f.Y;
f(X := B);
R2 := f.Y;
END_PROGRAM""", "already called"),
    ("""PROGRAM P
VAR A : BOOL; END_VAR
EXIT;
END_PROGRAM""", "EXIT"),
    ("""FUNCTION_BLOCK F
VAR inner : F; END_VAR
END_FUNCTION_BLOCK
PROGRAM P
VAR f : F; END_VAR
END_PROGRAM""", "itself"),
])
def test_program_errors(src, msg):
    with pytest.raises(ProgramError, match=msg):
        build(parse_text(src))


def test_mod_takes_the_sign_of_the_dividend():
    lit = lambda v: ("lit", v, "INT")  # noqa: E731
    assert X.evaluate(("bin", "MOD", lit(-7), lit(3)), {}.__getitem__) == -1
    assert X.evaluate(("bin", "MOD", lit(7), lit(3)), {}.__getitem__) == 1


def test_note_about_may_be_one_name():
    assert parse_note("x.md", "---\ntitle: T\nabout: M3\n---\nbody")["about"] == ["M3"]


@pytest.mark.parametrize("src, name", [
    ("Cnt := Cnt + 1;\nOut := Cnt > 3;", "Cnt"),
    ("Blink := NOT Blink;\nOut := Blink;", "Blink"),
])
def test_counter_and_toggle_are_not_seal_ins(src, name):
    t = run(f"PROGRAM P\nVAR Cnt : INT; Blink, Out : BOOL; END_VAR\n{src}\nEND_PROGRAM", [5]).why(name)
    assert "seal-in" not in t.target.text


def test_nested_if_keeps_what_the_outer_if_saw():
    t = run("""PROGRAM P
VAR A, B, X, Y : BOOL; END_VAR
IF A THEN
  A := FALSE;
  IF A OR B THEN X := TRUE; END_IF;
END_IF;
Y := X;
END_PROGRAM""", [{"B": True}, 1, {"A": True}, 3]).why("Y")
    assert t.causes[0].short == "A" and t.causes[0].value is True


def test_default_with_several_overrides_names_every_line():
    t = run("""PROGRAM P
VAR A, B, X : BOOL; END_VAR
X := FALSE;
IF A THEN X := TRUE; END_IF;
IF B THEN X := TRUE; END_IF;
END_PROGRAM""", [2]).why("X")
    assert "lines 4, 5" in t.target.text
    assert {c.short for c in t.causes} == {"A", "B"}
