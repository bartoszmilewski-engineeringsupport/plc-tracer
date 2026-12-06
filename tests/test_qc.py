"""Quality-control tests: determinism, round-trips, CLI behaviour, graph invariants,
documentation consistency and performance bounds. All should pass on current main.

Run:  pytest tests/test_qc.py -q
"""

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from plctrace import expr as X
from plctrace import graph
from plctrace.server import read_only
from plctrace.sim.run import load_demo, run_scenario
from plctrace.why import Tracer

DEMO = Path(__file__).parents[1] / "demo" / "line"
REPO = Path(__file__).parents[1]
CLI = [sys.executable, "-m", "plctrace.cli"]


@pytest.fixture(scope="module")
def demo():
    return load_demo(DEMO)


def run_cli(*args, timeout=180):
    return subprocess.run(CLI + [str(a) for a in args], capture_output=True, text=True, timeout=timeout)


def loaded(demo, name):
    sim = run_scenario(demo, name)
    conn = graph.connect()
    graph.load(conn, demo, sim.engine, name)
    return conn


# --- determinism ----------------------------------------------------------------------------

@pytest.mark.parametrize("scenario", ["jam_pe3", "broken_m4", "estop_es2",
                                      "door_open", "air_low", "pallet_change"])
def test_scenario_runs_are_event_for_event_deterministic(demo, scenario):
    def signature(name):
        return [(e.i, e.tag, e.old, e.new) for e in run_scenario(demo, name).engine.events]
    assert signature(scenario) == signature(scenario)


def test_default_history_window_keeps_every_event(demo):
    for name in [None, *demo.scenarios]:
        assert not run_scenario(demo, name).engine.dropped, f"{name}: events were trimmed"


# --- the core graph invariant: a write replays to the value it recorded ------------------------

def test_every_assign_reproduces_its_recorded_value(demo):
    """Replaying each assignment with the values it read must give back the value it wrote."""
    sim = run_scenario(demo, "jam_pe3")
    for w in demo.program.writes:
        if w.kind != "assign":
            continue
        last = sim.engine.last.get(w.id)
        if last is None:
            continue
        def get(r, last=last):
            return last.reads[r] if r in last.reads else sim.engine.v[r]
        assert X.evaluate(w.expr, get) == last.value, w.id


# --- every name a user can type resolves ------------------------------------------------------

def test_every_device_zone_and_ask_traces(demo):
    for name in [None, *demo.scenarios]:
        conn = loaded(demo, name)
        tr = Tracer(conn)
        names = [d.name for d in demo.plant.devices.values()] + [z.name for z in demo.plant.zones]
        assert [n for n in names if tr.resolve(n) is None] == []
        sc = demo.scenarios.get(name, {})
        if sc.get("ask"):
            assert tr.why(sc["ask"]).verdict in (
                "fault", "safety", "interlock", "wait", "on", "stopped", "value", "error")


# --- graph integrity ---------------------------------------------------------------------------

def test_active_alarms_match_their_tag_values(demo):
    conn = loaded(demo, "jam_pe3")
    rows = list(conn.execute("MATCH (a:Alarm)-[:ON]->(t:Tag) WHERE a.active "
                             "RETURN a.code AS code, a.value AS want, t.value AS have", {}))
    assert rows and all(r["want"] == r["have"] for r in rows)


def test_every_note_is_about_something(demo):
    conn = loaded(demo, "jam_pe3")
    dangling = [r["id"] for r in conn.execute(
        "MATCH (n:Note) WHERE NOT (n)-[:ABOUT]->() RETURN n.id AS id", {})]
    assert dangling == []


def test_every_event_points_at_its_writer(demo):
    conn = loaded(demo, "jam_pe3")
    bad = [r["i"] for r in conn.execute(
        "MATCH (e:Event) WHERE e.by <> 'FIELD' AND NOT (e)-[:BY]->(:Stmt) RETURN e.i AS i", {})]
    assert bad == []


