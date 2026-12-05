import asyncio
import json
import sys

import pytest

pytest.importorskip("mcp")

from mcp import Client  # noqa: E402
from mcp.client.stdio import StdioServerParameters  # noqa: E402

from plctrace.server import make_server, open_session, read_only  # noqa: E402


def calls(scenario: str, script):
    """Run `script(call)` against an in-process server; call(name, args) returns (ok, data)."""
    async def main():
        session, owner = open_session(scenario=scenario)
        try:
            async with Client(make_server(session, owner)) as c:
                async def call(name, args=None):
                    r = await c.call_tool(name, args or {})
                    text = r.content[0].text
                    return (not r.is_error), (text if r.is_error else json.loads(text))
                return await script(call)
        finally:
            owner.close(session)
    return asyncio.run(main())


def test_why_and_status_for_a_jam():
    async def script(call):
        ok, st = await call("line_status")
        assert ok and st["scenario"] == "jam_pe3"
        assert [z["running"] for z in st["zones"]] == [False, False, False, True, True]
        assert st["alarms"] == [{"code": "A302", "text": "C3 jam at PE3"}]
        ok, w = await call("why", {"name": "M1"})
        assert ok and w["verdict"] == "fault" and w["causes"][0]["tag"] == "PE3"
        assert "To clear" in w["answer"] and "\033[" not in w["answer"]
        assert [r["tag"] for r in w["remedies"]] == ["PE3", "StartPb"]
        ok, i = await call("inputs_of", {"name": "M1Run"})
        assert ok and i["count"] > 10                # the static answer: every input upstream
    calls("jam_pe3", script)


def test_what_if_runs_on_a_copy():
    async def script(call):
        acts = [{"do": "clear_jam", "target": "PE3"}, {"do": "press", "target": "S1", "at": 1},
                {"do": "press", "target": "S1", "at": 3}]
        ok, wi = await call("what_if", {"actions": acts, "seconds": 8, "ask": "M1"})
        assert ok and all(z["running"] for z in wi["status"]["zones"]) and wi["why"]["verdict"] == "on"
        ok, st = await call("line_status")
        assert not st["zones"][0]["running"]         # the loaded line is unchanged
        ok, wi = await call("what_if", {"actions": acts, "seconds": 8, "keep": True})
        ok, st = await call("line_status")
        assert st["zones"][0]["running"]
    calls("jam_pe3", script)


def test_find_writers_note_and_scenarios():
    async def script(call):
        ok, f = await call("find", {"text": "lid"})
        assert ok and f["notes"][0]["id"] == "pe3-transfer-eye"
        ok, w = await call("writers", {"name": "C3.Fault"})
        assert ok and [x["text"] for x in w["writers"]] == ["Fault := TRUE;", "Fault := TRUE;", "Fault := FALSE;"]
        ok, n = await call("note", {"id": "pe3-transfer-eye"})
        assert ok and "PE3" in n["about"]
        ok, s = await call("load_scenario", {"name": "air_low"})
        assert ok and s["alarms"][0]["code"] == "A011"
        ok, w = await call("why", {"name": "M1Run"})
        assert w["verdict"] == "interlock" and w["causes"][0]["tag"] == "AirOk"
    calls("normal", script)


def test_errors_reach_the_agent():
    async def script(call):
        ok, msg = await call("why", {"name": "nothing"})
        assert not ok and "no tag, device or zone called 'nothing'" in msg
        ok, msg = await call("cypher", {"query": "MATCH (n) DETACH DELETE n"})
        assert not ok and "read queries" in msg
        ok, msg = await call("load_scenario", {"name": "flood"})
        assert not ok and "unknown scenario" in msg
        ok, r = await call("cypher", {"query": "MATCH (d:Device {kind: 'motor'}) RETURN count(d) AS n"})
        assert ok and r["rows"] == [{"n": 5}]
    calls("normal", script)


@pytest.mark.parametrize("q, ok", [
    ("MATCH (n) RETURN n", True),
    ("MATCH (n {text: 'CREATE a note'}) RETURN n", True),
    ("CALL db.index.fulltext.queryNodes('note_text', 'jam') YIELD node RETURN node", True),
    ("MATCH (n) DETACH DELETE n", False),
    ("MATCH (n) SET n.x = 1", False),
    ("merge (n:X)", False),
    ("CALL { CREATE (:X) }", False),
    # a quote inside a comment must not hide a write (review finding)
    ("MATCH (n:Note) // '\nDETACH DELETE n // '\nRETURN 1", False),
    ("MATCH (n:Alarm) /* ' */ SET n.text = 'x' /* ' */ RETURN n", False),
    ("MATCH (n) WHERE n.text = '// not a comment' RETURN n", True),
    ("MATCH (n) CALL (n) { SET n.x = 1 } RETURN n", False),
    ("CALL apoc.create.node(['X'], {})", False),
])
def test_read_only(q, ok):
    assert read_only(q) is ok


def test_stdio_server_starts_and_answers():
    """The way an MCP client runs it: `plctrace mcp` as a subprocess on stdio."""
    async def main():
        params = StdioServerParameters(command=sys.executable,
                                       args=["-m", "plctrace.cli", "mcp", "--scenario", "estop_es2"])
        async with Client(params) as c:
            names = {t.name for t in (await c.list_tools()).tools}
            assert {"why", "line_status", "what_if", "cypher"} <= names
            r = await c.call_tool("why", {"name": "M3"})
            return json.loads(r.content[0].text)
    w = asyncio.run(main())
    assert w["verdict"] == "safety" and w["causes"][0]["tag"] == "Es2Ok"


def test_cypher_rolls_back_and_reports_errors(monkeypatch):
    import plctrace.server as srv
    async def script(call):
        monkeypatch.setattr(srv, "read_only", lambda q: True)      # as if the filter missed a write
        ok, _ = await call("cypher", {"query": "MATCH (n:Note) DETACH DELETE n RETURN 1 AS x"})
        monkeypatch.undo()
        ok, r = await call("cypher", {"query": "MATCH (n:Note) RETURN count(n) AS n"})
        assert ok and r["rows"][0]["n"] > 0                     # rolled back
        ok, msg = await call("cypher", {"query": "MATCH (n RETURN n"})
        assert not ok and "syntax error" in msg               # Relate's own message
        ok, w = await call("why", {"name": "M1"})
        assert ok                                               # the connection still works
    calls("jam_pe3", script)


def test_what_if_checks_its_input():
    async def script(call):
        bad = [
            ({"actions": [{"do": "press", "target": "S1", "at": 1e7}]}, "'at' must be between"),
            ({"actions": [{"do": "press", "target": "S1", "at": "soon"}]}, "'at' must be a number"),
            ({"actions": [{"target": "S1"}]}, "needs a 'do'"),
            ({"actions": [], "seconds": 1e6}, "seconds must be"),
            ({"actions": [{"do": "clear_jam", "target": "PE3"}], "ask": "bogus_zz"}, "no tag, device or zone"),
        ]
        for args, msg in bad:
            ok, text = await call("what_if", args)
            assert not ok and msg in text, (args, text)
        ok, wi = await call("what_if", {"actions": [{"do": "air", "value": "false"}], "seconds": 2, "ask": "M1"})
        assert ok and wi["why"]["causes"][0]["tag"] == "AirOk"   # "false" means False, not a truthy string
    calls("normal", script)
