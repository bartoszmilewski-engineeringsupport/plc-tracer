from pathlib import Path

import pytest

from plctrace.program import build
from plctrace.sim.engine import Engine
from plctrace.sim.run import load_demo, run_scenario
from plctrace.st.parser import parse_text

DEMO = Path(__file__).parents[1] / "demo" / "line"


def engine_for(src: str) -> Engine:
    return Engine(build(parse_text(src)))


def test_ton_r_trig_and_latch():
    e = engine_for("""PROGRAM P
VAR i, edge_q, latch : BOOL; t : TON := (PT := T#100MS); r : R_TRIG; END_VAR
  t(IN := i);
  r(CLK := i);
  edge_q := r.Q;
  IF t.Q THEN latch := TRUE; END_IF;
END_PROGRAM""")
    e.scan(10)
    assert not e.get("P.t.Q")
    e.set_input("P.i", True)
    e.scan(10)
    assert e.get("P.edge_q") and not e.get("P.t.Q")
    e.scan(10)
    assert not e.get("P.edge_q")                   # edge lasts one scan
    for _ in range(10):
        e.scan(10)
    assert e.get("P.t.Q") and e.get("P.t.ET") == 100 and e.get("P.latch")
    e.set_input("P.i", False)
    e.scan(10)
    assert not e.get("P.t.Q") and e.get("P.latch")  # latch holds
    ev = [x for x in e.events if x.tag == "P.latch"]
    assert len(ev) == 1 and ev[0].new is True
    assert ev[0].reads == {"P.t.Q": True, "?P.t.Q": True, "?@": ev[0].i}   # value + what the IF saw


def test_tof_and_counter():
    e = engine_for("""PROGRAM P
VAR i : BOOL; t : TOF := (PT := T#50MS); c : CTU := (PV := 2); END_VAR
  t(IN := i);
  c(CU := i, R := FALSE);
END_PROGRAM""")
    for v in (True, False, True, False):
        e.set_input("P.i", v)
        e.scan(10)
    assert e.get("P.c.CV") == 2 and e.get("P.c.Q")
    assert e.get("P.t.Q")                          # still in the off delay
    for _ in range(6):
        e.scan(10)
    assert not e.get("P.t.Q")


@pytest.fixture(scope="module")
def demo():
    return load_demo(DEMO)


def test_normal_running_has_no_faults(demo):
    sim = run_scenario(demo, None)
    sim.run(120)
    v = sim.engine.v
    assert all(v[f"Line.M{i}Run"] for i in range(1, 6))
    assert not any(v[f"Line.C{i}.Fault"] for i in range(1, 6))
    assert sim.line.delivered > 50


@pytest.mark.parametrize("name, running, fault", [
    ("jam_pe3", "00011", {3: 2}),
    ("broken_m4", "00001", {4: 1}),
    ("estop_es2", "00000", {}),
    ("door_open", "00000", {}),
    ("air_low", "00011", {}),
    ("pallet_change", "00000", {}),
])
def test_scenarios(demo, name, running, fault):
    v = run_scenario(demo, name).engine.v
    assert "".join("1" if v[f"Line.M{i}Run"] else "0" for i in range(1, 6)) == running
    assert {i: v[f"Line.C{i}.FaultCode"] for i in range(1, 6) if v[f"Line.C{i}.FaultCode"]} == fault
