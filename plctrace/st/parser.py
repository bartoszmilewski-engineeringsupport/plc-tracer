"""Structured Text parser (Lark, LALR) producing plctrace.st.model objects."""

from __future__ import annotations

import os
import re
from fractions import Fraction
from functools import lru_cache
from pathlib import Path

from lark import Lark, Token, Transformer, v_args
from lark.exceptions import UnexpectedInput, VisitError

from ..expr import INT_RANGE
from .model import Assign, Case, Exit, FbCall, If, Pou, Return, Source, Var

_GRAMMAR = Path(__file__).with_name("grammar.lark")

_TIME_PART = re.compile(r"(\d+(?:\.\d+)?)(ms|us|ns|d|h|m|s)", re.I)
_TIME_MS: dict[str, int | Fraction] = {"d": 86_400_000, "h": 3_600_000, "m": 60_000, "s": 1000, "ms": 1,
            "us": Fraction(1, 1000), "ns": Fraction(1, 1_000_000)}
_TRAILING_COMMENT = re.compile(r";\s*(?:\(\*(.*?)\*\)|//(.*))\s*$")


class StParseError(ValueError):
    def __init__(self, file: str, line: int, column: int, message: str):
        super().__init__(f"{file}:{line}:{column}: {message}")
        self.file, self.line, self.column = file, line, column


@lru_cache(maxsize=1)
def _lark() -> Lark:
    return Lark(_GRAMMAR.read_text(encoding="utf-8"), parser="lalr", propagate_positions=True)


def parse_time(text: str) -> int:
    """T#1m30s -> 90000 (ms). Underscores are allowed, as in T#1_500ms."""
    body = text.split("#", 1)[1].replace("_", "").lower()
    neg = body.startswith("-")
    body = body.lstrip("+-")
    total, pos = Fraction(0), 0            # exact: T#1.005s is 1005 ms, not 1004.999...
    for m in _TIME_PART.finditer(body):
        if m.start() != pos:
            raise ValueError(f"bad TIME literal {text!r}")
        total += Fraction(m.group(1)) * _TIME_MS[m.group(2).lower()]
        pos = m.end()
    if pos != len(body) or not body:
        raise ValueError(f"bad TIME literal {text!r}")
    return -int(total) if neg else int(total)


def _parse_int(text: str) -> int:
    t = text.replace("_", "")
    if t.startswith("16#"):
        return int(t[3:], 16)
    if t.startswith("2#"):
        return int(t[2:], 2)
    if t.startswith("8#"):
        return int(t[2:], 8)
    return int(t)


