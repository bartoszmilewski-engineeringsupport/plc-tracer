"""The QC test plan v1.0 items not already covered elsewhere (QC-01 parser positions are in
test_parser_fuzz.py; the 50-zone scale items are in test_scale.py).

QC-07 note: the plan asks for unique keys on "Tag.name" and "Device.id". In this graph the key of a tag is
its full path (Line.C3.Fault): Tag.name is the variable's own name and repeats in every FB instance (each
zone has a Fault). Devices have no id; Device.name (M3, PE3) is the key. So the constraints are on
Tag.path, Device.name, Stmt.id, Alarm.code and Zone.name."""
import asyncio
import json
import re
from pathlib import Path

import pytest

from plctrace import graph
from plctrace.program import build
from plctrace.sim.engine import Engine
from plctrace.sim.run import Sim, load_demo, run_scenario
from plctrace.st.parser import StParseError, parse_text
from plctrace.why import Tracer, render

DEMO = Path(__file__).parents[1] / "demo" / "line"


@pytest.fixture(scope="module")
def demo():
    return load_demo(DEMO)


def program(decl: str, body: str = ""):
    return build(parse_text(f"PROGRAM P\nVAR {decl} END_VAR\n{body}\nEND_PROGRAM\n", "p.st"))


def scan(decl: str, body: str) -> Engine:
    e = Engine(program(decl, body))
    e.scan(20)
    return e


# --- QC-02: typed literals and initial values must fit their type -------------------------------

@pytest.mark.parametrize("decl, msg", [
    ("x : BYTE := BYTE#300;", "BYTE#300 is outside BYTE (0..255)"),
    ("x : INT := INT#99999;", "INT#99999 is outside INT (-32768..32767)"),
    ("x : SINT := SINT#-129;", "SINT#-129 is outside SINT (-128..127)"),
])
def test_an_out_of_range_typed_literal_is_a_compile_error(decl, msg):
    with pytest.raises(StParseError, match=re.escape(msg)):
        program(decl)


@pytest.mark.parametrize("decl, msg", [
    ("x : USINT := 300;", r"p.st:2: initial value 300 does not fit x \(USINT 0..255\)"),
    ("x : INT := -40000;", r"initial value -40000 does not fit x \(INT -32768..32767\)"),
    ("t : TON := (PT := T#1S); b : BYTE := 256;", r"initial value 256 does not fit b"),
])
def test_an_out_of_range_initial_value_is_a_compile_error(decl, msg):
    from plctrace.program import ProgramError
    with pytest.raises(ProgramError, match=msg):
        program(decl)


def test_an_out_of_range_fb_member_initial_value_is_a_compile_error():
    from plctrace.program import ProgramError
    src = ("FUNCTION_BLOCK F\nVAR_INPUT n : SINT; END_VAR\nEND_FUNCTION_BLOCK\n"
           "PROGRAM P\nVAR f : F := (n := 200); END_VAR\nEND_PROGRAM\n")
    with pytest.raises(ProgramError, match=r"initial value 200 does not fit n \(SINT -128..127\)"):
        build(parse_text(src, "p.st"))


@pytest.mark.parametrize("typ", ["WSTRING", "DATE", "TOD", "DT"])
def test_every_type_the_parser_knows_builds(typ):
    """The parser accepts these elementary types; the program builder must not reject them."""
    assert program(f"v : {typ};").tags["P.v"].type == typ


# --- QC-03 / QC-04: integer division truncates toward zero, MOD takes the dividend's sign -------

@pytest.mark.parametrize("expr, want", [
    ("-7 / 2", -3), ("7 / -2", -3), ("-7 / -2", 3), ("7 / 2", 3),
    ("-7 MOD 2", -1), ("7 MOD -2", 1), ("-7 MOD -2", -1), ("7 MOD 2", 1),
])
def test_integer_division_and_mod_follow_iec(expr, want):
    e = scan("x : INT;", f"x := {expr};")
    assert not e.faults and e.get("P.x") == want


