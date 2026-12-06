"""Load a program, its plant and a simulator state into a Relate graph.

Node labels: Line, Pou, Instance, Tag, Stmt, Zone, Device, Alarm, Note, Event.
Relationships:

    (Instance)-[:OF_TYPE]->(Pou)          (Instance)-[:PART_OF]->(Instance)
    (Tag)-[:OF]->(Instance)
    (Stmt)-[:WRITES]->(Tag)               (Tag)-[:READ_BY {role, neg}]->(Stmt)
    (Tag)-[:FEEDS]->(Tag)                 derived: a tag read by a statement that writes the other
    (Device)-[:WIRED_TO {role}]->(Tag)    (Device)-[:IN_ZONE]->(Zone)
    (Zone)-[:FEEDS_INTO]->(Zone|Device)   (Device)-[:FED_BY]->(Device)
    (Alarm)-[:ON]->(Tag)                  (Note)-[:ABOUT]->(Device|Zone|Alarm)
    (Event)-[:CHANGED]->(Tag)             (Event)-[:BY]->(Stmt)

Expressions are stored as JSON strings (`expr`, `guard`) and as readable ST (`expr_st`,
`guard_st`). Values are stored on Tag.value; the last run of each statement on Stmt.
"""

from __future__ import annotations

import json
import re
from typing import Any

import relate

from . import expr as X
from .sim.engine import FIELD, Engine
from .sim.run import Demo

_FRONT = re.compile(r"^---\s*\n(.*?)\n---\s*\n(.*)$", re.S)


def jdump(v: Any) -> str:
    return json.dumps(v, separators=(",", ":"))


def jload_expr(s: str | None):
    if not s:
        return None

    def tup(x):
        return tuple(tup(i) for i in x) if isinstance(x, list) else x
    return tup(json.loads(s))


def parse_note(name: str, text: str) -> dict:
    m = _FRONT.match(text)
    meta: dict = {}
    body = text
    if m:
        import yaml
        meta, body = yaml.safe_load(m.group(1)) or {}, m.group(2)
        if not isinstance(meta, dict):
            raise ValueError(f"note {name}: the front matter must be 'key: value' lines, got {type(meta).__name__}")
    about = meta.get("about") or []
    if isinstance(about, str):
        about = [about]
    if not isinstance(about, list):
        raise ValueError(f"note {name}: 'about' must be a name or a list of names, got {about!r}")
    return {"id": name.rsplit(".", 1)[0], "title": meta.get("title", name), "about": [str(a) for a in about],
            "text": body.strip(), "file": name}


# the key of each node label: a unique constraint (it also indexes the property). A tag's key is its full
# path: its name repeats in every FB instance (each zone has a Fault).
KEYS = {"tag_path": ("Tag", "path"), "device_name": ("Device", "name"), "stmt_id": ("Stmt", "id"),
        "alarm_code": ("Alarm", "code"), "zone_name": ("Zone", "name")}


def _keys(conn):
    have = {r["name"]: r for r in conn.execute("SHOW INDEXES", {})}
    for name, (label, prop) in KEYS.items():
        if name in have and not have[name]["owningConstraint"]:
            conn.execute(f"DROP INDEX {name}")      # a store written before the keys were constraints
        conn.execute(f"CREATE CONSTRAINT {name} IF NOT EXISTS FOR (n:{label}) REQUIRE n.{prop} IS UNIQUE")


def connect(path: str = ":memory:", read_only: bool = False):
    """Open a graph. A store opened read-only takes no writer lock (other readers can open it too),
    refuses writes in the engine itself, and is never created when it is missing."""
    if read_only:
        try:
            return relate.connect(path, read_only=True)
        except relate.Error as e:
            raise StoreError(f"{path} is not a Relate store ({e}); create it with `plctrace load --db {path}`") from None
    return relate.connect(path)


class StoreError(ValueError):
    """A --db path that cannot be opened as a stored graph."""


def _batch(conn, query: str, rows: list, size: int = 2000):
    for i in range(0, len(rows), size):
        conn.execute(query, {"rows": rows[i:i + size]})