def test_the_readme_claim_of_15_inputs_holds(demo):
    """README: 'M1Run depends on 15 physical inputs' (ES2 is not among them: it acts
    through the safety relay's wiring). Pin the number so docs and code cannot drift."""
    conn = loaded(demo, "jam_pe3")
    n = list(conn.execute("MATCH (i:Tag)-[:FEEDS*1..40]->(:Tag {path: 'Line.M1Run'}) "
                          "WHERE i.io IN ['DI', 'AI'] RETURN count(DISTINCT i) AS n", {}))[0]["n"]
    assert n == 15


# --- the read-only Cypher guard (extends the cases in test_server.py) --------------------------

@pytest.mark.parametrize("q, ok", [
    ("MATCH (n) REMOVE n.x", False),
    ("MATCH (n) FOREACH (x IN [1] | SET n.v = x) RETURN n", False),
    ("MATCH (n) RETURN n.`SET`, n.`DELETE`", True),          # keywords in backticks are properties
    ("MATCH (n) WHERE n.text = 'FOREACH x SET y' RETURN n", True),
    ("MATCH (n) // a trailing comment", True),
])
def test_read_only_extra_cases(q, ok):
    assert read_only(q) is ok


# --- CLI behaviour ------------------------------------------------------------------------------

def test_cli_scenarios_lists_all_of_them(demo):
    r = run_cli("scenarios")
    assert r.returncode == 0
    for name in demo.scenarios:
        assert name in r.stdout


def test_cli_why_text_and_json_agree(demo):
    r = run_cli("why", "M1Run", "--scenario", "jam_pe3", "--no-color")
    assert r.returncode == 0 and "\033[" not in r.stdout
    assert "FAULT" in r.stdout and "PE3" in r.stdout
    rj = run_cli("why", "M1Run", "--scenario", "jam_pe3", "--json")
    assert rj.returncode == 0
    d = json.loads(rj.stdout)
    for key in ("question", "verdict", "causes", "remedies", "chain", "alarms", "tree"):
        assert key in d
    assert d["verdict"] == "fault" and d["causes"][0]["tag"] == "PE3"


def test_cli_unknown_scenario_and_name_fail_cleanly():
    r = run_cli("why", "M1Run", "--scenario", "flood")
    assert r.returncode != 0 and "unknown scenario" in r.stderr
    r = run_cli("why", "nothing_here", "--scenario", "jam_pe3")
    assert r.returncode != 0 and "no tag, device or zone" in r.stderr


def test_cli_load_then_read_a_stored_graph(tmp_path):
    db = tmp_path / "jam_pe3"
    r = run_cli("load", "--scenario", "jam_pe3", "--db", db)
    assert r.returncode == 0, r.stderr
    r = run_cli("why", "M1Run", "--db", db, "--no-color")
    assert r.returncode == 0 and "PE3" in r.stdout
    r = run_cli("cypher", "MATCH (l:Line) RETURN l.scenario AS s", "--db", db)
    assert r.returncode == 0 and json.loads(r.stdout)[0]["s"] == "jam_pe3"
    r = run_cli("why", "M1Run", "--db", tmp_path / "missing")
    assert r.returncode != 0 and "no Relate store" in r.stderr


# --- web export ---------------------------------------------------------------------------------

def test_web_export_is_fresh_and_clean(tmp_path, demo):
    from plctrace.web import export
    export(demo, tmp_path)
    committed = REPO / "web" / "data"
    files = {p.name for p in committed.glob("*.json")}
    assert {p.name for p in tmp_path.glob("*.json")} == files
    for f in files:
        fresh = json.loads((tmp_path / f).read_text(encoding="utf-8"))
        old = json.loads((committed / f).read_text(encoding="utf-8"))
        assert fresh == old, f"web/data/{f} is stale: run `plctrace web`"
        for tr in fresh.get("traces", {}).values():
            assert "\033[" not in tr["text"] and "<span" in tr["html"]


# --- performance ---------------------------------------------------------------------------------

def test_tracer_is_fast_enough_for_the_demo(demo):
    conn = loaded(demo, "jam_pe3")
    tr = Tracer(conn)
    tr.why("M1Run")                       # warm the caches
    start = time.perf_counter()
    tr.why("M1Run")
    assert time.perf_counter() - start < 2.0
