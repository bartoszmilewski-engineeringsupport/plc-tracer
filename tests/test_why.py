from pathlib import Path

import pytest

from plctrace import graph
from plctrace.sim.run import load_demo, run_scenario
from plctrace.why import Tracer, decisive, render

DEMO = Path(__file__).parents[1] / "demo" / "line"


@pytest.fixture(scope="module")
def demo():
    return load_demo(DEMO)


def tracer_for(demo, scenario):
    sim = run_scenario(demo, scenario)
    conn = graph.connect()
    graph.load(conn, demo, sim.engine, scenario)
    return Tracer(conn)


def test_decisive_terms():
    vals = {"a": True, "b": False, "c": False, "d": True}
    get = vals.__getitem__
    r = lambda x: ("ref", x)  # noqa: E731
    # a AND b AND NOT d = FALSE: b and NOT d each block on their own
    e = ("bin", "AND", ("bin", "AND", r("a"), r("b")), ("not", r("d")))
    assert decisive(e, get) == [("b", True), ("d", True)]
    # a AND NOT b = TRUE: both are needed, neither decides alone
    e = ("bin", "AND", r("a"), ("not", r("b")))
    assert decisive(e, get) == [("a", False), ("b", False)]
    # b OR a = TRUE: a decides
    assert decisive(("bin", "OR", r("b"), r("a")), get) == [("a", True)]


@pytest.mark.parametrize("scenario, ask, verdict, cause, alarm", [
    ("jam_pe3", "M1Run", "fault", "PE3", "A302"),
    ("broken_m4", "M2Run", "fault", "M4Fb", "A401"),
    ("estop_es2", "M3Run", "safety", "Es2Ok", "A010"),
    ("door_open", "LampRun", "safety", "DoorClosed", "A010"),
    ("air_low", "M1Run", "interlock", "AirOk", "A011"),
    ("pallet_change", "M4Run", "wait", "PalletReady", None),
])
def test_root_causes(demo, scenario, ask, verdict, cause, alarm):
    t = tracer_for(demo, scenario).why(ask)
    assert t.target.value is False
    assert t.verdict == verdict
    assert t.causes[0].short == cause
    assert t.causes[0].device is not None
    if alarm:
        assert alarm in t.summary
    text = render(t)
    assert f"\n{verdict.upper():<10}{t.target.short} is FALSE" in text
    assert "\033[" not in text                      # no colour codes unless asked
    assert "\033[" in render(t, color=True)


def test_jam_trace_goes_through_the_zone_chain_and_the_latch(demo):
    t = tracer_for(demo, "jam_pe3").why("M1")          # a device name works too
    assert t.chain == ["M1Run", "C1.Run", "C1.Available", "C1.NextAvailable", "C2.Available",
                       "C2.NextAvailable", "C3.Available", "C3.Fault", "C3.JamTimer.Q", "C3.JamTimer.IN",
                       "C3.EyeBlocked", "PE3"]
    fault = next(n for n in _walk(t.target) if n.short == "C3.Fault")
    assert fault.kind == "latched" and fault.since is not None
    assert [r.short for r in t.remedies] == ["PE3", "StartPb"]
    assert any(n["id"] == "pe3-transfer-eye" for n in t.causes[0].notes)


def test_wait_is_not_a_fault(demo):
    t = tracer_for(demo, "pallet_change").why("C4")      # a zone name works too
    assert t.question == "Why is M4Run FALSE?"
    assert t.verdict == "wait" and "normal wait" in t.summary


def test_unknown_name(demo):
    with pytest.raises(KeyError):
        tracer_for(demo, None).why("nothing_here")


def _walk(n):
    yield n
    for c in n.children:
        yield from _walk(c)
