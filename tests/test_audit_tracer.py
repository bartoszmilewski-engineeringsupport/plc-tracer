"""Audit C: tracer defects. Each test fails today."""
from pathlib import Path

import pytest

from plctrace import graph
from plctrace.plant import Plant
from plctrace.program import build
from plctrace.sim.engine import Engine
from plctrace.sim.run import Demo, Sim, load_demo
from plctrace.st.parser import parse_text
from plctrace.why import Tracer, render

C1_RANKING = pytest.mark.xfail(
    strict=True,
    reason="C-1: cause ranking blames the start/ready signal (decision pending, see docs/audit/BUG_REGISTER.md)",
)

DEMO = Path(__file__).parents[1] / "demo" / "line"


@pytest.fixture(scope="module")
def demo():
    return load_demo(DEMO)


def trace(demo, steps, ask):
    """Start the line, warm up, then run `steps` (a number = seconds, a dict = action)."""
    sim = Sim(demo)
    sim.run(1.0)
    sim.start_line()
    sim.run(demo.warmup_s)
    for s in steps:
        sim.run(s) if isinstance(s, (int, float)) else sim.do(s)
    conn = graph.connect()
    graph.load(conn, demo, sim.engine, "audit")
    return Tracer(conn).why(ask)


# C-1 ---------------------------------------------------------------------------------------
@C1_RANKING
def test_c1_jam_formed_during_a_wait_is_blamed_on_the_stuck_tote_not_the_palletiser(demo):
    """Pallet change: totes queue and wait. The tote at PE3 sticks while queued. When PAL1 is
    ready again C3 starts, PE3 stays blocked 8 s and the jam latches. The cause is PE3."""
    t = trace(demo, [{"do": "pallet", "value": True}, 15, {"do": "jam", "target": "C3"}, 1,
                     {"do": "pallet", "value": False}, 12], "M3Run")
    assert t.verdict == "fault"
    assert t.causes[0].short == "PE3"
    assert all(r.short != "PalletReady" for r in t.remedies)


@C1_RANKING
def test_c1_motor_broken_before_start_is_blamed_on_the_motor_not_start(demo):
    t = trace(demo, [{"do": "press", "target": "S2"}, 3, {"do": "break_motor", "target": "M4"}, 1,
                     {"do": "start"}, 5], "M4Run")
    assert t.verdict == "fault"
    assert t.causes[0].short == "M4Fb"


@C1_RANKING
def test_c1_dirty_eye_before_start_is_blamed_on_the_eye_not_start(demo):
    t = trace(demo, [{"do": "press", "target": "S2"}, 3, {"do": "eye", "target": "PE2", "value": True}, 1,
                     {"do": "start"}, 10], "M2Run")
    assert t.causes[0].short == "PE2"


# C-2 ---------------------------------------------------------------------------------------
def test_c2_no_feedback_is_not_claimed_still_now_when_the_run_output_is_off(demo):
    """M4 failed, then was repaired; fault not acknowledged. M4Fb is FALSE now only because
    M4Run is FALSE: the tracer cannot know the motor is still broken."""
    t = trace(demo, [{"do": "break_motor", "target": "M4"}, 5,
                     {"do": "break_motor", "target": "M4", "value": False}, 3], "M4Run")
    text = render(t)
    assert "still now" not in text
    assert "M4 motor must be running" not in text        # impossible while M4Run is off
    assert t.remedies and t.remedies[0].short == "StartPb"


# C-3 ---------------------------------------------------------------------------------------
def test_c3_released_estop_is_not_reported_as_safety_circuit_open(demo):
    t = trace(demo, [{"do": "hold", "target": "ES2"}, 3, {"do": "release", "target": "ES2"}, 3], "M3Run")
    assert t.target.value is False
    text = render(t)
    assert "The safety circuit is open." not in text      # K1 is on now (SafetyOk = TRUE)
    assert t.verdict != "safety"
    assert [r.short for r in t.remedies] == ["StartPb"]


# C-4 ---------------------------------------------------------------------------------------
@pytest.mark.xfail(strict=True, reason="C-4: only the top-ranked blocker is shown and remedied (decision pending)")
def test_c4_estop_plus_latched_fault_lists_every_blocker(demo):
    t = trace(demo, [{"do": "jam", "target": "C3"}, 12, {"do": "hold", "target": "ES2"}, 3], "M1Run")
    text = render(t)
    assert "ES2" in text.split("\nFAULT", 1)[1].split("Alarm", 1)[0]   # shown as a cause line
    assert any(r.short == "Es2Ok" for r in t.remedies)                 # release ES2 is a step


@pytest.mark.xfail(strict=True, reason="C-4: only the top-ranked blocker is shown and remedied (decision pending)")
def test_c4_air_low_plus_jam_lists_air_as_a_step(demo):
    t = trace(demo, [{"do": "jam", "target": "C3"}, 12, {"do": "air", "value": False}, 3], "M1Run")
    assert any(r.short == "AirOk" for r in t.remedies)


@pytest.mark.xfail(strict=True, reason="C-4: only the top-ranked blocker is shown and remedied (decision pending)")
def test_c4_estop_alone_has_a_remedy(demo):
    t = trace(demo, [{"do": "hold", "target": "ES2"}, 3], "M3Run")
    assert [r.short for r in t.remedies][:1] == ["Es2Ok"]
    assert any(r.short == "StartPb" for r in t.remedies)   # LineRun is latched: START after release


# C-5 ---------------------------------------------------------------------------------------
def test_c5_engine_trim_inside_the_window_is_not_unchanged_since_startup():
    prog = build(parse_text("""PROGRAM P
VAR Trip, Latch : BOOL; Cnt : INT; END_VAR
Cnt := Cnt + 1;
IF Cnt > 30000 THEN Cnt := 0; END_IF;
IF Trip THEN Latch := TRUE; END_IF;
END_PROGRAM"""))
    e = Engine(prog)
    e.scan(20)
    e.set_input("P.Trip", True)
    e.scan(20)
    e.set_input("P.Trip", False)
    for _ in range(25000):          # 500 s at 50 events/s: the engine trims its own log
        e.scan(20)
    assert e.dropped and e.t < 600_000
    conn = graph.connect()
    graph.load(conn, Demo(Path("."), prog, Plant("test", "P", [], {}, None, [])), e, None)
    t = Tracer(conn).why("Latch")
    assert "since start-up" not in t.target.text          # Latch was FALSE at start-up
    assert "not loaded" in t.target.text


# C-6 ---------------------------------------------------------------------------------------
def test_c6_no_internal_ack_pin_in_the_remedies(demo):
    t = trace(demo, [{"do": "break_motor", "target": "M1"}, {"do": "jam", "target": "C3"}, 15], "M1Run")
    assert all(not r.short.endswith(".Ack") for r in t.remedies)


# C-7 ---------------------------------------------------------------------------------------
def test_c7_cause_line_uses_device_state_words(demo):
    t = trace(demo, [{"do": "press", "target": "S2"}, 3], "M3Run")
    text = render(t)
    assert "now TRUE" not in text and "now not pressed" in text


# C-8 ---------------------------------------------------------------------------------------
def test_c8_note_about_is_case_insensitive(demo):
    import dataclasses
    d2 = dataclasses.replace(demo, notes={"x.md": "---\ntitle: x\nabout: [pe3]\n---\nbody"})
    conn = graph.connect()
    graph.load(conn, d2, None, None)
    rows = list(conn.execute("MATCH (:Note {id: 'x'})-[:ABOUT]->(d) RETURN count(d) AS c"))
    assert rows[0]["c"] == 1
