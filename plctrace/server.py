"""MCP server: an AI agent asks the PLC program why.

    plctrace mcp                        the demo line, simulator on, normal running
    plctrace mcp --scenario jam_pe3     start in a fault scenario
    plctrace mcp --db store/jam_pe3     a stored Relate graph, no simulator

Every answer comes from the Relate graph: the program's statements, the plant wiring,
alarms, maintenance notes and the recorded events, walked with the live values.
"""

from __future__ import annotations

import asyncio
import copy
import functools
import itertools
import json
import math
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import relate

from . import graph
from .sim.run import Demo, Sim, load_demo, play, run_scenario
from .why import Tracer, render

INSTRUCTIONS = """PLC Tracer answers questions about a PLC program (IEC 61131-3 Structured Text) and the
machine it runs, from a Relate graph of the program, its wiring, alarms, notes and recent events.

Start with `line_status` to see what is running and which alarms are active. To explain why
something is off (or on), call `why` with a tag (M1Run, C3.Fault), a device (M1, PE3, ES2) or a
zone (C3): it walks the program with the live values to the physical cause and says what must
change. Give the operator its `answer` text, or a summary of it; it is the result, not a draft.

`what_if` tries actions on a copy of the simulated line (clear a jam, release an e-stop, press
START) and reports what runs afterwards; nothing changes unless keep=true. `find` searches tags,
devices, alarms and maintenance notes. `writers` shows the ST lines that write a tag.
`inputs_of` lists every input a tag depends on, whatever its value (the static answer, for
comparison). `cypher` runs a read-only Cypher query; call `schema` first.

Graph: (Stmt)-[:WRITES]->(Tag), (Tag)-[:READ_BY]->(Stmt), (Tag)-[:FEEDS]->(Tag),
(Device)-[:WIRED_TO {role}]->(Tag), (Device)-[:IN_ZONE]->(Zone), (Zone)-[:FEEDS_INTO]->(Zone),
(Device)-[:FED_BY]->(Device), (Alarm)-[:ON]->(Tag), (Note)-[:ABOUT]->(Device|Zone|Alarm),
(Event)-[:CHANGED]->(Tag), (Event)-[:BY]->(Stmt), (Tag)-[:OF]->(Instance)."""

ACTIONS = """Each action is a dict: {"do": ACTION, "target": NAME, "value": V, "at": SECONDS}.
ACTION is one of: press (a button, e.g. S1 START, S2 STOP), hold / release (an e-stop or guard
door: hold = pressed / open), break_motor / (value false repairs it), jam / clear_jam (a zone or
its eye, e.g. PE3), eye (force an eye: value true blocked, null normal), air (value true/false),
pallet (value true = the palletiser holds for a pallet change, false = ready), start (press START),
set (an analog input's raw counts, e.g. {"do": "set", "target": "LC1", "value": 32767} = over range).
"at" is seconds from now (default 0)."""

# one pass, so a quote inside a comment or // inside a string cannot hide anything
_TOKENS = re.compile(r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"|`[^`]*`|//[^\n]*|/\*.*?(?:\*/|$)", re.S)
_WRITES = re.compile(r"\b(CREATE|MERGE|DELETE|DETACH|SET|REMOVE|DROP|FOREACH|LOAD|INSERT|FINISH)\b"
                     r"|\bCALL\b(?!\s+db\.(?:index\.fulltext\.queryNodes|labels|relationshipTypes|propertyKeys)\b)",
                     re.I)
MAX_ROWS = 200
MAX_BYTES = 1_000_000          # the cypher answer, as JSON: a size cap as well as a row cap
QUERY_TIMEOUT_S = 10


def _strip(m: re.Match) -> str:
    return "''" if m.group(0)[0] in "'\"`" else " "


def read_only(query: str) -> bool:
    """True when a Cypher query has no write clause and calls only read procedures (string
    literals and comments are ignored). The cypher tool also rolls every query back."""
    return not _WRITES.search(_TOKENS.sub(_strip, query))