def load(conn, demo: Demo, engine: Engine | None = None, scenario: str | None = None,
         events_window_ms: int = 600_000) -> dict:
    """Replace the graph's contents with `demo` (and the engine's state, if given)."""
    p, plant = demo.program, demo.plant
    values = engine.v if engine else p.initial_values()
    now = engine.t if engine else 0
    seq = {w.id: i for i, w in enumerate(p.writes)}
    evs = [e for e in engine.events if e.t >= now - events_window_ms] if engine else []
    # events before this time are not in the graph: a value held since then cannot be explained
    history_from = (now - events_window_ms if engine and (engine.dropped or len(evs) < len(engine.events))
                    else 0)
    if engine and engine.dropped:
        # the engine trimmed its own log: nothing before its oldest kept event is known
        history_from = max(history_from, engine.events[0].t if engine.events else now)

    conn.autocommit = False
    try:
        conn.execute("MATCH (n) DETACH DELETE n")
        _keys(conn)
        faults = list(engine.faults.values()) if engine else []
        conn.execute("CREATE (:Line {name: $name, program: $prog, scenario: $sc, t: $t, title: $title, "
                     "history_from: $hf, faults: $faults, fault_stmts: $fstmts, fault_active: $fact})",
                     {"name": plant.line, "prog": ",".join(p.programs), "sc": scenario or "", "t": now,
                      "hf": max(history_from, 0),
                      "faults": [f.text(now) for f in faults], "fstmts": [f.stmt for f in faults],
                      "fact": [f.last_t == now for f in faults],
                      "title": (demo.scenarios.get(scenario or "", {}) or {}).get("title", "")})

        # program structure
        _batch(conn, "UNWIND $rows AS r CREATE (:Pou {name: r.name, kind: r.kind, file: r.file, line: r.line})",
               [{"name": u.name, "kind": u.kind, "file": u.file, "line": u.line} for u in p.source.pous.values()])
        _batch(conn, "UNWIND $rows AS r CREATE (:Instance {path: r.path, short: r.short, type: r.type, "
                     "builtin: r.builtin, comment: r.comment})",
               [{"path": i.path, "short": p.short(i.path), "type": i.type, "builtin": i.builtin,
                 "comment": i.comment} for i in p.instances.values()])
        _batch(conn, "UNWIND $rows AS r MATCH (i:Instance {path: r.path}), (u:Pou {name: r.type}) "
                     "CREATE (i)-[:OF_TYPE]->(u)",
               [{"path": i.path, "type": i.type} for i in p.instances.values() if not i.builtin])
        _batch(conn, "UNWIND $rows AS r MATCH (i:Instance {path: r.path}), (o:Instance {path: r.parent}) "
                     "CREATE (i)-[:PART_OF]->(o)",
               [{"path": i.path, "parent": i.parent} for i in p.instances.values() if i.parent])
        _batch(conn, "UNWIND $rows AS r CREATE (:Tag {path: r.path, short: r.short, name: r.name, type: r.type, "
                     "io: r.io, addr: r.addr, comment: r.comment, owner: r.owner, pou: r.pou, value: r.value, "
                     "file: r.file, line: r.line, role: r.role})",
               [{"path": t.path, "short": p.short(t.path), "name": t.name, "type": t.type, "io": t.io,
                 "addr": t.addr or "", "comment": t.comment, "owner": t.owner, "pou": t.pou,
                 "value": values[t.path], "file": t.file, "line": t.line, "role": plant.role(p.short(t.path))}
                for t in p.tags.values()])
        _batch(conn, "UNWIND $rows AS r MATCH (t:Tag {path: r.path}), (i:Instance {path: r.owner}) "
                     "CREATE (t)-[:OF]->(i)",
               [{"path": t.path, "owner": t.owner} for t in p.tags.values() if t.owner in p.instances])

        # statements
        stmts = []
        for w in p.writes:
            last = engine.last.get(w.id) if engine else None
            stmts.append({
                "id": w.id, "seq": seq[w.id], "tag": w.tag, "kind": w.kind, "inst": w.inst, "pou": w.pou,
                "file": w.file, "line": w.line, "end_line": w.end_line, "text": w.text,
                "expr": jdump(w.expr), "guard": jdump(w.guard) if w.guard else "",
                "expr_st": X.to_st(w.expr, p.short), "guard_st": X.to_st(w.guard, p.short) if w.guard else "",
                "fb": w.fb or "", "pin": w.pin or "",
                "cond": jdump(w.cond) if w.cond else "", "cond_st": X.to_st(w.cond, p.short) if w.cond else "",
                "last_t": last.t if last else -1, "last_value": jdump(last.value) if last else "",
                "last_reads": jdump(last.reads) if last else "",
            })
        _batch(conn, "UNWIND $rows AS r CREATE (s:Stmt) SET s = r", stmts)
        _batch(conn, "UNWIND $rows AS r MATCH (s:Stmt {id: r.id}), (t:Tag {path: r.tag}) CREATE (s)-[:WRITES]->(t)",
               [{"id": w.id, "tag": w.tag} for w in p.writes])
        reads, feeds = [], set()
        for w in p.writes:
            roles: dict[tuple[str, str], bool] = {}
            for path, neg in X.negated_refs(w.expr):
                roles.setdefault((path, "value"), neg)
            if w.guard:
                for path, neg in X.negated_refs(w.guard):
                    roles.setdefault((path, "guard"), neg)
            for (path, role), neg in roles.items():
                reads.append({"tag": path, "id": w.id, "role": role, "neg": neg})
                if path != w.tag:
                    feeds.add((path, w.tag))
        _batch(conn, "UNWIND $rows AS r MATCH (t:Tag {path: r.tag}), (s:Stmt {id: r.id}) "
                     "CREATE (t)-[:READ_BY {role: r.role, neg: r.neg}]->(s)", reads)
        _batch(conn, "UNWIND $rows AS r MATCH (a:Tag {path: r[0]}), (b:Tag {path: r[1]}) CREATE (a)-[:FEEDS]->(b)",
               [list(f) for f in sorted(feeds)])

        # plant
        _batch(conn, "UNWIND $rows AS r CREATE (:Zone {name: r.name, description: r.description, ord: r.ord, "
                     "length_m: r.length_m})",
               [{"name": z.name, "description": z.description, "ord": i, "length_m": z.length_m}
                for i, z in enumerate(plant.zones)])
        _batch(conn, "UNWIND $rows AS r CREATE (:Device {name: r.name, kind: r.kind, location: r.location, "
                     "zone: r.zone, normally_closed: r.nc})",
               [{"name": d.name, "kind": d.kind, "location": d.location, "zone": d.zone or "",
                 "nc": d.normally_closed} for d in plant.devices.values()])
        _batch(conn, "UNWIND $rows AS r MATCH (d:Device {name: r.d}), (t:Tag {path: r.t}) "
                     "CREATE (d)-[:WIRED_TO {role: r.role}]->(t)",
               [{"d": d.name, "t": path, "role": role} for d in plant.devices.values()
                for role, path in d.signals.items()])
        _batch(conn, "UNWIND $rows AS r MATCH (d:Device {name: r.d}), (z:Zone {name: r.z}) CREATE (d)-[:IN_ZONE]->(z)",
               [{"d": d.name, "z": d.zone} for d in plant.devices.values() if d.zone])
        _batch(conn, "UNWIND $rows AS r MATCH (a:Zone {name: r[0]}), (b:Zone {name: r[1]}) CREATE (a)-[:FEEDS_INTO]->(b)",
               [[a.name, b.name] for a, b in zip(plant.zones, plant.zones[1:])])
        if plant.downstream and plant.zones:
            conn.execute("MATCH (a:Zone {name: $z}), (d:Device {name: $d}) CREATE (a)-[:FEEDS_INTO]->(d)",
                         {"z": plant.zones[-1].name, "d": plant.downstream.name})
        _batch(conn, "UNWIND $rows AS r MATCH (a:Device {name: r[0]}), (b:Device {name: r[1]}) CREATE (a)-[:FED_BY]->(b)",
               [[d.name, f] for d in plant.devices.values() for f in d.fed_by])
        _batch(conn, "UNWIND $rows AS r MATCH (t:Tag {path: r.tag}) CREATE (a:Alarm {code: r.code, text: r.text, "
                     "value: r.value, active: r.active})-[:ON]->(t)",
               [{"code": a.code, "text": a.text, "tag": a.tag, "value": a.value,
                 "active": values[a.tag] == a.value} for a in plant.alarms])

        # notes
        notes = [parse_note(n, t) for n, t in demo.notes.items()]
        _batch(conn, "UNWIND $rows AS r CREATE (:Note {id: r.id, title: r.title, text: r.text, file: r.file})", notes)
        # names are matched as ST names are: case-insensitively (a note `about: [pe3]` is about PE3)
        canon = {k.lower(): k for k in [*plant.devices, *(z.name for z in plant.zones), *(a.code for a in plant.alarms)]}
        about = [{"n": n["id"], "x": canon.get(a.lower(), a)} for n in notes for a in n["about"]]
        _batch(conn, "UNWIND $rows AS r MATCH (n:Note {id: r.n}) "
                     "OPTIONAL MATCH (d:Device {name: r.x}) OPTIONAL MATCH (z:Zone {name: r.x}) "
                     "OPTIONAL MATCH (a:Alarm {code: r.x}) "
                     "FOREACH (x IN [v IN [d, z, a] WHERE v IS NOT NULL] | CREATE (n)-[:ABOUT]->(x))", about)
        conn.execute("CREATE FULLTEXT INDEX note_text IF NOT EXISTS FOR (n:Note) ON EACH [n.title, n.text]")

        # history
        if evs:
            rows = [{"i": e.i, "t": e.t, "tag": e.tag, "old": e.old, "new": e.new, "by": e.by,
                     "reads": jdump(e.reads)} for e in evs]
            _batch(conn, "UNWIND $rows AS r MATCH (t:Tag {path: r.tag}) CREATE (e:Event {i: r.i, t: r.t, old: r.old, "
                         "new: r.new, by: r.by, reads: r.reads})-[:CHANGED]->(t)", [r for r in rows if r["by"] == FIELD])
            _batch(conn, "UNWIND $rows AS r MATCH (t:Tag {path: r.tag}), (s:Stmt {id: r.by}) "
                         "CREATE (e:Event {i: r.i, t: r.t, old: r.old, new: r.new, by: r.by, reads: r.reads})"
                         "-[:CHANGED]->(t), (e)-[:BY]->(s)", [r for r in rows if r["by"] != FIELD])
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.autocommit = True
    return counts(conn)


def counts(conn) -> dict:
    nodes = {r["l"]: r["c"] for r in conn.execute("MATCH (n) UNWIND labels(n) AS l RETURN l, count(*) AS c")}
    rels = {r["t"]: r["c"] for r in conn.execute("MATCH ()-[r]->() RETURN type(r) AS t, count(*) AS c")}
    return {"nodes": nodes, "relationships": rels}
