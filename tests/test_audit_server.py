"""Audit D: MCP server, stored graphs and the cypher tool. Each test asserts the correct behaviour."""
import asyncio
import json
from pathlib import Path

import pytest
from plctrace.cli import main as cli_main
from plctrace.server import make_server, open_session

DEMO = Path(__file__).parents[1] / "demo" / "line"


def _calls(script, **kw):
    from mcp import Client
    async def run():
        session, owner = open_session(**kw)
        try:
            async with Client(make_server(session, owner)) as c:
                async def call(name, args=None):
                    r = await c.call_tool(name, args or {})
                    return (not r.is_error), r.content[0].text
                return await script(call, session)
        finally:
            owner.close(session)
    return asyncio.run(run())


@pytest.fixture
def store(tmp_path):
    p = tmp_path / "store"
    cli_main(["--demo", str(DEMO), "load", "--scenario", "jam_pe3", "--db", str(p)])
    return p


# D-2: a read-only use of a stored graph takes the exclusive writer lock
def test_d2_mcp_db_session_does_not_lock_out_readers(store, capsys):
    session, owner = open_session(db=str(store))
    try:
        cli_main(["why", "M1", "--db", str(store), "--no-color"])     # README: query a stored graph
        assert "Why is M1Run FALSE?" in capsys.readouterr().out
    finally:
        owner.close(session)


def test_d2_read_command_does_not_create_a_store_in_an_existing_dir(tmp_path):
    d = tmp_path / "notastore"
    d.mkdir()
    with pytest.raises(SystemExit):              # a clean "no Relate store" message, nothing written
        cli_main(["why", "M1", "--db", str(d)])
    assert list(d.iterdir()) == []


# D-5: the cypher tool's text is not valid JSON for NaN / Infinity, and nodes come back as strings
def test_d5_cypher_text_is_strict_json():
    async def script(call, s):
        ok, text = await call("cypher", {"query": "RETURN 0.0/0.0 AS nan, 1.0/0.0 AS inf"})
        assert ok
        json.loads(text, parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c)))
    _calls(script, scenario="normal")


# (HEAD only, fixed by the bug hunt): a non-boolean eye value gets an internal Python error, not a validation message
def test_what_if_eye_value_is_validated():
    async def script(call, s):
        ok, text = await call("what_if", {"actions": [{"do": "eye", "target": "PE3", "value": "maybe"}]})
        assert not ok
        assert "unsupported operand" not in text, text
    _calls(script, scenario="jam_pe3")


# D-7: keep=true grows the scenario name without bound
def test_d7_keep_does_not_grow_scenario_name():
    async def script(call, s):
        for _ in range(3):
            ok, _t = await call("what_if", {"actions": [], "seconds": 1, "keep": True})
            assert ok
        ok, st = await call("line_status")
        assert json.loads(st)["scenario"].count("what_if") <= 1, json.loads(st)["scenario"]
    _calls(script, scenario="jam_pe3")


def test_d5_cypher_returns_node_properties_not_a_repr():
    async def script(call, s):
        ok, text = await call("cypher", {"query": "MATCH (d:Device {name: 'M1'}) RETURN d LIMIT 1"})
        assert ok
        d = json.loads(text)["rows"][0]["d"]
        assert d["properties"]["name"] == "M1" and "Device" in d["labels"]
    _calls(script, scenario="normal")


# D-4: the row cap did not bound the size of the answer
def test_d4_cypher_answer_is_bounded_in_size():
    async def script(call, s):
        query = "UNWIND range(1, 150) AS i RETURN i, reduce(s = 'x', j IN range(1, 14) | s + s) AS s"
        ok, text = await call("cypher", {"query": query})
        assert ok
        assert len(text) < 2_000_000 and json.loads(text)["truncated"] is True
        ok, text = await call("cypher", {"query": "RETURN reduce(s = 'x', i IN range(1, 22) | s + s) AS s"})
        assert not ok and "larger than" in text
    _calls(script, scenario="normal")


# D-10: a note whose front matter is not a mapping (a list, a bare string, `about: 5`) crashed
# with AttributeError / TypeError instead of a clean "bad note" error naming the file
BAD_FRONT_MATTER = ["---\n- M1\n- M2\n---\nbody", "---\njust text\n---\nbody", "---\nabout: 5\n---\nbody"]


@pytest.mark.parametrize("text", BAD_FRONT_MATTER)
def test_d10_bad_note_front_matter_is_a_clean_error(text):
    from plctrace.graph import parse_note
    with pytest.raises(ValueError, match="bad.md"):
        parse_note("bad.md", text)


def test_d10_cli_reports_a_bad_note_without_a_traceback(tmp_path):
    import shutil
    demo = tmp_path / "line"
    shutil.copytree(Path(__file__).parents[1] / "demo" / "line", demo)
    (demo / "notes" / "bad.md").write_text(BAD_FRONT_MATTER[0], encoding="utf-8")
    with pytest.raises(SystemExit) as e:
        cli_main(["--demo", str(demo), "why", "M1Run", "-s", "normal"])
    assert "bad.md" in str(e.value.code)
