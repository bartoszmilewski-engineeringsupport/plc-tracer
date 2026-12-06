"""Export the demo for the browser view (web/): one JSON per scenario.

Each file holds the scenario's Relate graph (nodes by label, relationships by type, loaded
into Relate WASM in the browser with UNWIND) and the `why` traces of every device and zone,
made here by the Python tracer. The page runs its own graph queries on Relate WASM.

    plctrace web --out web/data
"""

from __future__ import annotations

import html
import json
import re
from pathlib import Path

from . import graph
from .sim.run import Demo, run_scenario
from .why import Node, Tracer, render

# big or internal properties the browser does not need
DROP = {"Stmt": {"expr", "guard", "cond", "last_reads"}, "Event": {"reads"}}
ANSI = re.compile(r"\033\[([\d;]*)m")


def ansi_html(text: str) -> str:
    """The coloured terminal text as HTML spans (classes a1, a2, a31 ...), escaped."""
    out: list[str] = []
    classes: list[str] = []
    pos = 0
    open_span = False
    for m in ANSI.finditer(text):
        out.append(html.escape(text[pos:m.start()]))
        pos = m.end()
        if open_span:
            out.append("</span>")
            open_span = False
        codes = [c for c in m.group(1).split(";") if c]
        if not codes or codes == ["0"]:
            classes = []
        else:
            classes = classes + [c for c in codes if c not in classes]
        if classes:
            out.append('<span class="' + " ".join(f"a{c}" for c in classes) + '">')
            open_span = True
    out.append(html.escape(text[pos:]))
    if open_span:
        out.append("</span>")
    return "".join(out)


def dump(conn) -> dict:
    """The graph as {nodes: {Label: [props + _id]}, rels: [{type, from, to, rows: [[s, e, props]]}]}."""
    nodes: dict[str, list] = {}
    label_of: dict[int, str] = {}
    for r in conn.execute("MATCH (n) RETURN id(n) AS id, labels(n)[0] AS l, properties(n) AS p ORDER BY id", {}):
        drop = DROP.get(r["l"], ())
        p = {k: v for k, v in r["p"].items() if k not in drop and v is not None}
        p["_id"] = r["id"]
        nodes.setdefault(r["l"], []).append(p)
        label_of[r["id"]] = r["l"]
    groups: dict[tuple, list] = {}
    for r in conn.execute("MATCH (a)-[x]->(b) RETURN id(a) AS s, type(x) AS t, properties(x) AS p, id(b) AS e", {}):
        key = (r["t"], label_of[r["s"]], label_of[r["e"]])
        groups.setdefault(key, []).append([r["s"], r["e"], {k: v for k, v in r["p"].items() if v is not None}])
    rels = [{"type": t, "from": a, "to": b, "rows": rows} for (t, a, b), rows in sorted(groups.items())]
    return {"nodes": nodes, "rels": rels}


def slim(n: Node) -> dict:
    """A trace node with what the page shows (the full tree repeats note texts)."""
    d = {"path": n.path, "short": n.short, "value": n.value, "role": n.role, "kind": n.kind, "text": n.text}
    if n.stmt:
        d["stmt"] = {k: n.stmt[k] for k in ("file", "line", "expr", "cond", "kind")}
    if n.at is not None:
        d["at"] = n.at
    if n.device:
        d["device"] = n.device["name"]
    if n.children:
        d["children"] = [slim(c) for c in n.children]
    return d


def traces(conn, names: list[str]) -> tuple[dict, dict]:
    """why() for each name: {path: trace}, {lower-case name: path}."""
    out, index = {}, {}
    tr = Tracer(conn)
    for name in names:
        path = tr.resolve(name)
        if path is None:
            continue
        index[name.lower()] = path
        if path in out:
            continue
        t = Tracer(conn).why(path)
        d = t.to_dict()
        out[path] = {"question": t.question, "verdict": t.verdict, "summary": t.summary,
                     "html": ansi_html(render(t, color=True)), "text": render(t),
                     "causes": d["causes"], "remedies": d["remedies"], "chain": t.chain,
                     "tree": slim(t.target)}
    return out, index


def export(demo: Demo, out_dir: str | Path) -> list[dict]:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    names = sorted({d.name for d in demo.plant.devices.values()} | {z.name for z in demo.plant.zones})
    listing = []
    for name in [None, *demo.scenarios]:
        sc = demo.scenarios.get(name, {}) if name else {}
        sim = run_scenario(demo, name)
        conn = graph.connect()
        try:
            graph.load(conn, demo, sim.engine, name)
            asks = [sc["ask"]] if sc.get("ask") else []
            tr, index = traces(conn, asks + names)
            data = {"scenario": name or "normal", "title": sc.get("title", "Normal running"),
                    "ask": sc.get("ask", ""), "describe": sc.get("description", ""),
                    "graph": dump(conn), "traces": tr, "names": index}
        finally:
            conn.close()
        file = f"{name or 'normal'}.json"
        (out_dir / file).write_text(json.dumps(data, separators=(",", ":"), default=str), encoding="utf-8",
                                    newline="\n")
        listing.append({"name": name or "normal", "title": data["title"], "ask": data["ask"], "file": file})
    (out_dir / "index.json").write_text(json.dumps({"line": demo.plant.line, "scenarios": listing}, indent=1),
                                        encoding="utf-8", newline="\n")
    return listing
