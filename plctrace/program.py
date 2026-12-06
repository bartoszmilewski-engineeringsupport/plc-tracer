"""A parsed program, expanded into instances and resolved to full variable paths.

`build(source)` turns the parsed POUs into:

- `tags`: every variable of every instance, e.g. `Line.C3.Fault`, with its type, address,
  I/O class and comment;
- `bodies`: each PROGRAM / FB instance's statements with names resolved to paths (the
  simulator runs these);
- `writes`: a flat list of every place a tag is written, with the expression written and
  the guard (the IF / CASE conditions, and the conditions of the calls around it) under
  which that write runs. The graph and the tracer use these.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from . import expr as X
from .st.model import Assign, Case, Exit, FbCall, If, Pou, Return, Source, Var

# --- standard function blocks -------------------------------------------------

BUILTINS: dict[str, dict[str, dict[str, str]]] = {
    "TON": {"in": {"IN": "BOOL", "PT": "TIME"}, "out": {"Q": "BOOL", "ET": "TIME"}, "hid": {}},
    "TOF": {"in": {"IN": "BOOL", "PT": "TIME"}, "out": {"Q": "BOOL", "ET": "TIME"}, "hid": {}},
    "TP": {"in": {"IN": "BOOL", "PT": "TIME"}, "out": {"Q": "BOOL", "ET": "TIME"}, "hid": {}},
    "R_TRIG": {"in": {"CLK": "BOOL"}, "out": {"Q": "BOOL"}, "hid": {"M": "BOOL"}},
    "F_TRIG": {"in": {"CLK": "BOOL"}, "out": {"Q": "BOOL"}, "hid": {"M": "BOOL"}},
    "SR": {"in": {"SET1": "BOOL", "RESET": "BOOL"}, "out": {"Q1": "BOOL"}, "hid": {}},
    "RS": {"in": {"SET": "BOOL", "RESET1": "BOOL"}, "out": {"Q1": "BOOL"}, "hid": {}},
    "CTU": {"in": {"CU": "BOOL", "R": "BOOL", "PV": "INT"}, "out": {"Q": "BOOL", "CV": "INT"},
            "hid": {"M": "BOOL"}},
    "CTD": {"in": {"CD": "BOOL", "LD": "BOOL", "PV": "INT"}, "out": {"Q": "BOOL", "CV": "INT"},
            "hid": {"M": "BOOL"}},
}

DEFAULTS = {"BOOL": False, "TIME": 0, "REAL": 0.0, "LREAL": 0.0, "STRING": "", "WSTRING": ""}
# the elementary types a variable can have (anything else must be a standard or a declared FB);
# the same set as the parser's (tests/test_qc_plan.py checks that they agree)
ELEMENTARY = {"BOOL", "REAL", "LREAL", "TIME", "LTIME", "STRING", "WSTRING", "DATE", "TOD", "DT", *X.INT_RANGE}


def check_init(tag: Tag, where: str):
    """An integer initial value must fit the variable's type, like a typed literal must."""
    rng = X.INT_RANGE.get(tag.type.upper())
    if rng and type(tag.init) is int and not rng[0] <= tag.init <= rng[1]:
        raise ProgramError(f"{where}: initial value {tag.init} does not fit {tag.name} "
                           f"({tag.type.upper()} {rng[0]}..{rng[1]})")


def default_value(typ: str):
    return DEFAULTS.get(typ.split("[")[0], 0)


def _r(p):
    return ("ref", p)


