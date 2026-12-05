"""why(tag): explain a tag's value by walking the Relate graph with the live values.

For each tag the tracer reads its writers from the graph (Stmt -[:WRITES]-> Tag) and asks:

- *now*: which write ran in the last scan and produced the value? Its expression is
  evaluated with the values it read, and only the terms that decide the result are
  followed (for `A AND B AND NOT C` = FALSE, just the terms that are FALSE);
- *latched*: if no write ran this scan the value is held. The Event that set it gives the
  statement and the values it read at that moment, and the trace continues *at that time*.
  The writes that would change it back give the remedy (what must happen to clear it);
- *timers / edges*: TON and R_TRIG get their own wording (timing, held for PT, pressed);
- *inputs*: the trace ends at a physical input, with its device, zone, location, alarms and
  maintenance notes. A safety relay output continues to the e-stops and doors feeding it,
  and a motor's missing feedback continues to its run output.

When no single term decides (an AND that is TRUE), the term that changed last is followed:
it is the one that made the result change. A tag with the role `wait` (plant.yaml) is
explained by all its terms, and its NOT-terms (what it waits for) rank first.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import Any

from . import expr as X
from .graph import jload_expr

MAX_DEPTH = 24
SAME_TIME_MS = 500        # terms that changed this close together count as simultaneous
REMEDY_DEPTH = 6

KIND_WORD = {
    "photo_eye": "photo-eye", "motor": "motor", "estop": "e-stop", "guard_door": "guard door",
    "safety_relay": "safety relay", "pressure_switch": "pressure switch", "start_button": "START button",
    "stop_button": "STOP button", "palletiser": "palletiser", "lamp": "lamp",
}


def fmt(v: Any) -> str:
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    return str(v)


def secs(ms: int) -> str:
    return f"{ms / 1000:.1f} s"


@dataclass
class Node:
    path: str
    short: str
    value: Any
    role: str = "target"          # target, key, needed, remedy
    kind: str = "logic"           # logic, latched, changed, timer, edge, input, initial, seen, depth
    at: int | None = None         # None = now, else the time (ms) this node is evaluated at
    since: int | None = None      # when the value was set (latched / changed)
    comment: str = ""
    io: str = ""
    tag_role: str = ""
    stmt: dict | None = None
    text: str = ""
    passthrough: bool = False
    verdict: str = ""
    waits_for: bool = False       # a NOT-term of a wait: what the wait is waiting for
    rank: int = 9
    device: dict | None = None
    alarms: list[dict] = field(default_factory=list)
    notes: list[dict] = field(default_factory=list)
    children: list["Node"] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Trace:
    question: str
    target: Node
    verdict: str                  # fault, safety, interlock, wait, stopped, on, value
    summary: str
    causes: list[Node]
    remedies: list[Node]
    chain: list[str]
    now: int
    scenario: str = ""
    alarms: list[dict] = field(default_factory=list)   # every active alarm on the line

    def to_dict(self) -> dict:
        return {"question": self.question, "verdict": self.verdict, "summary": self.summary,
                "now_ms": self.now, "scenario": self.scenario, "chain": self.chain, "alarms": self.alarms,
                "causes": [_leaf_dict(n) for n in self.causes],
                "remedies": [_leaf_dict(n) for n in self.remedies],
                "tree": self.target.to_dict()}


def _leaf_dict(n: Node) -> dict:
    d = {"tag": n.short, "value": n.value, "kind": n.kind, "comment": n.comment, "text": n.text}
    if n.since is not None:
        d["since_ms"] = n.since
    if n.at is not None:
        d["at_ms"] = n.at
    if n.device:
        d["device"] = n.device
    if n.alarms:
        d["alarms"] = n.alarms
    if n.notes:
        d["notes"] = [{"title": x["title"], "id": x["id"]} for x in n.notes]
    return d


def _flatten(e, op):
    if e[0] == "bin" and e[1] == op:
        return _flatten(e[2], op) + _flatten(e[3], op)
    return [e]


def decisive(e, get, key: bool = True) -> list[tuple[str, bool]]:
    """The references that decide a boolean expression's value, with key=True when that term
    alone fixes the result (a FALSE term of an AND, a TRUE term of an OR)."""
    k = e[0]
    if k == "lit":
        return []
    if k == "ref":
        return [(e[1], key)]
    if k in ("not", "neg"):
        return decisive(e[1], get, key)
    if k == "bin" and e[1] in ("AND", "OR"):
        ops = _flatten(e, e[1])
        vals = [bool(X.evaluate(o, get)) for o in ops]
        ctrl = e[1] == "OR"
        res = any(vals) if ctrl else all(vals)
        if res == ctrl:
            pick = [(o, key) for o, v in zip(ops, vals) if v == ctrl]
        else:
            pick = [(o, key and len(ops) == 1) for o in ops]
        out: list[tuple[str, bool]] = []
        for o, kk in pick:
            out.extend(decisive(o, get, kk))
        return out
    return [(r, key) for r in X.unique_refs(e)]


def _merge(items):
    seen: dict[str, bool] = {}
    for r, k in items:
        seen[r] = seen.get(r, False) or k
    return list(seen.items())


class Tracer:
    def __init__(self, conn):
        self.c = conn
        line = self._one("MATCH (l:Line) RETURN properties(l) AS l")
        if line is None:
            raise RuntimeError("the graph is empty: load a program first")
        self.line = line["l"]
        self.now = self.line["t"]
        self._tags: dict[str, dict] = {}
        self._writers: dict[str, list[dict]] = {}
        self._ctx: dict[str, dict] = {}

    # --- graph access ---------------------------------------------------------------
    def _q(self, query: str, **params) -> list[dict]:
        return [dict(r) for r in self.c.execute(query, params)]

    def _one(self, query: str, **params):
        rows = self._q(query, **params)
        return rows[0] if rows else None

    def resolve(self, name: str) -> str | None:
        """A tag path from a tag name, a device (M1, PE3, ES2) or a zone (C3)."""
        n = name.strip().lower()
        r = self._one("MATCH (t:Tag) WHERE toLower(t.path) = $n OR toLower(t.short) = $n "
                      "RETURN t.path AS p LIMIT 1", n=n)
        if r:
            return r["p"]
        rows = self._q("MATCH (d:Device)-[w:WIRED_TO]->(t:Tag) WHERE toLower(d.name) = $n "
                       "RETURN t.path AS p, w.role AS role", n=n)
        if rows:
            for pref in ("run", "contact", "blocked", "ready", "feedback"):
                for row in rows:
                    if row["role"] == pref:
                        return row["p"]
        r = self._one("MATCH (z:Zone)<-[:IN_ZONE]-(m:Device {kind: 'motor'})-[:WIRED_TO {role: 'run'}]->(t:Tag) "
                      "WHERE toLower(z.name) = $n RETURN t.path AS p", n=n)
        return r["p"] if r else None

    def tag(self, path: str) -> dict:
        if path not in self._tags:
            r = self._one("MATCH (t:Tag {path: $p}) RETURN properties(t) AS t", p=path)
            if r is None:
                raise KeyError(path)
            self._tags[path] = r["t"]
        return self._tags[path]

    def writers(self, path: str) -> list[dict]:
        if path not in self._writers:
            rows = self._q("MATCH (s:Stmt)-[:WRITES]->(:Tag {path: $p}) RETURN properties(s) AS s "
                           "ORDER BY s.seq", p=path)
            self._writers[path] = [r["s"] for r in rows]
        return self._writers[path]

    def stmt(self, sid: str) -> dict | None:
        r = self._one("MATCH (s:Stmt {id: $id}) RETURN properties(s) AS s", id=sid)
        return r["s"] if r else None

    def event_at(self, path: str, at: int) -> dict | None:
        r = self._one("MATCH (e:Event)-[:CHANGED]->(:Tag {path: $p}) WHERE e.t <= $at "
                      "RETURN properties(e) AS e ORDER BY e.t DESC, e.i DESC LIMIT 1", p=path, at=at)
        return r["e"] if r else None

    def value_at(self, path: str, at: int | None):
        if at is None or at >= self.now:
            return self.tag(path)["value"]
        ev = self.event_at(path, at)
        if ev is not None:
            return ev["new"]
        r = self._one("MATCH (e:Event)-[:CHANGED]->(:Tag {path: $p}) RETURN e.old AS v ORDER BY e.t, e.i LIMIT 1",
                      p=path)
        return r["v"] if r else self.tag(path)["value"]

    def context(self, path: str) -> dict:
        if path in self._ctx:
            return self._ctx[path]
        dev = self._one(
            "MATCH (d:Device)-[w:WIRED_TO]->(:Tag {path: $p}) OPTIONAL MATCH (d)-[:IN_ZONE]->(z:Zone) "
            "RETURN d.name AS name, d.kind AS kind, d.location AS location, d.normally_closed AS nc, "
            "w.role AS role, z.name AS zone, z.description AS zone_desc", p=path)
        alarms = self._q("MATCH (a:Alarm)-[:ON]->(:Tag {path: $p}) WHERE a.active "
                         "RETURN a.code AS code, a.text AS text", p=path)
        notes = []
        if dev:
            notes = self._q("MATCH (n:Note)-[:ABOUT]->(d:Device {name: $d}) "
                            "RETURN n.id AS id, n.title AS title, n.text AS text", d=dev["name"])
        for a in alarms:
            for n in self._q("MATCH (n:Note)-[:ABOUT]->(:Alarm {code: $c}) RETURN n.id AS id, n.title AS title, "
                             "n.text AS text", c=a["code"]):
                if all(n["id"] != x["id"] for x in notes):
                    notes.append(n)
        self._ctx[path] = {"device": dev, "alarms": alarms, "notes": notes}
        return self._ctx[path]

    # --- the trace ------------------------------------------------------------------
    def why(self, name: str) -> Trace:
        path = self.resolve(name)
        if path is None:
            raise KeyError(f"no tag, device or zone called {name!r}")
        self._seen: set = set()
        root = self.explain(path, None, 0, "target")
        causes, chain = self._causes(root)
        remedies = self._remedies(root)
        # a cause that is still there must go first (a tote still at the eye)
        still = [c for c in causes if c.kind == "input" and c.at is not None and c.verdict == "fault"
                 and self.tag(c.path)["value"] == c.value]
        remedies = still + [r for r in remedies if all(r.path != x.path for x in still)]
        verdict = self._verdict(root, causes)
        t = Trace(f"Why is {self.tag(path)['short']} {fmt(root.value)}?", root, verdict, "", causes,
                  remedies, chain, self.now, self.line.get("scenario", ""))
        t.alarms = self._q("MATCH (a:Alarm {active: true}) RETURN a.code AS code, a.text AS text ORDER BY a.code")
        t.summary = self._summary(t)
        return t

    def _node(self, path: str, at: int | None, role: str) -> Node:
        t = self.tag(path)
        n = Node(path, t["short"], self.value_at(path, at), role, at=at, comment=t.get("comment", ""),
                 io=t.get("io", ""), tag_role=t.get("role", ""))
        ctx = self.context(path)
        n.device = ctx["device"]
        n.alarms = ctx["alarms"] if at is None else []
        return n

    def explain(self, path: str, at: int | None, depth: int, role: str, remedy: bool = False) -> Node:
        n = self._node(path, at, role)
        key = (path, at, remedy)
        if key in self._seen:
            n.kind = "seen"
            return n
        self._seen.add(key)
        if n.io in ("DI", "AI") or not self.writers(path):
            return self._input(n, depth, remedy)
        if depth >= (REMEDY_DEPTH if remedy else MAX_DEPTH):
            n.kind = "depth"
            return n
        if at is None:
            cur = [w for w in self.writers(path) if w["last_t"] == self.now]
            if cur:
                w = max(cur, key=lambda s: s["seq"])
                self._write(n, w, json.loads(w["last_reads"] or "{}"), None, depth, remedy)
                return n
            ev = self.event_at(path, self.now)
            if ev is None:
                n.kind = "initial"
                n.text = "never written since start-up"
                return n
            n.kind = "latched"
            n.since = ev["t"]
            n.text = f"held since {secs(ev['t'])} ({secs(self.now - ev['t'])} ago)"
            w = self.stmt(ev["by"])
            if w:
                self._write(n, w, json.loads(ev["reads"] or "{}"), ev["t"], depth, remedy)
            if not remedy:
                self._add_remedy(n, depth)
            return n
        ev = self.event_at(path, at)
        if ev is None:
            n.kind = "initial"
            n.text = "unchanged since start-up"
            return n
        n.kind = "changed"
        n.since = ev["t"]
        n.text = f"became {fmt(ev['new'])} at {secs(ev['t'])}"
        w = self.stmt(ev["by"]) if ev["by"] != "FIELD" else None
        if w:
            self._write(n, w, json.loads(ev["reads"] or "{}"), ev["t"], depth, remedy)
        return n

    def _input(self, n: Node, depth: int, remedy: bool) -> Node:
        n.kind = "input"
        ctx = self.context(n.path)
        n.notes = ctx["notes"]
        d = ctx["device"]
        if n.at is None:
            ev = self.event_at(n.path, self.now)
            if ev is not None:
                n.since = ev["t"]
        if d:
            word = KIND_WORD.get(d["kind"], d["kind"])
            n.text = f"{d['name']} {word}: {d['location']}" if d.get("location") else f"{d['name']} {word}"
            if n.at is not None:
                now = self.tag(n.path)["value"]
                n.text += f"; now {fmt(now)}" + (" (still)" if now == n.value else "")
            if d["kind"] == "motor" and d.get("role") == "feedback" and n.value is False:
                r = self._one("MATCH (:Tag {path: $p})<-[:WIRED_TO {role: 'feedback'}]-(m:Device)"
                              "-[:WIRED_TO {role: 'run'}]->(t:Tag) RETURN t.path AS t", p=n.path)
                if r and self.value_at(r["t"], n.at) is False:
                    n.text += "; off because its run output is off"
                    n.children.append(self.explain(r["t"], n.at, depth + 1, "remedy" if remedy else "key", remedy))
            if d["kind"] == "safety_relay" and n.value is False:
                for r in self._q("MATCH (:Tag {path: $p})<-[:WIRED_TO]-(k:Device)-[:FED_BY]->(f:Device)"
                                 "-[:WIRED_TO]->(t:Tag) RETURN f.name AS f, t.path AS t ORDER BY f", p=n.path):
                    child = self.explain(r["t"], n.at, depth + 1, "remedy" if remedy else "key", remedy)
                    child.role = ("remedy" if remedy else "key") if child.value is False else "needed"
                    n.children.append(child)
        elif not n.text:
            n.text = "not written by the program" if n.io not in ("DI", "AI") else "field input"
        return n

    def _write(self, n: Node, w: dict, reads: dict, child_at: int | None, depth: int, remedy: bool):
        expr = jload_expr(w["expr"])
        cond = jload_expr(w.get("cond"))
        n.stmt = {"id": w["id"], "kind": w["kind"], "file": w["file"], "line": w["line"],
                  "text": w["text"], "expr": w["expr_st"], "cond": w.get("cond_st", ""), "pou": w["pou"]}

        def get(r):
            return reads[r] if r in reads else self.value_at(r, child_at)

        role = "remedy" if remedy else "key"
        if w["kind"] == "builtin":
            self._builtin(n, w, get, child_at, depth, remedy)
            return
        items = []
        if cond is not None:
            items += decisive(cond, get)
        if expr[0] != "lit":
            items += decisive(expr, get)
            n.passthrough = expr[0] == "ref" and cond is None
        items = _merge(items)
        waiting_for: set[str] = set()
        if n.tag_role == "wait" and n.value is True:
            items = [(r, True) for r, _ in items]     # a wait is explained by all its conditions
            waiting_for = {r for r, neg in X.negated_refs(expr) if neg}
        else:
            items = self._promote_last_change(items, child_at)
        for ref, key in items:
            if remedy and not key:
                continue
            if key:
                child = self.explain(ref, child_at, depth + 1, role, remedy)
            else:
                child = self._shallow(ref, child_at)
            child.waits_for = ref in waiting_for
            n.children.append(child)

    def last_change(self, path: str, at: int | None) -> int:
        ev = self.event_at(path, self.now if at is None else at)
        return ev["t"] if ev else -1

    def _promote_last_change(self, items: list[tuple[str, bool]], at: int | None) -> list[tuple[str, bool]]:
        """No single term decides (an AND that is TRUE): the term that changed last is what
        made the result change, so follow that one. Among terms that changed at about the
        same time, prefer program logic over sensors (a sensor there is usually the normal
        consequence, e.g. a tote arriving at an eye)."""
        if not items or any(k for _, k in items):
            return items
        times = {r: self.last_change(r, at) for r, _ in items}
        newest = max(times.values())
        if newest < 0:
            return items
        near = [r for r, _ in items if times[r] >= newest - SAME_TIME_MS]
        logic = [r for r in near if not self.inputish(r)]
        pick = set(logic or [r for r in near if times[r] == newest])
        return [(r, r in pick) for r, _ in items]

    def inputish(self, path: str) -> bool:
        """A field input, or a tag that only copies one (an FB input pin wired to an input)."""
        for _ in range(8):
            t = self.tag(path)
            if t.get("io") in ("DI", "AI"):
                return True
            ws = self.writers(path)
            if len(ws) != 1:
                return False
            e = jload_expr(ws[0]["expr"])
            if e[0] != "ref" or ws[0].get("cond"):
                return False
            path = e[1]
        return False

    def _shallow(self, path: str, at: int | None) -> Node:
        """A term that holds but does not decide on its own: show it, don't follow it."""
        n = self._node(path, at, "needed")
        if n.io in ("DI", "AI") or not self.writers(path):
            n.kind = "input"
            d = n.device
            if d:
                n.text = f"{d['name']} {KIND_WORD.get(d['kind'], d['kind'])}"
        return n

    def _builtin(self, n: Node, w: dict, get, child_at, depth: int, remedy: bool):
        fb, pin, inst = w["fb"], w["pin"], w["inst"]
        role = "remedy" if remedy else "key"
        if fb in ("TON", "TP", "TOF") and pin == "Q":
            n.kind = "timer"
            pt = self.value_at(f"{inst}.PT", child_at)
            inp = get(f"{inst}.IN")
            if n.value:
                if fb == "TOF" and not inp:
                    n.text = f"{fb} off-delay still running ({secs(pt)})"
                else:
                    n.text = f"{fb}: IN has been TRUE for {secs(pt)}"
                n.children.append(self.explain(f"{inst}.IN", child_at, depth + 1, role, remedy))
            elif inp:
                et = self.value_at(f"{inst}.ET", child_at)
                n.text = f"{fb} timing: {secs(et)} of {secs(pt)}"
                n.children.append(self._shallow(f"{inst}.IN", child_at))
            else:
                n.text = f"{fb}: IN is FALSE"
                n.children.append(self.explain(f"{inst}.IN", child_at, depth + 1, role, remedy))
            return
        if fb in ("R_TRIG", "F_TRIG") and pin == "Q":
            n.kind = "edge"
            word = "rising" if fb == "R_TRIG" else "falling"
            n.text = f"{word} edge of CLK" + ("" if n.value else ": no edge this scan")
            n.children.append(self.explain(f"{inst}.CLK", child_at, depth + 1, role, remedy))
            return
        for ref, key in self._promote_last_change(_merge(decisive(jload_expr(w["expr"]), get)), child_at):
            n.children.append(self.explain(ref, child_at, depth + 1, role, remedy) if key
                              else self._shallow(ref, child_at))

    def _add_remedy(self, n: Node, depth: int):
        """For a latched value: the writes that would change it, and what stops them now."""
        for w in self.writers(n.path):
            e = jload_expr(w["expr"])
            if e[0] == "lit" and e[1] == n.value:
                continue
            guard = jload_expr(w.get("guard"))
            if guard is None:
                continue

            def get(r):
                return self.value_at(r, None)
            if bool(X.evaluate(guard, get)):
                continue
            for ref, key in _merge(decisive(guard, get)):
                if key:
                    child = self.explain(ref, None, 0, "remedy", remedy=True)
                    child.role = "remedy"
                    child.text = (child.text + "; " if child.text else "") + \
                        f"must change for {n.short} := {w['expr_st']}"
                    n.children.append(child)

    # --- reading the tree -------------------------------------------------------------
    def _causes(self, root: Node) -> tuple[list[Node], list[str]]:
        """Leaves of the key branches. A branch whose key terms all lead back to something
        already explained is a consequence, not a cause. Ranked: faults, safety, interlocks
        and permissives, then waits (what a wait waits for first)."""
        found: list[tuple[int, int, Node, list[str]]] = []

        def walk(n: Node, chain: list[str], flags: set):
            chain = chain + [n.short]
            flags = set(flags)
            if n.tag_role and n.value is True:
                flags.add(n.tag_role)
                if n.tag_role == "wait":
                    flags.discard("waitfor")      # only the innermost wait's NOT-terms count
            if n.waits_for:
                flags.add("waitfor")
            if n.device and n.device["kind"] in ("estop", "guard_door", "safety_relay") and n.value is False:
                flags.add("safety")
            keys = [c for c in n.children if c.role == "key"]
            if keys and all(c.kind == "seen" for c in keys):
                return
            if not keys:
                if n is not root and all(f[2].path != n.path for f in found):
                    rank = (0 if "fault" in flags else 1 if "safety" in flags else
                            2 if "wait" not in flags else 3 if "waitfor" in flags else 4)
                    found.append((rank, len(found), n, chain))
                    n.verdict = ("fault" if rank == 0 else "safety" if rank == 1 else
                                 "interlock" if rank == 2 else "wait")
                    n.rank = rank
                return
            for c in keys:
                if c.kind != "seen":
                    walk(c, chain, flags)
        walk(root, [], set())
        found.sort(key=lambda f: (f[0], -len(f[3]), f[1]))
        return [f[2] for f in found], (found[0][3] if found else [])

    def _remedies(self, root: Node) -> list[Node]:
        out: list[Node] = []

        def walk(n: Node, inside: bool):
            inside = inside or n.role == "remedy"
            rem = [c for c in n.children if c.role == "remedy" and c.kind != "seen"]
            if inside and not rem and n.role == "remedy":
                if all(o.path != n.path for o in out):
                    out.append(n)
            for c in n.children:
                if c.kind != "seen":
                    walk(c, inside)
        walk(root, False)
        return out

    def _verdict(self, root: Node, causes: list[Node]) -> str:
        if causes and root.value is False:
            return causes[0].verdict
        if root.value is False:
            return "stopped"
        return "on" if root.value is True else "value"

    def _summary(self, t: Trace) -> str:
        r = t.target
        head = f"{r.short} is {fmt(r.value)}"
        if r.comment:
            head += f" ({r.comment})"
        parts = [head + "."]
        verdict_text = VERDICT_TEXT.get(t.verdict)
        if verdict_text:
            parts.append(verdict_text)
        best = t.causes[0].rank if t.causes else 0
        for i, c in enumerate([c for c in t.causes if c.rank == best][:3]):
            s = f"{'Root cause' if i == 0 else 'Also'}: {c.short} = {fmt(c.value)}"
            if c.text:
                s += f", {c.text}"
            if c.since is not None and c.kind == "input":
                s += f" (since {secs(c.since)}, {secs(self.now - c.since)} ago)"
            parts.append(s + ".")
            for a in c.alarms:
                parts.append(f"Alarm {a['code']}: {a['text']}.")
        if t.alarms:
            parts.append("Active alarms: " + "; ".join(f"{a['code']} {a['text']}" for a in t.alarms) + ".")
        if t.remedies:
            parts.append("To clear: " + "; ".join(
                f"{m.short} must become {fmt(not m.value) if isinstance(m.value, bool) else '?'}"
                + (f" ({m.device['name']})" if m.device else "") for m in t.remedies[:3]) + ".")
        return " ".join(parts)


