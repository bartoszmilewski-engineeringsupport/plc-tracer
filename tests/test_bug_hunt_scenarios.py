"""The four bug-hunting scenarios in demo/line/scenarios.yaml.

flutter_pe3           PE3 toggles blocked / clear / blocked in three consecutive 20 ms scans
jam_pe2_pe4           totes stick at PE2 and PE4 in the same scan
load_cell_over_range  LC1 reads 32767 (over range) and FB_Scale's INT multiplication overflows
stale_jam             a jam latched 15 minutes ago, older than the 10-minute event history
"""
import asyncio
import json
from pathlib import Path

import pytest

from plctrace import graph
from plctrace.sim.engine import Engine
from plctrace.sim.run import Sim, load_demo, run_scenario
from plctrace.why import Tracer, render

DEMO = Path(__file__).parents[1] / "demo" / "line"


@pytest.fixture(scope="module")
def demo():
    return load_demo(DEMO)


def traced(demo, name):
    sim = run_scenario(demo, name)
    conn = graph.connect()
    graph.load(conn, demo, sim.engine, name)
    return sim, Tracer(conn).why(demo.scenarios[name]["ask"])


# --- 1. the fluttering photo-eye ---------------------------------------------------------------

def test_flutter_resets_the_jam_timer_instead_of_accumulating(demo):
    sim = Sim(demo)
    sim.run(1.0)
    sim.start_line()
    sim.run(demo.warmup_s)
    e = sim.engine
    seen = []
    for value in (True, False, True):               # three consecutive scans
        sim.do({"do": "eye", "target": "PE3", "value": value})
        sim.line.tick(sim.dt)
        seen.append((e.get("Line.C3.JamTimer.IN"), e.get("Line.C3.JamTimer.ET")))
    assert e.get("Line.C3.Running") is True
    (in1, et1), (in2, et2), (in3, et3) = seen
    assert (in1, in2, in3) == (True, False, True)
    assert et2 == 0                                 # TON: IN FALSE resets ET at once
    assert et1 == et3 == 0                          # each rising IN starts timing from zero
    for _ in range(5):                              # stays blocked: ET counts from the second block only
        sim.line.tick(sim.dt)
    assert e.get("Line.C3.JamTimer.ET") == 5 * sim.dt


def test_flutter_latches_no_jam_and_the_line_keeps_running(demo):
    sim, t = traced(demo, "flutter_pe3")
    e = sim.engine
    assert e.get("Line.C3.Fault") is False and e.get("Line.AnyFault") is False
    assert e.get("Line.LineRun") is True and t.verdict == "on"
    assert not e.faults


# --- 2. two jams in the same scan --------------------------------------------------------------

def test_dual_jam_reports_both_blockers_and_both_remedies(demo):
    sim, t = traced(demo, "jam_pe2_pe4")
    assert t.verdict == "fault"
    assert {c.path for c in t.causes} >= {"Line.PE2", "Line.PE4"}
    assert {a["code"] for a in t.alarms} >= {"A202", "A402"}
    steps = [m.path for m in t.remedies]
    assert "Line.PE2" in steps and "Line.PE4" in steps
    assert steps[-1] == "Line.StartPb"              # START acknowledges, after both eyes are clear
    text = render(t, color=False)
    assert "PE2" in text and "PE4" in text


def test_dual_jam_answer_is_the_same_every_run(demo):
    _, a = traced(demo, "jam_pe2_pe4")
    _, b = traced(demo, "jam_pe2_pe4")
    assert json.dumps(a.to_dict(), sort_keys=True) == json.dumps(b.to_dict(), sort_keys=True)


# --- 3. INT overflow in a scaling FB -----------------------------------------------------------

def test_overflow_skips_the_statement_and_the_scan_goes_on(demo):
    sim = run_scenario(demo, "load_cell_over_range")
    e = sim.engine
    assert e.get("Line.PalletLoadRaw") == 32767
    assert e.get("Line.PalletLoad") == 800          # the last good value (400 counts * 2): not 65534, not 0
    assert e.get("Line.M1Run") is True and e.get("Line.LineRun") is True   # the plant scan did not stop
    (f,) = e.faults.values()
    assert (f.file, f.line) == ("line.st", 68) and "INT overflow" in f.message
    assert f.last_t == e.t and f.count > 1          # active, every scan since


def test_overflow_is_the_verdict_and_names_file_and_line(demo):
    _, t = traced(demo, "load_cell_over_range")
    assert t.verdict == "error"                     # PalletLoad only copies LoadScale.Out, whose statement failed
    assert any("line.st:68: INT overflow" in f for f in t.faults)
    text = render(t, color=False)
    assert "ERROR" in text and "line.st:68" in text and "LC1" in text


def test_overflow_is_listed_by_the_mcp_server(demo):
    pytest.importorskip("mcp")
    from mcp import Client

    from plctrace.server import make_server, open_session

    async def run():
        session, owner = open_session(str(DEMO), "load_cell_over_range")
        try:
            async with Client(make_server(session, owner)) as c:
                status = json.loads((await c.call_tool("line_status", {})).content[0].text)
                why = json.loads((await c.call_tool("why", {"name": "PalletLoad"})).content[0].text)
                return status, why
        finally:
            owner.close(session)

    status, why = asyncio.run(run())
    assert any("line.st:68: INT overflow" in f for f in status["runtime_errors"])
    assert why["verdict"] == "error"


def test_cli_shows_the_overflow(capsys):
    from plctrace.cli import main
    main(["--demo", str(DEMO), "why", "PalletLoad", "-s", "load_cell_over_range", "--no-color"])
    out = capsys.readouterr().out
    assert "line.st:68: INT overflow" in out and "ERROR" in out


# --- 4. a latch older than the event history ---------------------------------------------------

def test_stale_latch_is_explained_without_its_history(demo):
    sim, t = traced(demo, "stale_jam")
    assert sim.engine.t > 15 * 60_000
    assert t.verdict == "fault"
    assert {a["code"] for a in t.alarms} == {"A302"}
    text = render(t, color=False)
    assert "older history is not loaded" in text and "C3.Fault" in text


def test_stale_latch_graph_holds_no_event_before_its_history_start(demo):
    sim = run_scenario(demo, "stale_jam")
    conn = graph.connect()
    graph.load(conn, demo, sim.engine, "stale_jam")
    (line,) = conn.execute("MATCH (l:Line) RETURN l.history_from AS hf, l.t AS t", {})
    assert line["hf"] == line["t"] - 600_000
    (old,) = conn.execute("MATCH (e:Event) WHERE e.t < $hf RETURN count(e) AS c", {"hf": line["hf"]})
    assert old["c"] == 0


def test_latched_values_after_a_restart_trace_without_any_events(demo):
    """A PLC restarted with its retained values: the fault is TRUE, and the engine has no events."""
    before = run_scenario(demo, "jam_pe3").engine
    after = Engine(demo.program)
    after.v.update(before.v)
    after.t = before.t
    after.scan(20)                                  # the restarted PLC scans: nothing changes, so no events
    assert not after.events
    conn = graph.connect()
    graph.load(conn, demo, after, "restart")
    t = Tracer(conn).why("M1Run")
    assert t.verdict == "fault"
    assert "C3.Fault" in render(t, color=False)