# --- QC-05: a division by zero faults one statement; the rest of the scan runs ------------------

def test_division_by_zero_skips_only_its_statement():
    e = Engine(program("a : INT := 5; b : INT; c : INT; n : INT;",
                       "a := b / 0;\nc := 42;\nn := n + 1;"))
    for _ in range(3):
        e.scan(20)
    assert e.get("P.a") == 5                         # not written
    assert e.get("P.c") == 42 and e.get("P.n") == 3  # the statements after it ran, every scan
    (f,) = e.faults.values()
    assert (f.file, f.line) == ("p.st", 3) and "division by zero" in f.message and f.count == 3


# --- QC-07: graph keys are unique ----------------------------------------------------------------

@pytest.fixture(scope="module")
def loaded(demo):
    sim = run_scenario(demo, "jam_pe3")
    conn = graph.connect()
    graph.load(conn, demo, sim.engine, "jam_pe3")
    return conn


KEYS = [("Tag", "path"), ("Device", "name"), ("Stmt", "id"), ("Alarm", "code"), ("Zone", "name")]


@pytest.mark.parametrize("label, prop", KEYS)
def test_graph_keys_are_unique_constraints(loaded, label, prop):
    rows = [dict(r) for r in loaded.execute("SHOW CONSTRAINTS", {})]
    assert any(r["type"] == "NODE_PROPERTY_UNIQUENESS" and r["labelsOrTypes"] == [label]
               and r["properties"] == [prop] for r in rows), rows
    (r,) = loaded.execute(f"MATCH (n:{label}) RETURN count(n) AS n, count(DISTINCT n.{prop}) AS d", {})
    assert r["n"] == r["d"] > 0


def test_a_duplicate_key_is_refused(loaded):
    (r,) = loaded.execute("MATCH (t:Tag) RETURN t.path AS p LIMIT 1", {})
    with pytest.raises(Exception, match="uniqueness"):
        loaded.execute("CREATE (:Tag {path: $p})", {"p": r["p"]})


def test_tag_name_is_not_a_key(loaded):
    """Why the constraint is on the path: the same name is used in every FB instance."""
    (r,) = loaded.execute("MATCH (t:Tag {name: 'Fault'}) RETURN count(t) AS n", {})
    assert r["n"] == 5


def test_loading_twice_into_one_store_keeps_the_constraints(demo, tmp_path):
    sim = run_scenario(demo, None)
    db = str(tmp_path / "store")
    for _ in range(2):
        conn = graph.connect(db)
        graph.load(conn, demo, sim.engine, None)
        conn.close()
    conn = graph.connect(db)
    names = {dict(r)["name"] for r in conn.execute("SHOW CONSTRAINTS", {})}
    conn.close()
    assert {"tag_path", "device_name", "stmt_id", "alarm_code", "zone_name"} <= names


def test_a_store_from_before_the_constraints_is_upgraded(demo, tmp_path):
    """Older versions made plain indexes called tag_path and stmt_id: loading again replaces them."""
    db = str(tmp_path / "old")
    conn = graph.connect(db)
    conn.execute("CREATE INDEX tag_path IF NOT EXISTS FOR (t:Tag) ON (t.path)")
    conn.execute("CREATE INDEX stmt_id IF NOT EXISTS FOR (s:Stmt) ON (s.id)")
    graph.load(conn, demo, run_scenario(demo, None).engine, None)
    owners = {dict(r)["name"]: dict(r)["owningConstraint"] for r in conn.execute("SHOW INDEXES", {})}
    conn.close()
    assert owners["tag_path"] == "tag_path" and owners["stmt_id"] == "stmt_id"


# --- scenario pass criteria ----------------------------------------------------------------------

def traced(demo, name):
    sim = run_scenario(demo, name)
    conn = graph.connect()
    graph.load(conn, demo, sim.engine, name)
    return sim, Tracer(conn).why(demo.scenarios[name]["ask"])


