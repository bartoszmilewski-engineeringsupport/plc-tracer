"""PLC scan engine: runs a resolved Program one scan at a time.

Besides the values, it keeps what the tracer needs to explain them:

- `last[write_id]`: when each write last ran, the value it wrote and the values it read;
- `events`: every change of a BOOL or integer tag, with the write that made it and the
  values that write read at that moment. A latched fault is explained from the event that
  set it, long after the cause has gone. Events carry a global sequence number `i`: the
  order inside a scan matters, `t` alone cannot give it.

A write inside IF / CASE also records the values its conditions saw when they were decided
(keys `?tag`, and `?@` = the event sequence number at that moment): the branch body may change
them before the write runs (`IF NOT Done THEN Done := TRUE; ...`).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .. import expr as X
from ..program import Program, RAssign, RCall, RCase, RIf, RReturn

FIELD = "FIELD"   # write id for inputs set from outside (the plant, a snapshot, Modbus)


@dataclass
class Event:
    t: int                 # ms since start
    i: int                 # global sequence number: orders events inside a scan
    tag: str
    old: Any
    new: Any
    by: str                # write id, or FIELD
    reads: dict[str, Any] = field(default_factory=dict)


@dataclass
class Fault:
    """A statement that could not run (division by zero, a conversion out of range, ...)."""
    stmt: str
    file: str
    line: int
    message: str
    first_t: int
    last_t: int
    count: int

    def text(self, now: int | None = None) -> str:
        n = f", {self.count} times" if self.count > 1 else ""
        last = f"{self.last_t / 1000:.3f}".rstrip("0").rstrip(".")
        gone = "; it ran again since" if now is not None and self.last_t < now else ""
        return f"{self.file}:{self.line}: {self.message} (statement skipped{n}, last at {last} s{gone})"


@dataclass
class LastRun:
    t: int
    value: Any
    reads: dict[str, Any]


class Engine:
    def __init__(self, program: Program, max_events: int = 20_000):
        self.p = program
        self.v: dict[str, Any] = program.initial_values()
        self.t = 0
        self.scans = 0
        self.last: dict[str, LastRun] = {}
        self.faults: dict[str, Fault] = {}     # statement id -> the runtime error that skipped it
        self._files = {t.owner: t.file for t in program.tags.values() if t.file}
        self.events: list[Event] = []
        self.max_events = max_events
        self.seq = 0                       # next event sequence number
        self.dropped = False               # True once old events were trimmed
        self._conds: list[dict[str, Any]] = []   # condition values of the IF/CASE branches we are in
        self._writes = {w.id: w for w in program.writes}
        self._reads = {w.id: w.reads() for w in program.writes}
        self._fb: dict[str, dict[str, Any]] = {}
        self._ranges = {p: X.INT_RANGE[t.type] for p, t in program.tags.items() if t.type in X.INT_RANGE}
        self._tracked = {p for p, t in program.tags.items() if t.type not in ("TIME", "LTIME", "REAL", "LREAL")}
        # VAR_TEMP is set back to its initial value at every call of its POU (IEC 61131-3)
        self._temps: dict[str, list[tuple[str, Any]]] = {}
        init = program.initial_values()
        for path, t in program.tags.items():
            if t.section == "VAR_TEMP":
                self._temps.setdefault(t.owner, []).append((path, init[path]))
        self._has_return: dict[int, bool] = {}

    # --- outside world ---
    def get(self, path: str) -> Any:
        return self.v[path]

    def set_input(self, path: str, value: Any):
        """Set a value from the field (the plant or a snapshot)."""
        self._store(path, value, FIELD, {})

    def scan(self, dt_ms: int):
        self.t += dt_ms
        self.scans += 1
        for prog in self.p.programs:
            self._reset_temps(prog)
            self._run(self.p.bodies[prog])

    def _reset_temps(self, inst: str):
        for path, val in self._temps.get(inst, ()):
            self.v[path] = val          # no event: a temporary has no history between calls

    # --- internals ---
    def _store(self, path: str, value: Any, by: str, reads: dict[str, Any]):
        old = self.v[path]
        self.v[path] = value
        if old != value and path in self._tracked:
            self.events.append(Event(self.t, self.seq, path, old, value, by, reads))
            self.seq += 1
            if len(self.events) > self.max_events:
                del self.events[: self.max_events // 4]
                self.dropped = True

    def _write(self, wid: str, path: str, value: Any):
        reads = {r: self.v[r] for r in self._reads.get(wid, ())}
        for snap in self._conds:           # outer IFs first: they decided first, their values win
            for k, val in snap.items():
                reads.setdefault(k, val)
        self.last[wid] = LastRun(self.t, value, reads)
        self._store(path, value, wid, reads)

    def _eval(self, e):
        return X.evaluate(e, self.v.__getitem__)

    def _snap(self, e, snap: dict[str, Any]):
        for r in X.unique_refs(e):
            snap.setdefault(f"?{r}", self.v[r])
        snap.setdefault("?@", self.seq)

    def _branch(self, body, snap) -> bool:
        self._conds.append(snap)
        try:
            return self._run(body)
        finally:
            self._conds.pop()

    def _returns(self, st) -> bool:
        """Does an IF / CASE contain a RETURN (at any depth, not inside FB calls)?"""
        k = id(st)
        if k not in self._has_return:
            bodies = ([b for _, b in st.branches] + [st.else_body or []])
            self._has_return[k] = any(isinstance(x, RReturn) or (isinstance(x, (RIf, RCase)) and self._returns(x))
                                      for b in bodies for x in b)
        return self._has_return[k]

    def _run(self, body) -> bool:
        """Run statements; False when a RETURN ended the body."""
        kept = [0]                      # condition snapshots this body pushed (see _keep_if_return)
        try:
            return self._run_body(body, kept)
        finally:
            for _ in range(kept[0]):
                self._conds.pop()

    def _run_body(self, body, kept: list[int]) -> bool:
        for st in body:
            try:
                if not self._exec(st, kept):
                    return False
            except X.EvalError as err:      # the statement is skipped: nothing written, the fault recorded
                self._fault(st, err)
        return True

    def _exec(self, st, kept: list[int]) -> bool:
        """Run one statement; False when a RETURN ended the body."""
        if isinstance(st, RAssign):
            value = self._eval(st.expr)
            self._fits(st.tag, value)
            self._write(st.id, st.tag, value)
        elif isinstance(st, RIf):
            snap: dict[str, Any] = {}
            for cond, b in st.branches:
                self._snap(cond, snap)
                if self._eval(cond):
                    if not self._branch(b, snap):
                        return False
                    break
            else:
                if st.else_body and not self._branch(st.else_body, snap):
                    return False
            self._keep_if_return(st, snap, kept)
        elif isinstance(st, RCase):
            snap = {}
            self._snap(st.selector, snap)
            sel = self._eval(st.selector)
            for labels, b in st.branches:
                if any(lo <= sel <= hi for lo, hi in labels):
                    if not self._branch(b, snap):
                        return False
                    break
            else:
                if st.else_body and not self._branch(st.else_body, snap):
                    return False
            self._keep_if_return(st, snap, kept)
        elif isinstance(st, RCall):
            # inputs: all evaluated and checked first, so a bad one writes none of them and the FB does
            # not run. Outputs are checked after the body ran: a bad one is copied to none of the
            # caller's variables, but the FB's own state has already changed, as the call did run.
            vals = [(pin, self._eval(e)) for pin, e in st.inputs]
            for pin, val in vals:
                self._fits(pin, val)
            for pin, val in vals:
                self._write(f"{st.id}:{pin.rsplit('.', 1)[1]}", pin, val)
            if st.builtin:
                self._builtin(st)
            else:
                self._reset_temps(st.inst)
                self._run(self.p.bodies[st.inst])
            for target, src in st.outputs:
                self._fits(target, self.v[src])
            for target, src in st.outputs:
                self._write(f"{st.id}:=>{target}", target, self.v[src])
        elif isinstance(st, RReturn):
            return False
        return True

    def _fits(self, path: str, value: Any):
        """An integer that does not fit the variable's type is a runtime error (IEC 61131-3 lists
        "result exceeds the range of the data type" as an error), not a silently wider value."""
        rng = self._ranges.get(path)
        if rng is not None and type(value) is int and not rng[0] <= value <= rng[1]:
            t = self.p.tags[path]
            raise X.EvalError(f"{t.type} overflow: {value} does not fit {t.name} ({t.type} {rng[0]}..{rng[1]})")

    def _fault(self, st, err: Exception):
        f = self.faults.get(st.id)
        if f is None:
            inst = st.id.split("@", 1)[0]
            self.faults[st.id] = Fault(st.id, self._files.get(inst, ""), st.line, str(err), self.t, self.t, 1)
        else:
            f.last_t, f.count, f.message = self.t, f.count + 1, str(err)

    def _keep_if_return(self, st, snap: dict[str, Any], kept: list[int]):
        """An IF / CASE that could RETURN but did not decides every later write in this body:
        keep the values it saw until the body ends, as the guards of those writes include it."""
        if self._returns(st):
            self._conds.append(snap)
            kept[0] += 1

    def _builtin(self, st: RCall):
        i, fb, v, t = st.inst, st.fbtype, self.v, self.t
        s = self._fb.setdefault(i, {"start": 0, "prev": False, "running": False})
        out: dict[str, Any] = {}
        if fb in ("TON", "TOF", "TP"):
            IN, PT = v[f"{i}.IN"], v[f"{i}.PT"]
            if fb == "TON":
                if IN and not s["prev"]:
                    s["start"] = t
                et = min(t - s["start"], PT) if IN else 0
                out = {"ET": et, "Q": bool(IN and et >= PT)}
            elif fb == "TOF":
                if IN:
                    s["running"], s["done"] = False, False
                    out = {"ET": 0, "Q": True}
                else:
                    if s["prev"]:
                        s["running"], s["start"] = True, t
                    if s["running"]:
                        et = min(t - s["start"], PT)
                        if et >= PT:
                            s["running"], s["done"] = False, True
                    else:
                        et = PT if s.get("done") else 0     # IEC: ET holds PT until IN rises again
                    out = {"ET": et, "Q": bool(s["running"] and et < PT)}
            else:  # TP: idle -> pulse (PT) -> over (until IN falls); a new pulse only from idle
                if IN and not s["prev"] and not s["running"]:
                    s["running"], s["start"], s["over"] = True, t, False
                if s["running"]:
                    et = PT if s.get("over") else min(t - s["start"], PT)
                    if et >= PT:
                        s["over"] = True        # a later, larger PT does not restart the pulse
                        if not IN:
                            s["running"] = False
                    out = {"ET": et if s["running"] else 0, "Q": not s["over"]}
                else:
                    out = {"ET": 0, "Q": False}
            s["prev"] = IN
        elif fb in ("R_TRIG", "F_TRIG"):
            clk, m = v[f"{i}.CLK"], v[f"{i}.M"]
            out = {"Q": bool(clk and not m) if fb == "R_TRIG" else bool(not clk and m), "M": clk}
        elif fb == "SR":
            out = {"Q1": bool(v[f"{i}.SET1"] or (not v[f"{i}.RESET"] and v[f"{i}.Q1"]))}
        elif fb == "RS":
            out = {"Q1": bool(not v[f"{i}.RESET1"] and (v[f"{i}.SET"] or v[f"{i}.Q1"]))}
        elif fb == "CTU":
            cv = v[f"{i}.CV"]
            if v[f"{i}.R"]:
                cv = 0
            elif v[f"{i}.CU"] and not v[f"{i}.M"] and cv < 32767:
                cv += 1
            out = {"CV": cv, "M": v[f"{i}.CU"], "Q": cv >= v[f"{i}.PV"]}
        elif fb == "CTD":
            cv = v[f"{i}.CV"]
            if v[f"{i}.LD"]:
                cv = v[f"{i}.PV"]
            elif v[f"{i}.CD"] and not v[f"{i}.M"] and cv > -32768:
                cv -= 1
            out = {"CV": cv, "M": v[f"{i}.CD"], "Q": cv <= 0}
        for pin, val in out.items():
            wid = f"{st.id}:{fb}.{pin}"
            if wid in self._writes:
                self._write(wid, f"{i}.{pin}", val)
            else:                       # hidden state (M): no write record
                self.v[f"{i}.{pin}"] = val
