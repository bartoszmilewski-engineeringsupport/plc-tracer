"""Graph integrity: every node and relationship the loader writes matches the program and plant model.

The loader creates relationships with `MATCH ... CREATE`, so a path that does not resolve would drop
an edge without any error. These tests count each relationship type against the model, check that
nested instance paths (Line.C3.Fault) map to the right statements, and that plant.yaml mistakes are
caught: broken references are errors, disconnected wiring is a warning."""
import shutil
from pathlib import Path

import pytest

from plctrace import expr as X
from plctrace import graph
from plctrace.plant import PlantError, check
from plctrace.sim.engine import FIELD
from plctrace.sim.run import load_demo, run_scenario

DEMO = Path(__file__).parents[1] / "demo" / "line"


@pytest.fixture(scope="module")
def demo():
    return load_demo(DEMO)


@pytest.fixture(scope="module")
def loaded(demo):
    sim = run_scenario(demo, "jam_pe3")
    conn = graph.connect()
    graph.load(conn, demo, sim.engine, "jam_pe3")
    return conn, sim.engine


def q(conn, cypher, **params):
    return list(conn.execute(cypher, params))


def one(conn, cypher, **params):
    (row,) = q(conn, cypher, **params)
    return next(iter(row.values()))


def expected_reads_and_feeds(program):
    reads, feeds = 0, set()
    for w in program.writes:
        roles = {(p, "value") for p, _ in X.negated_refs(w.expr)}
        if w.guard:
            roles |= {(p, "guard") for p, _ in X.negated_refs(w.guard)}
        reads += len(roles)
        feeds |= {(p, w.tag) for p, _ in roles if p != w.tag}
    return reads, len(feeds)


def test_node_counts_match_the_model(demo, loaded):
    conn, engine = loaded
    c = graph.counts(conn)["nodes"]
    p, plant = demo.program, demo.plant
    assert c["Tag"] == len(p.tags)
    assert c["Stmt"] == len(p.writes)
    assert c["Device"] == len(plant.devices)
    assert c["Zone"] == len(plant.zones)
    assert c["Alarm"] == len(plant.alarms)
    assert c["Note"] == len(demo.notes)
    assert c["Line"] == 1
    assert c["Event"] == len(engine.events)          # the demo runs are shorter than the 10 min window


def test_relationship_counts_match_the_model(demo, loaded):
    conn, engine = loaded
    r = graph.counts(conn)["relationships"]
    p, plant = demo.program, demo.plant
    reads, feeds = expected_reads_and_feeds(p)
    assert r["WRITES"] == len(p.writes)
    assert r["READ_BY"] == reads
    assert r["FEEDS"] == feeds
    assert r["WIRED_TO"] == sum(len(d.signals) for d in plant.devices.values())
    assert r["IN_ZONE"] == sum(1 for d in plant.devices.values() if d.zone)
    assert r["FED_BY"] == sum(len(d.fed_by) for d in plant.devices.values())
    assert r["FEEDS_INTO"] == len(plant.zones) - 1 + (1 if plant.downstream else 0)
    assert r["ON"] == len(plant.alarms)
    assert r["CHANGED"] == len(engine.events)
    assert r["BY"] == sum(1 for e in engine.events if e.by != FIELD)


def test_every_statement_writes_exactly_one_tag_and_every_alarm_is_on_one(loaded):
    conn, _ = loaded
    assert one(conn, "MATCH (s:Stmt) WHERE NOT EXISTS { MATCH (s)-[:WRITES]->(:Tag) } RETURN count(s) AS c") == 0
    assert one(conn, "MATCH (s:Stmt)-[w:WRITES]->(:Tag) WITH s, count(w) AS n WHERE n <> 1 RETURN count(s) AS c") == 0
    assert one(conn, "MATCH (a:Alarm) WHERE NOT EXISTS { MATCH (a)-[:ON]->(:Tag) } RETURN count(a) AS c") == 0


def test_nested_instance_paths_map_to_their_statements(demo, loaded):
    conn, _ = loaded
    assert one(conn, "MATCH (t:Tag {path: 'Line.C3.Fault'}) RETURN count(t) AS c") == 1
    insts = {r["i"] for r in q(conn, "MATCH (s:Stmt)-[:WRITES]->(:Tag {path: 'Line.C3.Fault'}) RETURN s.inst AS i")}
    assert insts == {"Line.C3"}                      # only the C3 instance of FB_Zone writes it
    # every statement of an FB instance writes inside that instance, or to a caller's variable by an output
    for r in q(conn, "MATCH (s:Stmt)-[:WRITES]->(t:Tag) RETURN s.inst AS i, s.kind AS k, t.path AS p"):
        assert r["p"].startswith(r["i"] + ".") or r["k"] != "assign", r
    # each zone instance has the same statements, at the same lines
    lines = {z: sorted(r["l"] for r in q(conn, "MATCH (s:Stmt {inst: $i}) RETURN s.line AS l", i=f"Line.{z}"))
             for z in ("C1", "C2", "C3", "C4", "C5")}
    assert len({tuple(v) for v in lines.values()}) == 1 and lines["C1"]