class _Build(Transformer):
    def __init__(self, lines: list[str]):
        super().__init__()
        self.lines = lines

    # --- terminals -------------------------------------------------------
    def NAME(self, tok):
        return str(tok)

    # --- literals and expressions ---------------------------------------
    def literal(self, ch):
        tok: Token = ch[0]
        s = str(tok)
        kind = tok.type
        if kind == "BOOL_LIT":
            return ("lit", s.upper() == "TRUE", "BOOL")
        if kind == "TIME_LIT":
            return ("lit", parse_time(s), "TIME")
        if kind == "REAL_LIT":
            return ("lit", float(s.replace("_", "")), "REAL")
        if kind == "INT_LIT":
            v = _parse_int(s)
            if v > INT_RANGE["ULINT"][1]:
                raise ValueError(f"integer literal {s} is larger than any integer type (ULINT)")
            return ("lit", v, "INT")
        if kind == "STRING_LIT":
            return ("lit", s[1:-1], "STRING")
        if kind == "TYPED_LIT":
            typ, val = s.split("#", 1)
            typ = typ.upper()
            if typ == "BOOL":
                if val.upper() not in ("0", "1", "TRUE", "FALSE"):
                    raise ValueError(f"bad BOOL literal {s!r}")
                return ("lit", val.upper() in ("1", "TRUE"), "BOOL")
            if typ in ("REAL", "LREAL"):
                return ("lit", float(val), "REAL")
            v = _parse_int(val)
            lo, hi = INT_RANGE.get(typ, INT_RANGE["LINT"])
            if not lo <= v <= hi:
                raise ValueError(f"{s} is outside {typ} ({lo}..{hi})")
            return ("lit", v, "INT")
        raise ValueError(f"unknown literal {s!r}")

    def ref(self, ch):
        return ("ref", tuple(ch))

    def call(self, ch):
        return ("call", ch[0].upper(), tuple(ch[1:]))

    def or_(self, ch):
        return ("bin", "OR", ch[0], ch[1])

    def xor_(self, ch):
        return ("bin", "XOR", ch[0], ch[1])

    def and_(self, ch):
        return ("bin", "AND", ch[0], ch[1])

    def cmp(self, ch):
        return ("bin", str(ch[1]), ch[0], ch[2])

    def arith(self, ch):
        return ("bin", str(ch[1]), ch[0], ch[2])

    def mod_(self, ch):
        return ("bin", "MOD", ch[0], ch[1])

    def not_(self, ch):
        return ("not", ch[0])

    def sign(self, ch):
        if str(ch[0]) == "+":
            return ch[1]
        inner = ch[1]
        if inner[0] == "lit" and inner[2] in ("INT", "REAL", "TIME"):
            return ("lit", -inner[1], inner[2])
        return ("neg", inner)

    # --- declarations ------------------------------------------------------
    def name_list(self, ch):
        return list(ch)

    def location(self, ch):
        return ("at", str(ch[0]).upper())

    def type_spec(self, ch):
        if len(ch) == 2:
            return f"{ch[0].upper()}[{ch[1]}]"
        return ch[0].upper() if ch[0].upper() in _ELEMENTARY else ch[0]

    def field_init(self, ch):
        return (ch[0], ch[1])

    def struct_init(self, ch):
        return dict(ch)

    def var_qual(self, ch):
        return ("qual", str(ch[0]).upper())

    @v_args(meta=True)
    def var_decl(self, meta, ch):
        names, rest = ch[0], ch[1:]
        addr = None
        if rest and isinstance(rest[0], tuple) and rest[0][0] == "at":
            addr = rest[0][1]
            rest = rest[1:]
        typ = rest[0]
        init = rest[1] if len(rest) > 1 else None
        comment = ""
        m = _TRAILING_COMMENT.search(self.lines[meta.end_line - 1])
        if m:
            comment = (m.group(1) or m.group(2) or "").strip()
        return [Var(n, typ, "", addr, init, comment, meta.line) for n in names]

    def var_block(self, ch):
        section = str(ch[0]).upper()
        qual = None
        out: list[Var] = []
        for item in ch[1:]:
            if isinstance(item, tuple) and item[0] == "qual":
                qual = item[1]
            else:
                out.extend(item)
        for v in out:
            v.section = section
            v.qualifier = qual
        return ("vars", section, out)

    # --- statements --------------------------------------------------------
    def stmt_list(self, ch):
        return [c for c in ch if c is not None and not isinstance(c, Token)]

    @v_args(meta=True)
    def assign(self, meta, ch):
        return Assign(meta.line, meta.end_line, ch[0][1], ch[1])

    def param_in(self, ch):
        return ("in", ch[0], ch[1])

    def param_out(self, ch):
        return ("out", ch[0], ch[1][1])

    @v_args(meta=True)
    def fb_call(self, meta, ch):
        call = FbCall(meta.line, meta.end_line, ch[0][1])
        for p in ch[1:]:
            if p[0] == "in":
                call.inputs.append((p[1], p[2]))
            else:
                call.outputs.append((p[1], p[2]))
        return call

    def elsif_clause(self, ch):
        return ("elsif", ch[0], ch[1])

    def else_clause(self, ch):
        return ("else", ch[0])

    @v_args(meta=True)
    def if_stmt(self, meta, ch):
        branches = [(ch[0], ch[1])]
        else_body = None
        for c in ch[2:]:
            if c[0] == "elsif":
                branches.append((c[1], c[2]))
            else:
                else_body = c[1]
        return If(meta.line, meta.end_line, branches, else_body)

    def signed_int(self, ch):
        if len(ch) == 2:
            v = _parse_int(str(ch[1]))
            return -v if str(ch[0]) == "-" else v
        return _parse_int(str(ch[0]))

    def case_label(self, ch):
        return (ch[0], ch[1] if len(ch) > 1 else ch[0])

    def case_elem(self, ch):
        return (list(ch[:-1]), ch[-1])

    @v_args(meta=True)
    def case_stmt(self, meta, ch):
        selector, rest = ch[0], ch[1:]
        else_body = None
        if rest and isinstance(rest[-1], tuple) and rest[-1][0] == "else":
            else_body = rest[-1][1]
            rest = rest[:-1]
        return Case(meta.line, meta.end_line, selector, list(rest), else_body)

    @v_args(meta=True)
    def return_stmt(self, meta, ch):
        return Return(meta.line, meta.end_line)

    @v_args(meta=True)
    def exit_stmt(self, meta, ch):
        return Exit(meta.line, meta.end_line)

    # --- POUs --------------------------------------------------------------
    def _pou(self, kind, meta, name, parts, ret_type=None):
        vars_: list[Var] = []
        body = []
        for p in parts:
            if isinstance(p, tuple) and p[0] == "vars":
                vars_.extend(p[2])
            elif isinstance(p, list):
                body = p
        return Pou(kind, name, vars_, body, meta.line, meta.end_line, ret_type)

    @v_args(meta=True)
    def program(self, meta, ch):
        return self._pou("PROGRAM", meta, ch[0], ch[1:])

    @v_args(meta=True)
    def function_block(self, meta, ch):
        return self._pou("FUNCTION_BLOCK", meta, ch[0], ch[1:])

    @v_args(meta=True)
    def function(self, meta, ch):
        return self._pou("FUNCTION", meta, ch[0], ch[2:], ret_type=ch[1])

    def start(self, ch):
        return ch