def builtin_logic(fb: str, inst: str) -> dict[str, X.Expr]:
    """What each output of a standard FB follows, as an expression over its pins.

    Timers and counters have state, so these are the dependencies the tracer walks, not
    exact formulas; the tracer explains timers and counters with their own rules.
    """
    p = lambda pin: _r(f"{inst}.{pin}")  # noqa: E731
    if fb in ("TON", "TP"):
        return {"Q": p("IN"), "ET": p("IN")}
    if fb == "TOF":
        return {"Q": p("IN"), "ET": p("IN")}
    if fb == "R_TRIG":
        return {"Q": ("bin", "AND", p("CLK"), ("not", p("M")))}
    if fb == "F_TRIG":
        return {"Q": ("bin", "AND", ("not", p("CLK")), p("M"))}
    if fb == "SR":
        return {"Q1": ("bin", "OR", p("SET1"), ("bin", "AND", ("not", p("RESET")), p("Q1")))}
    if fb == "RS":
        return {"Q1": ("bin", "AND", ("not", p("RESET1")), ("bin", "OR", p("SET"), p("Q1")))}
    if fb == "CTU":
        return {"Q": ("bin", ">=", p("CV"), p("PV")), "CV": ("bin", "OR", p("CU"), p("R"))}
    if fb == "CTD":
        return {"Q": ("bin", "<=", p("CV"), ("lit", 0, "INT")), "CV": ("bin", "OR", p("CD"), p("LD"))}
    raise KeyError(fb)


# --- data ---------------------------------------------------------------------

@dataclass
class Tag:
    path: str
    name: str
    type: str
    section: str            # VAR_INPUT, VAR_OUTPUT, VAR, ... or PIN for standard-FB pins
    io: str                 # DI DQ AI AQ MEM VAR IN OUT PIN
    owner: str              # instance path
    pou: str                # type name of the owner
    addr: str | None = None
    comment: str = ""
    init: Any = None
    line: int = 0
    file: str = ""
    constant: bool = False  # VAR CONSTANT: the program may not write it


@dataclass
class Instance:
    path: str
    type: str
    builtin: bool
    parent: str | None
    comment: str = ""


@dataclass
class Write:
    id: str
    tag: str
    expr: X.Expr
    guard: X.Expr | None
    kind: str               # assign, fbin, fbout, builtin
    inst: str
    pou: str
    line: int = 0
    end_line: int = 0
    file: str = ""
    text: str = ""
    fb: str | None = None   # standard FB type, for kind == builtin
    pin: str | None = None
    cond: X.Expr | None = None   # the guard without the "earlier IF branch was false" parts

    def reads(self) -> list[str]:
        return X.unique_refs(X.AND(self.guard, self.expr))


# resolved statements, run by the simulator

@dataclass
class RAssign:
    id: str
    tag: str
    expr: X.Expr
    line: int


@dataclass
class RCall:
    id: str
    inst: str
    fbtype: str
    builtin: bool
    inputs: list[tuple[str, X.Expr]]
    outputs: list[tuple[str, str]]
    line: int
    end_line: int = 0


@dataclass
class RIf:
    id: str
    branches: list[tuple[X.Expr, list]]
    else_body: list | None
    line: int


@dataclass
class RCase:
    id: str
    selector: X.Expr
    branches: list[tuple[list[tuple[int, int]], list]]
    else_body: list | None
    line: int


@dataclass
class RReturn:
    id: str
    line: int


class ProgramError(ValueError):
    pass


@dataclass
class Program:
    source: Source
    tags: dict[str, Tag] = field(default_factory=dict)
    instances: dict[str, Instance] = field(default_factory=dict)
    bodies: dict[str, list] = field(default_factory=dict)
    programs: list[str] = field(default_factory=list)
    writes: list[Write] = field(default_factory=list)
    _lower: dict[str, str] = field(default_factory=dict)

    # --- lookups ---
    def find(self, name: str) -> str | None:
        """Case-insensitive path lookup; a bare name also matches inside the main program."""
        low = name.lower()
        if low in self._lower:
            return self._lower[low]
        for prog in self.programs:
            hit = self._lower.get(f"{prog}.{name}".lower())
            if hit:
                return hit
        return None

    def writers(self, path: str) -> list[Write]:
        return [w for w in self.writes if w.tag == path]

    def readers(self, path: str) -> list[Write]:
        return [w for w in self.writes if path in w.reads()]

    def short(self, path: str) -> str:
        """Drop the program prefix when there is only one program."""
        if len(self.programs) == 1 and path.startswith(self.programs[0] + "."):
            return path[len(self.programs[0]) + 1:]
        return path

    def initial_values(self) -> dict[str, Any]:
        return {p: (t.init if t.init is not None else default_value(t.type)) for p, t in self.tags.items()}


# --- building -----------------------------------------------------------------