class Session:
    """The graph the tools read: a simulated scenario in memory, or a stored graph."""

    def __init__(self, demo_folder: str | Path | None = None, scenario: str | None = None, db: str | None = None):
        self.db = db
        self.demo: Demo | None = None
        self.sim: Sim | None = None
        self.scenario = "normal"
        if db:
            if not Path(db).exists():
                raise FileNotFoundError(f"no Relate store at {db}")
            self.conn = graph.connect(db, read_only=True)    # other readers (the CLI, a 2nd client) can open it too
        else:
            from .cli import DEFAULT_DEMO
            self.demo = load_demo(demo_folder or DEFAULT_DEMO)
            self.conn = graph.connect()
            try:
                self.load(scenario or "normal")
            except BaseException:
                self.conn.close()
                raise

    def load(self, scenario: str):
        if self.demo is None:
            raise ValueError("this server reads a stored graph (--db): there is no simulator to load a scenario")
        name = None if scenario in ("", "normal") else scenario
        if name is not None and name not in self.demo.scenarios:
            raise ValueError(f"unknown scenario {scenario!r}; try: normal, {', '.join(self.demo.scenarios)}")
        sim = run_scenario(self.demo, name)
        graph.load(self.conn, self.demo, sim.engine, name)      # one transaction: rolled back on failure
        self.sim, self.scenario = sim, name or "normal"

    def tracer(self) -> Tracer:
        return Tracer(self.conn)

    def close(self):
        self.conn.close()

    def rows(self, query: str, **params) -> list[dict]:
        return [dict(r) for r in self.conn.execute(query, params)]


def status(conn) -> dict:
    """What runs, zone by zone, with the device signals and the active alarms."""
    def q(query):
        return [dict(r) for r in conn.execute(query, {})]
    line = q("MATCH (l:Line) RETURN properties(l) AS l")[0]["l"]
    zones: dict[str, dict] = {}
    for r in q("MATCH (z:Zone) OPTIONAL MATCH (d:Device)-[:IN_ZONE]->(z) "
               "OPTIONAL MATCH (d)-[w:WIRED_TO]->(t:Tag) "
               "RETURN z.name AS z, z.ord AS ord, z.description AS desc, d.name AS d, d.kind AS kind, "
               "w.role AS role, t.value AS v ORDER BY z.ord, d.name"):
        z = zones.setdefault(r["z"], {"zone": r["z"], "description": r["desc"], "devices": {}})
        if r["d"]:
            dev = z["devices"].setdefault(r["d"], {"kind": r["kind"]})
            if r["role"]:
                dev[r["role"]] = r["v"]
    other: dict[str, dict] = {}
    for r in q("MATCH (d:Device) WHERE NOT (d)-[:IN_ZONE]->() OPTIONAL MATCH (d)-[w:WIRED_TO]->(t:Tag) "
               "RETURN d.name AS d, d.kind AS kind, w.role AS role, t.value AS v ORDER BY d.name"):
        dev = other.setdefault(r["d"], {"kind": r["kind"]})
        if r["role"]:
            dev[r["role"]] = r["v"]
    for z in zones.values():
        motors = [d for d in z["devices"].values() if d["kind"] == "motor"]
        z["running"] = bool(motors) and all(m.get("feedback", m.get("run")) for m in motors)
    return {"line": line.get("name"), "scenario": line.get("scenario") or "normal", "t_s": line["t"] / 1000,
            "zones": list(zones.values()), "devices": other,
            "alarms": q("MATCH (a:Alarm {active: true}) RETURN a.code AS code, a.text AS text ORDER BY a.code"),
            "runtime_errors": line.get("faults") or []}


class Owner:
    """One thread that owns the Relate connection: Relate connections are thread-affine, and
    the MCP SDK would run plain functions on any worker thread."""

    def __init__(self):
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="relate")

    def run(self, fn, *args, **kw):
        return self.pool.submit(fn, *args, **kw).result()

    async def arun(self, fn, *args, **kw):
        return await asyncio.wrap_future(self.pool.submit(fn, *args, **kw))

    def close(self, session: Session):
        """Close the connection on its own thread (a connection collected at exit panics in Relate)."""
        self.run(session.close)
        self.pool.shutdown()


def open_session(demo: str | Path | None = None, scenario: str | None = None,
                 db: str | None = None) -> tuple[Session, Owner]:
    owner = Owner()
    return owner.run(Session, demo, scenario, db), owner


