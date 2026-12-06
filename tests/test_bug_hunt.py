"""Bug-hunt tests for PLC Tracer.

Each test pins down a defect found by reading the code (engine, simulator, CLI, MCP):
B1 REAL division by zero (now an explicit runtime error), B2 actions on the wrong device kind, B3 an action with no target,
B4 a broken --demo folder. All four are fixed; the tests keep them fixed.

Run:  pytest tests/test_bug_hunt.py -q
"""

from pathlib import Path

import pytest

from plctrace import expr as X
from plctrace import graph
from plctrace.plant import Plant
from plctrace.program import build
from plctrace.sim.engine import Engine
from plctrace.sim.run import Demo, Sim, load_demo, run_scenario
from plctrace.st.parser import parse_text
from plctrace.why import MAX_DEPTH, Tracer, decisive

DEMO = Path(__file__).parents[1] / "demo" / "line"


def run_src(src: str, steps=()) -> Tracer:
    """Build src, run it, load the graph, return a Tracer (like test_review_cases.run)."""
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


# --- expression / engine -------------------------------------------------------------------

def test_real_division_by_zero_does_not_crash_the_scan():
    """IEC 61131-3 leaves /0 implementation-defined, but an engine must not die mid-scan:
    one bad statement would abort the analysis of a real program.
    Since the arithmetic audit, x / 0 is an explicit runtime error (not a silent 0): the
    statement is skipped and recorded, and the rest of the scan still runs."""
    prog = build(parse_text("""PROGRAM P
VAR Num, Den, Q : REAL := 5.0; OK : BOOL; END_VAR
Den := 0.0;
Q := Num / Den;
OK := Q = 5.0;
END_PROGRAM""", "p.st"))
    e = Engine(prog)
    e.scan(20)
    assert e.get("P.Q") == 5.0                 # not written: no silent 0
    assert e.get("P.OK") is True               # the scan went on after the fault
    (f,) = e.faults.values()
    assert (f.file, f.line) == ("p.st", 4) and "division by zero" in f.message


def test_int_division_by_zero_is_an_explicit_error_in_the_trace():
    """The INT path and the REAL path give the same explicit error; the trace names it."""
    t = run_src("""PROGRAM P
VAR A, B : INT; Q : BOOL; END_VAR
A := 7;
B := 0;
Q := (A / B) = 0;
END_PROGRAM""", [1]).why("Q")
    assert t.target.value is False             # Q was never written
    assert t.verdict == "error"
    assert any("division by zero" in f for f in t.faults)
    assert "RUNTIME ERROR" in t.target.text


def test_div_and_mod_follow_iec_sign_rules():
    def lit(v):
        return ("lit", v, "INT")
    assert X.evaluate(("bin", "/", lit(-7), lit(2)), {}.__getitem__) == -3    # toward zero
    assert X.evaluate(("bin", "MOD", lit(-7), lit(3)), {}.__getitem__) == -1   # dividend sign
    assert X.evaluate(("bin", "MOD", lit(7), lit(-3)), {}.__getitem__) == 1


def test_xor_terms_all_decide():
    vals = {"a": True, "b": False}
    r = lambda x: ("ref", x)  # noqa: E731
    assert decisive(("bin", "XOR", r("a"), r("b")), vals.__getitem__) == [("a", True), ("b", True)]


def test_ctu_counts_rising_edges_not_scans():
    prog = build(parse_text("""PROGRAM P
VAR Cu : BOOL; C1 : CTU := (PV := 5); END_VAR
C1(CU := Cu, R := FALSE);
END_PROGRAM"""))
    e = Engine(prog)
    e.set_input("P.Cu", True)
    for _ in range(3):
        e.scan(20)
    e.set_input("P.Cu", False)
    e.scan(20)
    e.set_input("P.Cu", True)
    e.scan(20)
    assert e.get("P.C1.CV") == 2            # one count per rising edge, not per TRUE scan
    assert e.get("P.C1.Q") is False


def test_double_write_in_one_scan_last_wins_and_history_keeps_both():
    """Two writes to one tag in a scan: the last explains the value, both changes stay in the
    event history (order inside a scan matters)."""
    prog = build(parse_text("""PROGRAM P
VAR X : BOOL; END_VAR
X := TRUE;
X := FALSE;
END_PROGRAM"""))
    e = Engine(prog)
    e.scan(20)
    assert e.get("P.X") is False
    assert [(ev.old, ev.new) for ev in e.events if ev.tag == "P.X"] == [(False, True), (True, False)]
    conn = graph.connect()
    graph.load(conn, Demo(Path("."), prog, Plant("test", "P", [], {}, None, [])), e, None)
    tr = Tracer(conn).why("X")
    assert tr.target.stmt["line"] == 4     # the *second* write explains the value


