"""Scale: a synthetic 50-zone line (tests/synthetic_line.py): the demo's FB_Zone used 50 times in series,
three air-pressure switches each shared by many zones (diamond dependencies) and a seal-in LineRun latch.

Measured on a desktop PC: 1,000 scans of the 50-zone program take about 1.2 s and a `why` that walks the
whole line about 40 ms. CI runners are slower and shared, so the timing bounds here are loose; they catch
a change in complexity (a loop, an exponential walk), not a few percent. Under a line tracer (coverage's
sys.settrace mode, a debugger) every line costs 5 to 10 times more, so the two timing tests are skipped
there. Plain pytest runs them, and so does CI on Python 3.14, where coverage uses sys.monitoring."""
import sys
import time
from pathlib import Path

import pytest

from plctrace import graph
from plctrace.plant import Plant, check
from plctrace.program import build
from plctrace.sim.engine import Engine
from plctrace.sim.run import Demo, Sim, load_demo, run_scenario
from plctrace.st.parser import parse_text
from plctrace.why import Tracer, render

sys.path.insert(0, str(Path(__file__).parent))
from synthetic_line import AIR_GROUPS, write_line  # noqa: E402

ZONES = 50
timed = pytest.mark.skipif(sys.gettrace() is not None, reason="a line tracer (coverage, debugger) skews wall time")


@pytest.fixture(scope="module")
def big(tmp_path_factory):
    return load_demo(write_line(tmp_path_factory.mktemp("scale") / "line", ZONES))


def loaded(demo, name):
    sim = run_scenario(demo, name)
    conn = graph.connect()
    graph.load(conn, demo, sim.engine, name)
    return sim, conn


@pytest.fixture(scope="module")
def jammed(big):
    return loaded(big, "jam_last")


def walk(n):
    yield n
    for c in n.children:
        yield from walk(c)


def test_the_synthetic_line_is_the_size_the_plan_asks_for(big):
    p = big.program
    assert len(big.plant.zones) == ZONES
    assert sum(1 for t in p.tags.values() if t.io in ("DI", "DQ")) >= 150
    assert len(p.tags) >= 250
    assert check(big.plant, p) == []                 # every device wired, every I/O tag has a device


def test_graph_counts_match_the_model_at_scale(big, jammed):
    _, conn = jammed
    c = graph.counts(conn)
    assert c["nodes"]["Tag"] == len(big.program.tags)
    assert c["nodes"]["Stmt"] == len(big.program.writes)
    assert c["nodes"]["Device"] == len(big.plant.devices)
    assert c["nodes"]["Alarm"] == 2 * ZONES
    assert c["relationships"]["WRITES"] == len(big.program.writes)
    assert c["relationships"]["FEEDS_INTO"] == ZONES      # 49 links between zones, and the palletiser
    orphans = list(conn.execute("MATCH (d:Device) WHERE NOT EXISTS { MATCH (d)-[:WIRED_TO]->(:Tag) } "
                                "RETURN d.name AS n", {}))
    assert orphans == []


def test_why_follows_the_whole_line_to_a_jam_in_the_last_zone(jammed):
    """M1 stops because C50 jammed and every zone waits for the next: 50 zones of chain to walk."""
    sim, conn = jammed
    assert sim.engine.get("Line.C50.Fault") is True and sim.engine.get("Line.M1Run") is False
    t = Tracer(conn).why("M1Run")
    assert t.verdict == "fault"
    assert t.causes[0].path == "Line.PE50"
    assert {a["code"] for a in t.alarms} == {"A5002"}
    assert not [n.path for n in walk(t.target) if n.kind == "depth"]


def test_a_shared_air_switch_is_explained_once(big):
    """A diamond: each air switch is the Permit of every zone in its group, so the trace meets it from
    many zones. The air drop opens all three: each is a cause, and each is explained once; every other
    path to it says 'see above'."""
    _, conn = loaded(big, "air_low_1")
    t = Tracer(conn).why("M1Run")
    air = {f"Line.AirOk{g + 1}" for g in range(AIR_GROUPS)}
    assert {c.path for c in t.causes[:AIR_GROUPS]} == air     # then totes stopped at their eyes
    assert t.verdict == "interlock"
    for path in air:
        nodes = [n for n in walk(t.target) if n.path == path]
        assert len(nodes) > 1 and sum(1 for n in nodes if n.kind != "seen") == 1


def test_a_seal_in_and_a_feedback_loop_do_not_loop():
    src = ("PROGRAM P\nVAR Start AT %IX0.0 : BOOL; Stop AT %IX0.1 : BOOL; Run : BOOL; A : BOOL; B : BOOL; END_VAR\n"
           "Run := (Start OR Run) AND NOT Stop;\nA := B OR Run;\nB := A AND Run;\nEND_PROGRAM\n")
    prog = build(parse_text(src, "p.st"))
    e = Engine(prog)
    e.set_input("P.Start", True)
    e.scan(20)
    e.set_input("P.Start", False)
    for _ in range(5):
        e.scan(20)
    conn = graph.connect()
    graph.load(conn, Demo(Path("."), prog, Plant("test", "P", [], {}, None, [])), e, None)
    for name in ("Run", "A", "B"):
        t = Tracer(conn).why(name)
        assert t.verdict == "on"
        assert sum(1 for _ in walk(t.target)) < 30
    assert "Start" in render(Tracer(conn).why("Run"), color=False)


def test_a_very_long_chain_is_cut_cleanly_not_with_a_recursion_error():
    """2,000 copies in a row: the tracer must stop at its depth limit and say so, not crash."""
    n = 2000
    decl = " ".join(f"X{i} : BOOL;" for i in range(n))
    body = f"X{n - 1} := In;\n" + "\n".join(f"X{i} := X{i + 1};" for i in reversed(range(n - 1)))
    src = f"PROGRAM P\nVAR In AT %IX0.0 : BOOL; {decl} END_VAR\n{body}\nEND_PROGRAM\n"
    prog = build(parse_text(src, "p.st"))
    e = Engine(prog)
    e.set_input("P.In", True)
    e.scan(20)
    conn = graph.connect()
    graph.load(conn, Demo(Path("."), prog, Plant("test", "P", [], {}, None, [])), e, None)
    t = Tracer(conn).why("X0")
    assert t.verdict == "on"
    assert "depth limit" in render(t, color=False)


@timed
def test_1000_scans_of_the_50_zone_line(big):
    sim = Sim(big)
    sim.run(1.0)
    sim.start_line()
    t0 = time.perf_counter()
    for _ in range(1000):
        sim.line.tick(20)
    took = time.perf_counter() - t0
    assert sim.engine.get("Line.LineRun") is True
    assert took < 6.0, f"1,000 scans took {took:.2f} s (desktop: about 1.2 s)"


@timed
def test_why_on_the_50_zone_line_is_fast(jammed):
    _, conn = jammed
    tr = Tracer(conn)
    tr.why("M1Run")                                   # warm the query caches
    t0 = time.perf_counter()
    for _ in range(5):
        Tracer(conn).why("M1Run")
    took = (time.perf_counter() - t0) / 5
    assert took < 0.25, f"why took {took * 1000:.0f} ms (desktop: about 40 ms)"