VERDICT_TEXT = {
    "fault": "A latched fault is in the way.",
    "safety": "The safety circuit is open.",
    "interlock": "An interlock or permissive is missing.",
    "wait": "This is a normal wait, not a fault.",
    "stopped": "The logic keeps it off.",
}


# --- text rendering ----------------------------------------------------------------------

STATE_WORD = {
    ("photo_eye", True): "blocked", ("photo_eye", False): "clear",
    ("estop", False): "pressed", ("estop", True): "released",
    ("guard_door", False): "open", ("guard_door", True): "closed",
    ("safety_relay", False): "off (safety circuit open)", ("safety_relay", True): "on",
    ("pressure_switch", False): "low", ("pressure_switch", True): "OK",
    ("start_button", True): "pressed", ("start_button", False): "not pressed",
    ("stop_button", False): "pressed", ("stop_button", True): "not pressed",
    ("palletiser", False): "not ready", ("palletiser", True): "ready",
}

VERDICT_COLOR = {"fault": "31", "safety": "35", "interlock": "33", "wait": "36", "on": "32"}


def state_word(n: Node, value: Any = None) -> str:
    """'blocked', 'pressed', 'no feedback'... for a device signal; TRUE/FALSE otherwise."""
    value = n.value if value is None else value
    d = n.device
    if d:
        if d["kind"] == "motor":
            if d.get("role") == "run":
                return "commanded on" if value else "commanded off"
            return "running (feedback on)" if value else "not running (no feedback)"
        w = STATE_WORD.get((d["kind"], value))
        if w:
            return w
    return fmt(value)