def test_every_relationship_endpoint_is_a_model_path(demo, loaded):
    conn, _ = loaded
    tags = set(demo.program.tags)
    for cypher in ["MATCH (:Stmt)-[:WRITES]->(t:Tag) RETURN DISTINCT t.path AS p",
                   "MATCH (t:Tag)-[:READ_BY]->(:Stmt) RETURN DISTINCT t.path AS p",
                   "MATCH (t:Tag)-[:FEEDS]->(:Tag) RETURN DISTINCT t.path AS p",
                   "MATCH (:Device)-[:WIRED_TO]->(t:Tag) RETURN DISTINCT t.path AS p"]:
        assert {r["p"] for r in q(conn, cypher)} <= tags
    wired = {(r["d"], r["role"], r["p"]) for r in q(conn, "MATCH (d:Device)-[w:WIRED_TO]->(t:Tag) "
                                                         "RETURN d.name AS d, w.role AS role, t.path AS p")}
    assert ("PE3", "blocked", "Line.PE3") in wired and ("M3", "run", "Line.M3Run") in wired
    assert wired == {(d.name, role, path) for d in demo.plant.devices.values() for role, path in d.signals.items()}


# --- plant.yaml validation --------------------------------------------------------------------

def copy_demo(tmp_path) -> Path:
    d = tmp_path / "line"
    shutil.copytree(DEMO, d)
    return d


def edit_plant(folder: Path, old: str, new: str):
    f = folder / "plant.yaml"
    text = f.read_text(encoding="utf-8")
    assert text.count(old) == 1, old
    f.write_text(text.replace(old, new), encoding="utf-8")


def test_the_demo_plant_has_no_warnings(demo):
    assert check(demo.plant, demo.program) == []


@pytest.mark.parametrize("old, new, msg", [
    ("signal: AirOk,", "signal: NoSuchTag,", "signal NoSuchTag is not a variable"),
    ("fed_by: [ES1, ES2, GD1]", "fed_by: [ES1, ES9, GD1]", "fed by unknown device ES9"),
    ("{name: PS1,", "{name: S1,", "device S1 defined twice"),
])
def test_broken_references_in_plant_yaml_are_errors(tmp_path, old, new, msg):
    folder = copy_demo(tmp_path)
    edit_plant(folder, old, new)
    with pytest.raises(PlantError, match=msg):
        load_demo(folder)


def test_disconnected_wiring_gives_warnings(tmp_path):
    folder = copy_demo(tmp_path)
    # H2 wired to an input the program only reads (a lamp must be written): a lamp nobody drives
    edit_plant(folder, "{name: H2, kind: lamp, signal: LampFault,", "{name: H2, kind: lamp, signal: AirOk,")
    warnings = check(*(lambda d: (d.plant, d.program))(load_demo(folder)))
    text = "\n".join(warnings)
    assert "H2 (lamp) is wired to Line.AirOk, which the program never writes" in text
    assert "Line.AirOk is wired to more than one device: H2, PS1" in text
    assert "Line.LampFault is a physical output wired to no device" in text


def test_an_input_the_program_never_reads_is_a_warning(tmp_path):
    folder = copy_demo(tmp_path)
    st = folder / "line.st"
    text = st.read_text(encoding="utf-8")
    old = "    AirOk       AT %IX0.6 : BOOL;"
    assert text.count(old) == 1
    st.write_text(text.replace(old, old + "\n    Spare       AT %IX1.7 : BOOL;"), encoding="utf-8")
    edit_plant(folder, "  - {name: H1,", "  - {name: B9, kind: pressure_switch, signal: Spare, location: x}\n  - {name: H1,")
    demo = load_demo(folder)
    assert "B9 (pressure_switch) is wired to Line.Spare, which the program never reads" in check(demo.plant,
                                                                                                demo.program)


def test_cli_prints_plant_warnings_on_stderr(tmp_path, capsys):
    from plctrace.cli import main
    folder = copy_demo(tmp_path)
    edit_plant(folder, "{name: H2, kind: lamp, signal: LampFault,", "{name: H2, kind: lamp, signal: AirOk,")
    main(["--demo", str(folder), "scenarios"])
    err = capsys.readouterr().err
    assert "warning: H2 (lamp) is wired to Line.AirOk" in err