_ELEMENTARY = {
    "BOOL", "SINT", "INT", "DINT", "LINT", "USINT", "UINT", "UDINT", "ULINT", "BYTE", "WORD",
    "DWORD", "LWORD", "REAL", "LREAL", "TIME", "LTIME", "STRING", "WSTRING", "DATE", "TOD", "DT",
}


def parse_text(text: str, file: str = "<string>", source: Source | None = None) -> Source:
    """Parse ST source text and add its POUs and globals to `source`."""
    source = source or Source()
    lines = text.splitlines()
    try:
        tree = _lark().parse(text)
    except UnexpectedInput as e:
        raise StParseError(file, e.line, e.column, str(e).splitlines()[0]) from None
    try:
        items = _Build(lines).transform(tree)
    except VisitError as e:                 # a bad literal (T#5, INT#abc): report it with its line
        if not isinstance(e.orig_exc, ValueError):
            raise
        meta = getattr(e.obj, "meta", None)
        line = getattr(e.obj, "line", None) or getattr(meta, "line", None) or 1
        col = getattr(e.obj, "column", None) or getattr(meta, "column", None) or 1
        raise StParseError(file, line, col, str(e.orig_exc)) from None
    for item in items:
        if isinstance(item, Pou):
            item.file = file
            key = item.name.lower()
            if key in source.pous:
                raise StParseError(file, item.line, 1, f"{item.name} is defined twice")
            source.pous[key] = item
        elif isinstance(item, tuple) and item[0] == "vars":
            if item[1] != "VAR_GLOBAL":
                raise StParseError(file, item[2][0].line if item[2] else 1, 1,
                                   f"{item[1]} outside a POU")
            source.globals.extend(item[2])
    source.files[file] = lines
    return source


def _file_name(p: Path, root: str | Path | None) -> str:
    """p relative to root, without following links (a linked .st file keeps the name it has in the
    folder); the bare file name if p is not under root (another drive, say)."""
    if root is None:
        return p.as_posix()
    rel = Path(os.path.relpath(os.path.abspath(p), os.path.abspath(root))) if _same_drive(p, root) else None
    return rel.as_posix() if rel is not None and ".." not in rel.parts else p.name


def _same_drive(a, b) -> bool:
    return os.path.splitdrive(os.path.abspath(a))[0].lower() == os.path.splitdrive(os.path.abspath(b))[0].lower()


def parse_files(paths, root: str | Path | None = None) -> Source:
    """Parse the files into one Source. With `root`, each file is named relative to it (line.st), so
    errors, the graph and the exported web data do not depend on where the folder is."""
    source = Source()
    for p in paths:
        p = Path(p)
        parse_text(p.read_text(encoding="utf-8"), _file_name(p, root), source)
    return source