def device_name(n: Node) -> str:
    d = n.device
    return f"{d['name']} {KIND_WORD.get(d['kind'], d['kind'])}" if d else n.short


def render(t: Trace, color: bool = False) -> str:
    """The trace as a tree, then a short verdict block, then the maintenance note."""

    def paint(text: str, code: str) -> str:
        return f"\033[{code}m{text}\033[0m" if color and text else text

    vcol = VERDICT_COLOR.get(t.verdict, "1")
    best = t.causes[0].rank if t.causes else 0
    primary = [c for c in t.causes if c.rank == best]
    primary_paths = {c.path for c in primary}
    lines = [paint(t.question, "1"), ""]

    def label(n: Node, names: list[Node]) -> str:
        dim = n.role == "needed" or n.kind == "seen"
        head = " = ".join(x.short for x in names) + " = " + fmt(n.value)
        if n.path in primary_paths and n.kind == "input" and not dim:
            head = paint(head, f"1;{vcol}")
        elif not dim:
            head = paint(head, "1")
        s = head
        if n.stmt and n.kind != "seen" and not n.passthrough and n.stmt["kind"] == "assign":
            c = n.stmt.get("cond")
            s += paint(f"  :=  {n.stmt['expr']}" + (f"   IF {c}" if c else ""), "2")
        if n.text and n.kind != "seen":
            s += "   " + paint(f"[{n.text}]", "2" if dim else "36")
        tags = []
        if n.role == "needed":
            tags.append("holds")
        if n.kind == "seen":
            tags.append("see above")
        if n.at is not None and n.kind != "seen":
            tags.append(f"at {secs(n.at)}")
        if tags:
            s += "   " + paint("(" + ", ".join(tags) + ")", "2")
        if n.role == "remedy":
            s += "   " + paint("TO CLEAR", "1;33")
        if n.alarms:
            s += "   " + paint("ALARM " + ", ".join(a["code"] + " " + a["text"] for a in n.alarms), "1;31")
        return paint(s, "2") if dim else s

    def walk(n: Node, prefix: str, last: bool, first: bool):
        names = [n]                       # fold pass-through chains (fbin / fbout / x := y)
        while n.passthrough and len(n.children) == 1:
            n = n.children[0]
            names.append(n)
        text = label(n, names)
        if first:
            lines.append(text)
            child_prefix = ""
        else:
            lines.append(prefix + paint("└─ " if last else "├─ ", "2") + text)
            child_prefix = prefix + paint("   " if last else "│  ", "2")
        for i, c in enumerate(n.children):
            walk(c, child_prefix, i == len(n.children) - 1, False)

    walk(t.target, "", True, True)

    # the verdict block: one fact per line
    def lab(word: str) -> str:
        return paint(f"{word:<10}", "1")

    pad = " " * 10
    r = t.target
    out = [paint(f"{t.verdict.upper():<10}", f"1;{vcol}") + paint(f"{r.short} is {fmt(r.value)}", "1")
           + (f" ({r.comment})" if r.comment else "")]
    if VERDICT_TEXT.get(t.verdict):
        out.append(pad + VERDICT_TEXT[t.verdict])
    for i, c in enumerate(primary[:3]):
        what = f"{device_name(c)} {state_word(c)}" if c.device else f"{c.short} = {fmt(c.value)}"
        when = ""
        if c.at is not None:
            when = f", since {secs(c.at)}"
            if c.kind == "input":
                now = c.text.split("; now ", 1)[1].split(";")[0] if "; now " in c.text else ""
                when += ", still now" if "(still)" in now else (f", now {now}" if now else "")
        elif c.since is not None:
            when = f", since {secs(c.since)} ({secs(t.now - c.since)} ago)"
        out.append(lab("Cause" if i == 0 else "Also") + paint(what, f"1;{vcol}") + when
                   + paint(f"   ({c.short})", "2"))
        if c.device and c.device.get("location"):
            out.append(pad + paint(c.device["location"], "2"))
    for i, a in enumerate(t.alarms):
        out.append(lab("Alarm" if i == 0 else "") + paint(f"{a['code']} {a['text']}", "31"))
    for i, m in enumerate(t.remedies[:4]):
        if m.device and m.device["kind"] == "start_button":
            what = f"press {device_name(m)}"
        elif m.device and isinstance(m.value, bool):
            what = f"{device_name(m)} must be {state_word(m, not m.value)}"
        elif isinstance(m.value, bool):
            what = f"{m.short} must become {fmt(not m.value)}"
        else:
            what = f"{m.short} must change"
        out.append(lab("To clear" if i == 0 else "") + paint(f"{i + 1}. {what}", "33"))
    notes, shown = [], set()
    for c in primary:
        for note in c.notes[:1]:
            if note["id"] not in shown:
                shown.add(note["id"])
                notes.append(note)
    for note in notes:
        out.append(lab("Note") + note["title"] + paint("   (below)", "2"))
    lines += [""] + out
    for note in notes:
        lines += ["", paint(note["title"], "1;36"), note["text"]]
    return "\n".join(lines)
