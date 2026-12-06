"""Audit B: failing tests for confirmed defects (scan engine, standard FBs, simulator)."""
import pytest
from pathlib import Path

from plctrace import expr as X
from plctrace import graph
from plctrace.plant import Plant
from plctrace.program import build
from plctrace.sim.engine import Engine
from plctrace.sim.run import Demo, Sim, load_demo, play, run_scenario
from plctrace.st.parser import parse_text
from plctrace.why import Tracer

DEMO = Path(__file__).parents[1] / "demo" / "line"


def eng(src: str, **kw) -> Engine:
    return Engine(build(parse_text(src)), **kw)


# B-1
def test_var_temp_is_reinitialised_every_call():
    e = eng("""PROGRAM P
VAR_TEMP x : INT; END_VAR
VAR y : INT; END_VAR
  x := x + 1;
  y := x;
END_PROGRAM""")
    for _ in range(3):
        e.scan(20)
    assert e.get("P.y") == 1          # IEC: VAR_TEMP starts from its initial value on each call


# B-2
def test_var_in_out_writes_back_to_the_caller():
    e = eng("""FUNCTION_BLOCK Inc
VAR_IN_OUT n : INT; END_VAR
  n := n + 1;
END_FUNCTION_BLOCK
PROGRAM P
VAR c : INT; f : Inc; END_VAR
  f(n := c);
END_PROGRAM""")
    e.scan(20)
    e.scan(20)
    assert e.get("P.c") == 2          # IEC: VAR_IN_OUT is passed by reference


# B-3
def test_return_guard_reads_are_the_values_the_return_saw():
    prog = build(parse_text("""PROGRAM P
VAR a, go, x : BOOL; END_VAR
  IF a THEN RETURN; END_IF;
  a := go;
  x := go;
END_PROGRAM"""))
    e = Engine(prog)
    e.set_input("P.go", True)
    e.scan(20)
    w = next(w for w in prog.writes if w.tag == "P.x")
    ev = next(v for v in e.events if v.tag == "P.x")
    def get(r):
        return ev.reads[f"?{r}"] if f"?{r}" in ev.reads else ev.reads[r]  # as why.py reads them
    assert X.evaluate(w.cond, get) is True     # the write ran, so its recorded condition must hold


# B-4
def test_trimmed_history_is_not_reported_as_unchanged_since_start_up():
    prog = build(parse_text("""PROGRAM P
VAR go, latch, blink : BOOL; END_VAR
  IF go THEN latch := TRUE; END_IF;
  blink := NOT blink;
END_PROGRAM"""))
    e = Engine(prog, max_events=40)
    e.set_input("P.go", True)
    e.scan(20)
    e.set_input("P.go", False)
    for _ in range(100):
        e.scan(20)
    assert e.dropped and not any(v.tag == "P.latch" for v in e.events)
    conn = graph.connect()
    graph.load(conn, Demo(Path("."), prog, Plant("test", "P", [], {}, None, [])), e, None)
    t = Tracer(conn).why("latch")
    assert t.target.value is True
    assert "since start-up" not in t.target.text      # latch was FALSE at start-up


# B-5
def test_tp_does_not_restart_when_pt_grows_after_the_pulse():
    e = eng("""PROGRAM P
VAR i : BOOL; pt : TIME := T#50MS; tp : TP; END_VAR
  tp(IN := i, PT := pt);
END_PROGRAM""")
    e.set_input("P.i", True)
    for _ in range(6):
        e.scan(10)
    assert not e.get("P.tp.Q")                 # pulse over, IN still TRUE
    e.set_input("P.pt", 200)
    e.scan(10)
    assert not e.get("P.tp.Q")                 # IEC: only a new rising edge of IN starts a pulse


# B-6
def test_play_keeps_step_times_and_run_length():
    sim = Sim(load_demo(DEMO))
    t0 = sim.engine.t
    seen = []
    do = sim.do
    sim.do = lambda st: (seen.append(sim.engine.t - t0), do(st))
    play(sim, [{"at": 0.25, "do": "air", "value": False}, {"at": 0.5, "do": "air", "value": True}], 1.0)
    assert seen == [240, 500] or seen == [260, 500]    # 0.25 s is 12.5 scans; 0.5 s is exactly 25
    assert sim.engine.t - t0 == 1000


# B-7
def test_action_at_the_end_of_the_run_is_not_silently_dropped():
    demo = load_demo(DEMO)
    sim = run_scenario(demo, "air_low")
    play(sim, [{"at": 3, "do": "air", "value": True}], 3)
    assert sim.engine.get("Line.AirOk") is True


# B-8
def test_eye_action_stores_a_bool():
    sim = Sim(load_demo(DEMO))
    play(sim, [{"do": "eye", "target": "PE2", "value": 1}], 0.1)
    assert sim.engine.get("Line.PE2") is True


def test_air_action_without_value_is_rejected():
    sim = Sim(load_demo(DEMO))
    with pytest.raises(ValueError, match="air needs value"):   # documented as "air (value true/false)"
        play(sim, [{"do": "air"}], 0.1)
    assert sim.engine.get("Line.AirOk") is True       # and the air was not silently dropped


@pytest.mark.parametrize("act", ["air", "pallet", "hold", "break_motor", "eye"])
def test_string_values_are_refused_not_read_as_true(act):
    sim = Sim(load_demo(DEMO))
    target = {"hold": "ES2", "break_motor": "M4", "eye": "PE2"}.get(act)
    with pytest.raises(ValueError):
        sim.do({"do": act, "target": target, "value": "false"})   # bool("false") is True


# B-9
def test_ltime_values_are_not_in_the_event_history():
    e = eng("""PROGRAM P
VAR i : BOOL := TRUE; x : LTIME; t : TON := (PT := T#1S); END_VAR
  t(IN := i);
  x := t.ET;
END_PROGRAM""")
    for _ in range(5):
        e.scan(20)
    assert not [v for v in e.events if v.tag == "P.x"]


# B-10
@pytest.mark.xfail(strict=True, reason="B-10 (= A-4): no typed values yet (decision pending)")
def test_int_tag_never_holds_a_fraction():
    e = eng("""PROGRAM P
VAR r : REAL := 2.5; i : INT; END_VAR
  i := r * 3;
END_PROGRAM""")
    e.scan(20)
    assert isinstance(e.get("P.i"), int)


# X-1
def test_a_plant_without_downstream_machine_delivers_totes_instead_of_crashing():
    demo = load_demo(DEMO)
    ready = demo.plant.downstream.signals["ready"]
    demo.plant.downstream = None                       # plant.yaml allows leaving it out
    sim = Sim(demo)
    sim.engine.set_input(ready, True)                  # nothing drives it now: hold it ready
    sim.run(1.0)
    sim.start_line()
    sim.run(40)                                        # the first tote reaches the end after ~33 s
    assert sim.line.delivered > 0