def _io_class(v: Var) -> str:
    if v.addr:
        a = v.addr.upper()
        area = a[1]
        size = a[2] if len(a) > 2 and a[2].isalpha() else "X"
        if area == "I":
            return "DI" if size == "X" else "AI"
        if area == "Q":
            return "DQ" if size == "X" else "AQ"
        return "MEM"
    return {"VAR_INPUT": "IN", "VAR_OUTPUT": "OUT", "VAR_IN_OUT": "IN"}.get(v.section, "VAR")


def _const(e, where: str):
    if e is None:
        return None
    if e[0] == "lit":
        return e[1]
    if e[0] == "neg" and e[1][0] == "lit":
        return -e[1][1]
    raise ProgramError(f"{where}: initial values must be constants")


TRUE = ("lit", True, "BOOL")


class _Builder:
    def __init__(self, source: Source):
        self.s = source
        self.p = Program(source)
        self._nesting: list[str] = []      # FB types being instantiated, to catch a FB inside itself
        self._called: dict[str, str] = {}  # FB instance -> where it is called

    # instances and tags
    def add_tag(self, tag: Tag):
        check_init(tag, f"{tag.file}:{tag.line}")
        self.p.tags[tag.path] = tag
        self.p._lower[tag.path.lower()] = tag.path

    def instantiate(self, pou: Pou, path: str, parent: str | None, comment: str = ""):
        if pou.name.lower() in self._nesting:
            raise ProgramError(f"{pou.file}: {pou.name} contains an instance of itself ({path})")
        self._nesting.append(pou.name.lower())
        self.p.instances[path] = Instance(path, pou.name, False, parent, comment)
        self.p._lower[path.lower()] = path
        for v in pou.vars:
            if v.section == "VAR_EXTERNAL":
                continue
            self.add_var(v, path, pou)
        self._nesting.pop()

    def add_var(self, v: Var, owner: str, pou: Pou | None):
        path = f"{owner}.{v.name}" if owner else v.name
        where = f"{pou.file if pou else 'globals'}:{v.line}"
        if path.lower() in self.p._lower:     # ST names are case-insensitive
            raise ProgramError(f"{where}: {v.name} is declared twice")
        typ = v.type
        if typ.upper() in BUILTINS:
            fb = typ.upper()
            self.p.instances[path] = Instance(path, fb, True, owner or None, v.comment)
            self.p._lower[path.lower()] = path
            init = v.init if isinstance(v.init, dict) else {}
            spec = BUILTINS[fb]
            pins = {p.upper() for kind in ("in", "out", "hid") for p in spec[kind]}
            for k in init:
                if k.upper() not in pins:
                    raise ProgramError(f"{where}: {fb} has no member {k}")
            for kind in ("in", "out", "hid"):
                for pin, ptyp in spec[kind].items():
                    val = None
                    for k, e in init.items():
                        if k.upper() == pin:
                            val = _const(e, where)
                    self.add_tag(Tag(f"{path}.{pin}", pin, ptyp, "PIN", "PIN", path, fb,
                                     init=val, line=v.line, file=pou.file if pou else ""))
            return
        sub = self.s.pou(typ)
        if sub is not None:
            if sub.kind != "FUNCTION_BLOCK":
                raise ProgramError(f"{where}: {v.name} has type {typ}, which is a {sub.kind}")
            self.instantiate(sub, path, owner or None, v.comment)
            if isinstance(v.init, dict):
                for k, e in v.init.items():
                    member = self.p.find(f"{path}.{k}")
                    if member is None:
                        raise ProgramError(f"{where}: {typ} has no member {k}")
                    if member not in self.p.tags:
                        raise ProgramError(f"{where}: {typ}.{k} is a FB instance, not a value to initialise")
                    self.p.tags[member].init = _const(e, where)
                    check_init(self.p.tags[member], where)
            return
        if typ.split("[")[0].upper() not in ELEMENTARY:
            raise ProgramError(f"{where}: unknown type {typ} for {v.name}")
        if v.init is not None and isinstance(v.init, dict):
            raise ProgramError(f"{where}: structure initialiser on {typ}, which is not a FB")
        self.add_tag(Tag(path, v.name, typ, v.section, _io_class(v), owner, pou.name if pou else "",
                         v.addr, v.comment, _const(v.init, where), v.line, pou.file if pou else "",
                         constant=(v.qualifier or "").upper() == "CONSTANT"))

    def _pou(self, name: str) -> Pou:
        pou = self.s.pou(name)
        if pou is None:                   # instantiate() only makes instances of known POUs
            raise ProgramError(f"no POU {name}")
        return pou

    # name resolution
    def resolve(self, names: tuple[str, ...], pou: Pou, inst: str, line: int) -> str:
        first = names[0]
        v = pou.var(first)
        base: str | None = None
        if v is not None and v.section != "VAR_EXTERNAL":
            base = f"{inst}.{v.name}"
        else:
            for g in self.s.globals:
                if g.name.lower() == first.lower():
                    base = g.name
            if base is None:
                raise ProgramError(f"{pou.file}:{line}: unknown variable {'.'.join(names)} in {pou.name}")
        path = ".".join((base, *names[1:]))
        hit = self.p._lower.get(path.lower())
        if hit is None:
            raise ProgramError(f"{pou.file}:{line}: unknown variable {'.'.join(names)} in {pou.name}")
        return hit

    def rexpr(self, e, pou: Pou, inst: str, line: int):
        k = e[0]
        if k == "ref":
            path = self.resolve(e[1], pou, inst, line)
            if path not in self.p.tags:
                raise ProgramError(f"{pou.file}:{line}: {'.'.join(e[1])} is a FB instance, not a value")
            return ("ref", path)
        if k in ("not", "neg"):
            return (k, self.rexpr(e[1], pou, inst, line))
        if k == "bin":
            return ("bin", e[1], self.rexpr(e[2], pou, inst, line), self.rexpr(e[3], pou, inst, line))
        if k == "call":
            if e[1] not in X.FUNCTIONS:
                raise ProgramError(f"{pou.file}:{line}: function {e[1]} is not supported")
            least, most = X.ARITY[e[1]]
            n = len(e[2])
            if n < least or (most is not None and n > most):
                want = f"{least}" if least == most else f"at least {least}" if most is None else f"{least}-{most}"
                raise ProgramError(f"{pou.file}:{line}: {e[1]} takes {want} arguments, not {n}")
            k0 = e[2][0]
            if e[1] == "MUX" and k0[0] == "lit" and not 0 <= k0[1] < n - 1:
                raise ProgramError(f"{pou.file}:{line}: MUX selector {k0[1]} is out of range 0..{n - 2}")
            return ("call", e[1], tuple(self.rexpr(a, pou, inst, line) for a in e[2]))
        return e

    def _pin_dir(self, ins: Instance, path: str) -> str:
        """'in', 'out' or '' (internal) for a member of a FB instance, as seen by its caller."""
        t = self.p.tags.get(path)
        if t is None or t.owner != ins.path:
            return ""
        if ins.builtin:
            spec = BUILTINS[ins.type]
            return "in" if t.name in spec["in"] else "out" if t.name in spec["out"] else ""
        return {"VAR_INPUT": "in", "VAR_IN_OUT": "in", "VAR_OUTPUT": "out"}.get(t.section, "")

    def _unwritable(self, path: str, inst: str) -> str:
        """Why the code of instance `inst` may not assign `path` ('' when it may)."""
        t = self.p.tags[path]
        if t.constant:
            return "it is a CONSTANT"
        ins = self.p.instances.get(t.owner) if t.owner else None
        if ins is None or t.owner == inst:
            return ""
        if self._pin_dir(ins, path) != "in":     # from outside, only a FB's inputs may be set
            return f"it is not an input of {ins.type}"
        return ""

    def compile(self, body, pou: Pou, inst: str, ids: dict) -> list:
        out: list = []
        for st in body:
            sid = f"{inst}@{st.line}"
            ids[sid] = ids.get(sid, 0) + 1
            if ids[sid] > 1:
                sid = f"{sid}#{ids[sid]}"
            if isinstance(st, Assign):
                tag = self.resolve(st.target, pou, inst, st.line)
                if tag not in self.p.tags:
                    raise ProgramError(f"{pou.file}:{st.line}: cannot assign to {'.'.join(st.target)}")
                why_not = self._unwritable(tag, inst)
                if why_not:
                    raise ProgramError(f"{pou.file}:{st.line}: cannot assign to {'.'.join(st.target)}: {why_not}")
                out.append(RAssign(sid, tag, self.rexpr(st.expr, pou, inst, st.line), st.line))
            elif isinstance(st, FbCall):
                ipath = self.resolve(st.target, pou, inst, st.line)
                ins = self.p.instances.get(ipath)
                if ins is None:
                    raise ProgramError(f"{pou.file}:{st.line}: {'.'.join(st.target)} is not a FB instance")
                inputs, in_out = [], []
                for pin, e in st.inputs:
                    pp = self.p._lower.get(f"{ipath}.{pin}".lower())
                    if pp is None or self._pin_dir(ins, pp) != "in":
                        raise ProgramError(f"{pou.file}:{st.line}: {ins.type} has no input {pin}")
                    re = self.rexpr(e, pou, inst, st.line)
                    inputs.append((pp, re))
                    if self.p.tags[pp].section == "VAR_IN_OUT":
                        # passed by reference: the FB's value is copied back to the variable after the call
                        if not (isinstance(re, tuple) and re[0] == "ref" and re[1] in self.p.tags):
                            raise ProgramError(f"{pou.file}:{st.line}: VAR_IN_OUT {pin} of {ins.type} "
                                               "needs a variable, not an expression")
                        in_out.append((re[1], pp))
                outputs = in_out
                for pin, target in st.outputs:
                    pp = self.p._lower.get(f"{ipath}.{pin}".lower())
                    if pp is None or self._pin_dir(ins, pp) != "out":
                        raise ProgramError(f"{pou.file}:{st.line}: {ins.type} has no output {pin}")
                    outputs.append((self.resolve(target, pou, inst, st.line), pp))
                out.append(RCall(sid, ipath, ins.type, ins.builtin, inputs, outputs, st.line, st.end_line))
            elif isinstance(st, If):
                br = [(self.rexpr(c, pou, inst, st.line), self.compile(b, pou, inst, ids))
                      for c, b in st.branches]
                eb = self.compile(st.else_body, pou, inst, ids) if st.else_body is not None else None
                out.append(RIf(sid, br, eb, st.line))
            elif isinstance(st, Case):
                br = [(labels, self.compile(b, pou, inst, ids)) for labels, b in st.branches]
                eb = self.compile(st.else_body, pou, inst, ids) if st.else_body is not None else None
                out.append(RCase(sid, self.rexpr(st.selector, pou, inst, st.line), br, eb, st.line))
            elif isinstance(st, Return):
                out.append(RReturn(sid, st.line))
            elif isinstance(st, Exit):
                raise ProgramError(f"{pou.file}:{st.line}: EXIT outside a loop (loops are not supported)")
        return out

    # writes
    @staticmethod
    def _case_cond(selector, labels):
        lc = None
        for lo, hi in labels:
            if lo == hi:
                c = ("bin", "=", selector, ("lit", lo, "INT"))
            else:
                c = ("bin", "AND", ("bin", ">=", selector, ("lit", lo, "INT")),
                     ("bin", "<=", selector, ("lit", hi, "INT")))
            lc = c if lc is None else ("bin", "OR", lc, c)
        return lc

    def _ret_body(self, body):
        """The condition under which `body` runs a RETURN: None = never, TRUE = always."""
        out = None
        for st in body:
            c = self._ret_stmt(st)
            if c is None:
                continue
            out = c if out is None else ("bin", "OR", out, c)
            if c == TRUE:
                return TRUE
        return out

    def _ret_stmt(self, st):
        if isinstance(st, RReturn):
            return TRUE
        if isinstance(st, (RIf, RCase)):
            if isinstance(st, RIf):
                branches = st.branches
            else:
                branches = [(self._case_cond(st.selector, labels), b) for labels, b in st.branches]
            out, prior = None, []
            arms = branches + ([(None, st.else_body)] if st.else_body else [])
            for c, b in arms:
                r = self._ret_body(b)
                if r is not None:
                    term = X.AND(*[X.NOT(x) for x in prior], c, None if r == TRUE else r) or TRUE
                    out = term if out is None else ("bin", "OR", out, term)
                if c is not None:
                    prior.append(c)
            return out
        return None

    def walk(self, body, guard, inst: str, cond=None):
        ins = self.p.instances[inst]
        pou = self._pou(ins.type)
        text = lambda a, b: self.s.text(pou, a, b)  # noqa: E731
        for st in body:
            self._walk_stmt(st, guard, inst, cond, pou, text)
            rc = self._ret_stmt(st)          # statements after a RETURN run only when it did not
            if rc == TRUE:
                break
            if rc is not None:
                guard, cond = X.AND(guard, X.NOT(rc)), X.AND(cond, X.NOT(rc))

    def _walk_stmt(self, st, guard, inst: str, cond, pou, text):
        if isinstance(st, RAssign):
            self.p.writes.append(Write(st.id, st.tag, st.expr, guard, "assign", inst, pou.name,
                                       st.line, st.line, pou.file, text(st.line, st.line), cond=cond))
        elif isinstance(st, RIf):
            prior: list = []
            for c, b in st.branches:
                self.walk(b, X.AND(guard, *[X.NOT(x) for x in prior], c), inst, X.AND(cond, c))
                prior.append(c)
            if st.else_body:
                nots = [X.NOT(x) for x in prior]
                self.walk(st.else_body, X.AND(guard, *nots), inst, X.AND(cond, *nots))
        elif isinstance(st, RCase):
            prior = []
            for labels, b in st.branches:
                lc = self._case_cond(st.selector, labels)
                self.walk(b, X.AND(guard, *[X.NOT(x) for x in prior], lc), inst, X.AND(cond, lc))
                prior.append(lc)
            if st.else_body:
                nots = [X.NOT(x) for x in prior]
                self.walk(st.else_body, X.AND(guard, *nots), inst, X.AND(cond, *nots))
        elif isinstance(st, RCall):
            line_text = text(st.line, st.end_line)
            for pin, e in st.inputs:
                self.p.writes.append(Write(f"{st.id}:{pin.rsplit('.', 1)[1]}", pin, e, guard, "fbin",
                                           inst, pou.name, st.line, st.end_line, pou.file, line_text,
                                           cond=cond))
            if st.builtin:
                for pin, e in builtin_logic(st.fbtype, st.inst).items():
                    self.p.writes.append(Write(f"{st.id}:{st.fbtype}.{pin}", f"{st.inst}.{pin}", e, guard,
                                               "builtin", st.inst, st.fbtype, st.line, st.line, pou.file,
                                               line_text, fb=st.fbtype, pin=pin, cond=cond))
            else:
                where = f"{pou.file}:{st.line}"
                if st.inst in self._called:
                    raise ProgramError(f"{where}: {st.inst} is already called at {self._called[st.inst]}; "
                                       "PLC Tracer needs one call per FB instance")
                self._called[st.inst] = where
                self.walk(self.p.bodies[st.inst], guard, st.inst, cond)
            for target, src in st.outputs:
                self.p.writes.append(Write(f"{st.id}:=>{target}", target, ("ref", src), guard, "fbout",
                                           inst, pou.name, st.line, st.line, pou.file, line_text, cond=cond))

    def build(self, programs: list[str] | None) -> Program:
        for g in self.s.globals:
            self.add_var(g, "", None)
        progs = [p for p in self.s.pous.values() if p.kind == "PROGRAM"]
        if programs:
            byname = {p.name.lower(): p for p in progs}
            try:
                progs = [byname[n.lower()] for n in programs]
            except KeyError as e:
                raise ProgramError(f"no PROGRAM {e.args[0]}") from None
        if not progs:
            raise ProgramError("no PROGRAM found")
        for pou in progs:
            self.instantiate(pou, pou.name, None)
            self.p.programs.append(pou.name)
        for path, ins in list(self.p.instances.items()):
            if not ins.builtin:
                pou = self._pou(ins.type)
                self.p.bodies[path] = self.compile(pou.body, pou, path, {})
        for prog in self.p.programs:
            self.walk(self.p.bodies[prog], None, prog)
        return self.p


def build(source: Source, programs: list[str] | None = None) -> Program:
    return _Builder(source).build(programs)
