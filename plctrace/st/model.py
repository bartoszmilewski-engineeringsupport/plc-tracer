"""Parsed Structured Text: POUs, variables and statements.

Expressions are plain tuples so they are easy to walk, compare and turn into JSON:

    ('lit', value, type)          type: BOOL, INT, REAL, TIME (value in ms), STRING
    ('ref', ('C1', 'Run'))        a variable, possibly a member of an FB instance
    ('not', e)                    boolean NOT
    ('neg', e)                    arithmetic minus
    ('bin', op, a, b)             op: OR XOR AND = <> < > <= >= + - * / MOD
    ('call', name, (args...))     function call with positional arguments
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

Expr = tuple

SECTIONS = ("VAR_INPUT", "VAR_OUTPUT", "VAR_IN_OUT", "VAR", "VAR_TEMP", "VAR_EXTERNAL", "VAR_GLOBAL")


@dataclass
class Var:
    name: str
    type: str
    section: str
    addr: str | None = None
    init: Any = None          # an Expr, or a dict of field -> Expr for an FB instance
    comment: str = ""
    line: int = 0
    qualifier: str | None = None


@dataclass
class Stmt:
    line: int
    end_line: int


@dataclass
class Assign(Stmt):
    target: tuple[str, ...]
    expr: Expr


@dataclass
class FbCall(Stmt):
    target: tuple[str, ...]
    inputs: list[tuple[str, Expr]] = field(default_factory=list)
    outputs: list[tuple[str, tuple[str, ...]]] = field(default_factory=list)


@dataclass
class If(Stmt):
    branches: list[tuple[Expr, list[Stmt]]]
    else_body: list[Stmt] | None = None


@dataclass
class Case(Stmt):
    selector: Expr
    branches: list[tuple[list[tuple[int, int]], list[Stmt]]]
    else_body: list[Stmt] | None = None


@dataclass
class Return(Stmt):
    pass


@dataclass
class Exit(Stmt):
    pass


@dataclass
class Pou:
    kind: str                 # PROGRAM, FUNCTION_BLOCK, FUNCTION
    name: str
    vars: list[Var]
    body: list[Stmt]
    line: int = 0
    end_line: int = 0
    ret_type: str | None = None
    file: str = ""

    def var(self, name: str) -> Var | None:
        low = name.lower()
        for v in self.vars:
            if v.name.lower() == low:
                return v
        return None


@dataclass
class Source:
    """Everything parsed from one or more .st files."""

    pous: dict[str, Pou] = field(default_factory=dict)      # key: lower-case name
    globals: list[Var] = field(default_factory=list)
    files: dict[str, list[str]] = field(default_factory=dict)  # file -> source lines

    def pou(self, name: str) -> Pou | None:
        return self.pous.get(name.lower())

    def text(self, pou: Pou, line: int, end_line: int) -> str:
        lines = self.files.get(pou.file, [])
        return "\n".join(lines[line - 1:end_line]).strip()