def test_deep_chains_are_cut_not_fatal():
    n = MAX_DEPTH + 10                     # longer than the tracer follows
    decl = ", ".join(["In"] + [f"X{i}" for i in range(1, n + 1)])
    body = "\n".join("X1 := In;" if i == 1 else f"X{i} := X{i - 1};" for i in range(1, n + 1))
    t = run_src(f"PROGRAM P\nVAR {decl} : BOOL; END_VAR\n{body}\nEND_PROGRAM",
                [{"In": True}, 2]).why(f"X{n}")
    assert t.target.value is True
    cut = [x for x in walk(t.target) if x.kind == "depth"]
    assert cut and "depth limit reached" in cut[0].text


def test_logic_cycle_is_reported_not_fatal():
    t = run_src("""PROGRAM P
VAR A, B : BOOL; END_VAR
A := B;
B := A;
END_PROGRAM""", [1]).why("A")
    assert "seen" in {x.kind for x in walk(t.target)}


# --- simulator action validation ------------------------------------------------------------

@pytest.fixture(scope="module")
def demo():
    return load_demo(DEMO)


def test_actions_validate_the_device_kind(demo):
    """press/hold/break_motor on the wrong kind of device must raise, not silently no-op,
    or an AI agent believes its what_if action ran."""
    sim = run_scenario(demo, None)
    for step in ({"do": "press", "target": "ES2"},        # e-stops are held, not pressed
                 {"do": "hold", "target": "S1"},           # buttons are pressed, not held
                 {"do": "break_motor", "target": "PE3"}):  # an eye cannot break
        with pytest.raises((ValueError, TypeError)):
            sim.do(step)


def test_action_with_no_target_gives_a_clean_error(demo):
    sim = run_scenario(demo, None)
    with pytest.raises((ValueError, TypeError)):
        sim.do({"do": "press"})


def test_cli_demo_folder_errors_are_clean(tmp_path):
    (tmp_path / "line.st").write_text("PROGRAM P\nVAR X : BOOL; END_VAR\nX := TRUE;\nEND_PROGRAM\n")
    import subprocess
    import sys
    r = subprocess.run([sys.executable, "-m", "plctrace.cli", "--demo", str(tmp_path), "why", "X"],
                       capture_output=True, text=True)
    assert r.returncode != 0
    assert "plant.yaml" in r.stderr and "Traceback" not in r.stderr


# --- new fault scenarios (these pass today: they widen the demo) ------------------------------

def test_dirty_eye_forces_a_jam_fault(demo):
    """A forced-blocked photo-eye on a running belt must latch the jam fault."""
    sim = Sim(demo)
    sim.run(1.0)
    sim.start_line()
    sim.run(demo.warmup_s)
    sim.do({"do": "eye", "target": "PE2", "value": True})
    sim.run(12)
    conn = graph.connect()
    graph.load(conn, demo, sim.engine, "dirty_eye")
    t = Tracer(conn).why("M1Run")
    assert t.verdict == "fault"
    assert t.causes[0].short == "PE2"
    assert "A202" in t.summary


def test_double_fault_reports_the_latched_cause(demo):
    """A broken motor downstream plus a stuck tote: the latched motor fault must be the cause."""
    sim = Sim(demo)
    sim.run(1.0)
    sim.start_line()
    sim.run(demo.warmup_s)
    sim.do({"do": "break_motor", "target": "M4"})
    sim.do({"do": "jam", "target": "C3"})
    sim.run(10)
    conn = graph.connect()
    graph.load(conn, demo, sim.engine, "double_fault")
    t = Tracer(conn).why("M1Run")
    assert t.verdict == "fault"
    assert any(c.short == "M4Fb" for c in t.causes)


def test_why_on_an_int_fault_code_finds_the_alarm(demo):
    t = None
    sim = run_scenario(demo, "jam_pe3")
    conn = graph.connect()
    graph.load(conn, demo, sim.engine, "jam_pe3")
    t = Tracer(conn).why("C3.FaultCode")
    assert "A302" in t.summary
    assert any(c.short == "PE3" for c in t.causes)