_BOOL = {"true": True, "false": False, "1": True, "0": False, "on": True, "off": False}


def check_action(a: Any, seconds: float) -> dict:
    """One what_if action, checked: a known 'do', a finite 'at' inside the run, a real boolean."""
    if not isinstance(a, dict) or not isinstance(a.get("do"), str):
        raise ValueError(f"each action needs a 'do': {a!r}")
    a = dict(a)
    try:
        at = float(a.get("at") or 0)
    except (TypeError, ValueError):
        raise ValueError(f"'at' must be a number of seconds: {a!r}") from None
    if not math.isfinite(at) or not 0 <= at <= seconds:
        raise ValueError(f"'at' must be between 0 and seconds ({seconds}): {a!r}")
    a["at"] = at
    v = a.get("value")
    if isinstance(v, str) and v.strip().lower() in _BOOL:
        a["value"] = _BOOL[v.strip().lower()]
    return a


def make_server(session: Session, owner: Owner):
    from mcp.server.mcpserver import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError

    mcp_server = MCPServer("plc-tracer", instructions=INSTRUCTIONS)
    S = session

    class _Tools:
        """server.tool(), but the function runs on the connection's thread."""
        @staticmethod
        def tool(**kw):
            def deco(fn):
                @functools.wraps(fn)
                async def wrapper(*args, **kwargs):
                    try:
                        return await owner.arun(fn, *args, **kwargs)
                    except (ValueError, KeyError, TypeError) as e:   # a bad name or argument: say why
                        raise ToolError(str(e.args[0]) if e.args else str(e)) from None
                return mcp_server.tool(**kw)(wrapper)
            return deco
    server = _Tools

    def tracer_why(t: Tracer, name: str) -> dict:
        try:
            tr = t.why(name)
        except KeyError as e:
            raise ValueError(str(e.args[0])) from None
        d = tr.to_dict()
        d.pop("tree")
        return {"answer": render(tr), **d}

    @server.tool()
    def list_scenarios() -> dict:
        """The simulated fault scenarios of the demo line, and the one loaded now."""
        if S.demo is None:
            return {"loaded": "stored graph", "scenarios": []}
        return {"loaded": S.scenario, "scenarios": [{"name": "normal", "title": "Normal running", "ask": ""}] + [
            {"name": n, "title": sc.get("title", ""), "ask": sc.get("ask", "")} for n, sc in S.demo.scenarios.items()]}

    @server.tool()
    def load_scenario(name: str) -> dict:
        """Simulate a scenario (start the line, warm up, inject the fault) and load it into the graph.
        Returns the line status afterwards. 'normal' is the line running without a fault."""
        S.load(name)
        return status(S.conn)

    @server.tool()
    def line_status() -> dict:
        """Zone by zone: the motors (run output, feedback), photo-eyes and other devices with their
        signal values, which zones are running, and the active alarms."""
        return status(S.conn)

    @server.tool()
    def why(name: str, tree: bool = False) -> dict:
        """Explain why a tag, device or zone has its value: M1Run, C3.Fault, M1 (its run output),
        PE3, C3 (its motor). Walks the program with the live values and the recorded events to the
        physical cause, and says what must change. `answer` is the text to give the operator;
        `causes`, `remedies`, `chain` and `alarms` are the same as data. tree=true adds the full trace."""
        out = tracer_why(S.tracer(), name)
        if tree:
            out["tree"] = S.tracer().why(name).target.to_dict()
        return out

    @server.tool()
    def find(text: str) -> dict:
        """Search tags (name, comment, address), devices (name, kind, location), alarms and the
        maintenance notes (full text) for `text`."""
        s = text.strip().lower()
        out: dict[str, Any] = {
            "tags": S.rows("MATCH (t:Tag) WHERE toLower(t.path) CONTAINS $s OR toLower(coalesce(t.comment, '')) "
                           "CONTAINS $s OR toLower(coalesce(t.addr, '')) CONTAINS $s "
                           "RETURN t.path AS tag, t.value AS value, t.io AS io, t.addr AS addr, t.comment AS comment "
                           "ORDER BY t.path LIMIT 30", s=s),
            "devices": S.rows("MATCH (d:Device) WHERE toLower(d.name) CONTAINS $s OR toLower(d.kind) CONTAINS $s "
                              "OR toLower(coalesce(d.location, '')) CONTAINS $s "
                              "RETURN d.name AS device, d.kind AS kind, d.location AS location, d.zone AS zone "
                              "ORDER BY d.name", s=s),
            "alarms": S.rows("MATCH (a:Alarm) WHERE toLower(a.code) CONTAINS $s OR toLower(a.text) CONTAINS $s "
                             "RETURN a.code AS code, a.text AS text, a.active AS active ORDER BY a.code", s=s),
        }
        try:
            out["notes"] = S.rows("CALL db.index.fulltext.queryNodes('note_text', $q) YIELD node, score "
                                  "RETURN node.id AS id, node.title AS title, score ORDER BY score DESC LIMIT 5",
                                  q=text)
        except Exception:                       # a query the full-text parser refuses: fall back to CONTAINS
            out["notes"] = S.rows("MATCH (n:Note) WHERE toLower(n.text) CONTAINS $s OR toLower(n.title) CONTAINS $s "
                                  "RETURN n.id AS id, n.title AS title LIMIT 5", s=s)
        return out

    @server.tool()
    def note(id: str) -> dict:
        """The full text of a maintenance note (ids come from `find` and `why`), and what it is about."""
        r = S.rows("MATCH (n:Note {id: $id}) OPTIONAL MATCH (n)-[:ABOUT]->(x) "
                   "RETURN n.title AS title, n.text AS text, collect(coalesce(x.name, x.code)) AS about", id=id)
        if not r or r[0]["title"] is None:
            raise ValueError(f"no note {id!r}")
        return r[0]

    @server.tool()
    def writers(name: str) -> dict:
        """The Structured Text statements that write a tag: file, line, source text, the expression,
        the condition it runs under, and when it last ran."""
        path = S.tracer().resolve(name)
        if path is None:
            raise ValueError(f"no tag, device or zone called {name!r}")
        return {"tag": path, "writers": S.rows(
            "MATCH (s:Stmt)-[:WRITES]->(:Tag {path: $p}) RETURN s.id AS id, s.kind AS kind, s.file AS file, "
            "s.line AS line, s.text AS text, s.expr_st AS expr, s.guard_st AS runs_if, s.last_t AS last_run_ms, "
            "s.last_value AS last_value ORDER BY s.seq", p=path)}

    @server.tool()
    def inputs_of(name: str) -> dict:
        """Every physical input the tag depends on through the program, with its value and device,
        whatever its value: the static answer a plain dependency query gives. `why` picks the ones
        that matter now."""
        path = S.tracer().resolve(name)
        if path is None:
            raise ValueError(f"no tag, device or zone called {name!r}")
        rows = S.rows("MATCH (i:Tag)-[:FEEDS*1..40]->(:Tag {path: $p}) WHERE i.io IN ['DI', 'AI'] "
                      "WITH DISTINCT i OPTIONAL MATCH (d:Device)-[:WIRED_TO]->(i) "
                      "RETURN i.path AS tag, i.addr AS addr, i.value AS value, d.name AS device, d.kind AS kind "
                      "ORDER BY i.addr", p=path)
        return {"tag": path, "count": len(rows), "inputs": rows}

    @server.tool(description="Try actions on a copy of the simulated line, run it for `seconds`, and report the "
                             "line status afterwards, plus `why` for `ask` if given. The loaded line does not "
                             "change unless keep=true. " + ACTIONS)
    def what_if(actions: list[dict], seconds: float = 5.0, ask: str = "", keep: bool = False) -> dict:
        if S.sim is None or S.demo is None:
            raise ValueError("this server reads a stored graph (--db): there is no simulator")
        if not 0 < seconds <= 120:
            raise ValueError("seconds must be between 0 and 120")
        if len(actions) > 50:
            raise ValueError("at most 50 actions")
        actions = [check_action(a, seconds) for a in actions]
        if ask and S.tracer().resolve(ask) is None:
            raise ValueError(f"no tag, device or zone called {ask!r}")
        demo = S.demo
        memo = {id(demo): demo, id(demo.program): demo.program, id(demo.plant): demo.plant}
        sim = copy.deepcopy(S.sim, memo)
        play(sim, actions, seconds)
        conn = graph.connect()
        kept = False
        try:
            graph.load(conn, demo, sim.engine, f"{_base(S.scenario)} + what_if")
            out: dict[str, Any] = {"status": status(conn)}
            if ask:
                out["why"] = tracer_why(Tracer(conn), ask)
            if keep:
                old = S.conn
                S.sim, S.conn, S.scenario = sim, conn, f"{_base(S.scenario)} + what_if"
                kept = True
                old.close()
            return out
        finally:
            if not kept:
                conn.close()

    @server.tool()
    def schema() -> dict:
        """Node labels with their properties and counts, and relationship types, for writing Cypher."""
        labels = {}
        for r in S.rows("MATCH (n) UNWIND labels(n) AS l WITH l, n LIMIT 100000 "
                        "RETURN l, count(*) AS c, collect(keys(n))[0] AS keys"):
            labels[r["l"]] = {"count": r["c"], "properties": r["keys"]}
        rels = {r["t"]: r["c"] for r in S.rows("MATCH ()-[r]->() RETURN type(r) AS t, count(*) AS c")}
        return {"labels": labels, "relationships": rels, "model": INSTRUCTIONS.split("Graph: ", 1)[1]}

    @server.tool()
    def cypher(query: str, params: dict | None = None) -> dict:
        """Run a read-only Cypher query on the graph (no CREATE, MERGE, SET, DELETE, ...). At most
        200 rows. Example: MATCH (d:Device)-[:WIRED_TO]->(t:Tag {io: 'DI'}) RETURN d.name, t.value"""
        if not read_only(query):
            raise ValueError("only read queries are allowed here")
        conn = S.conn
        conn.autocommit, conn.statement_timeout = False, QUERY_TIMEOUT_S
        try:                                    # rolled back whatever it is, so nothing can stick
            rows = [{k: _plain(v) for k, v in dict(r).items()}
                    for r in itertools.islice(conn.execute(query, params or {}), MAX_ROWS + 1)]
        except relate.Error as e:
            raise ValueError(str(e)) from None
        finally:
            conn.rollback()
            conn.autocommit, conn.statement_timeout = True, None
        truncated, rows = len(rows) > MAX_ROWS, rows[:MAX_ROWS]
        while len(rows) > 1 and len(json.dumps(rows, default=str)) > MAX_BYTES:   # one huge value is bounded too
            rows, truncated = rows[:len(rows) // 2], True
        if rows and len(json.dumps(rows, default=str)) > MAX_BYTES:
            raise ValueError(f"the result is larger than {MAX_BYTES // 1_000_000} MB; return less")
        return {"rows": rows, "truncated": truncated}

    return mcp_server


def _base(scenario: str) -> str:
    """The scenario a chain of kept what_ifs started from (so the name does not grow)."""
    return scenario.split(" + what_if")[0]


def _plain(v):
    """A cypher value as strict JSON: nodes, relationships and paths with their properties,
    NaN and infinity as null (json.dumps would write NaN, which JSON parsers refuse)."""
    if isinstance(v, float):
        return v if math.isfinite(v) else None
    if isinstance(v, relate.Node):
        return {"id": v.id, "labels": list(v.labels), "properties": _plain(dict(v.properties))}
    if isinstance(v, relate.Relationship):
        return {"id": v.id, "type": v.type, "start": v.start, "end": v.end,
                "properties": _plain(dict(v.properties))}
    if isinstance(v, relate.Path):
        return {"nodes": [_plain(n) for n in v.nodes], "relationships": [_plain(r) for r in v.relationships]}
    if isinstance(v, dict):
        return {k: _plain(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_plain(x) for x in v]
    return v


def main(demo: str | None = None, scenario: str | None = None, db: str | None = None):
    try:
        import mcp  # noqa: F401
    except ImportError:
        raise SystemExit("the MCP server needs the mcp package: pip install 'plc-tracer[mcp]'") from None
    session, owner = open_session(demo, scenario, db)
    try:
        make_server(session, owner).run("stdio")
    finally:
        owner.close(session)