def test_s1_flutter_does_not_blame_pe3(demo):
    _, t = traced(demo, "flutter_pe3")
    assert all(c.path != "Line.PE3" for c in t.causes)
    assert "Line.PE3" not in [m.path for m in t.remedies]


def test_s3_safety_still_trips_while_the_scaling_statement_faults(demo):
    """The overflow skips one statement every scan; the e-stop logic in the same scan still works."""
    sim = run_scenario(demo, "load_cell_over_range")
    e = sim.engine
    assert e.faults and e.get("Line.LineRun") is True
    sim.do({"do": "hold", "target": "ES2"})
    sim.run(0.2)
    assert e.get("Line.SafetyOk") is False and e.get("Line.LineRun") is False
    assert e.get("Line.M1Run") is False
    assert any(f.last_t == e.t for f in e.faults.values())      # the overflow is still active


def test_s4_an_estop_latched_15_minutes_ago_is_explained_without_errors(demo):
    """ES2 pressed and released at the start; nobody pressed START. 15 minutes later the events of the
    e-stop are older than the loaded history. The answer must still be coherent."""
    sim = Sim(demo)
    sim.run(1.0)
    sim.start_line()
    sim.run(demo.warmup_s)
    sim.do({"do": "hold", "target": "ES2"})
    sim.run(0.1)
    sim.do({"do": "release", "target": "ES2"})
    sim.run(900)
    conn = graph.connect()
    graph.load(conn, demo, sim.engine, "estop_old")
    (line,) = conn.execute("MATCH (l:Line) RETURN l.history_from AS hf", {})
    assert line["hf"] > 0
    t = Tracer(conn).why("M1Run")
    assert t.target.value is False and t.verdict in ("stopped", "safety", "interlock")
    text = render(t, color=False)
    assert "None" not in text and "null" not in text
    assert "LineRun" in text
    json.dumps(t.to_dict())                          # serialisable: no stray objects


# --- exit criteria: the MCP answers are the tracer's answers -------------------------------------

def mcp_whys(demo_folder, scenarios):
    pytest.importorskip("mcp")
    from mcp import Client

    from plctrace.server import make_server, open_session

    async def run():
        out = {}
        session, owner = open_session(str(demo_folder), None)
        try:
            async with Client(make_server(session, owner)) as c:
                for name, ask in scenarios:
                    await c.call_tool("load_scenario", {"name": name})
                    got = json.loads((await c.call_tool("why", {"name": ask})).content[0].text)
                    want = owner.run(lambda a=ask: session.tracer().why(a).to_dict())
                    out[name] = (got, want)
        finally:
            owner.close(session)
        return out

    return asyncio.run(run())


def test_mcp_why_matches_the_tracer_for_every_scenario(demo):
    todo = [(n, sc["ask"]) for n, sc in demo.scenarios.items() if n != "stale_jam"]   # stale_jam: 15 min run
    results = mcp_whys(DEMO, todo)
    assert set(results) == {n for n, _ in todo}
    for name, (got, want) in results.items():
        want.pop("tree")
        assert {k: got[k] for k in want} == json.loads(json.dumps(want)), name
        assert got["answer"].startswith(want["verdict"].upper()) or want["verdict"] in got["answer"].lower(), name


def test_the_builder_and_the_parser_know_the_same_elementary_types():
    from plctrace.program import ELEMENTARY
    from plctrace.st.parser import _ELEMENTARY
    assert set(_ELEMENTARY) <= ELEMENTARY


def test_the_committed_store_opens_read_only_and_answers():
    """relate-store/jam_pe3 is the store judges inspect: it must open without the simulator and trace."""
    store = Path(__file__).parents[1] / "relate-store" / "jam_pe3"
    conn = graph.connect(str(store), read_only=True)
    try:
        t = Tracer(conn).why("M1Run")
    finally:
        conn.close()
    assert t.verdict == "fault" and t.causes[0].path == "Line.PE3"
