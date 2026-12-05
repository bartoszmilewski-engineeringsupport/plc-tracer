"""Expression helpers: evaluate, list references, print as Structured Text.

Resolved expressions use ('ref', 'Line.C3.Run'), a full path string, where the parser
produces ('ref', ('C3', 'Run')). Everything else is the same tuple form as in st.model.
"""

from __future__ import annotations

from typing import Any, Callable, Iterator

Expr = tuple

_PREC = {"OR": 1, "XOR": 2, "AND": 3, "=": 4, "<>": 4, "<": 5, ">": 5, "<=": 5, ">=": 5,
         "+": 6, "-": 6, "*": 7, "/": 7, "MOD": 7}


def refs(e: Expr) -> Iterator[str]:
    """Every variable path an expression reads, in order, with repeats."""
    k = e[0]
    if k == "ref":
        yield e[1]
    elif k in ("not", "neg"):
        yield from refs(e[1])
    elif k == "bin":
        yield from refs(e[2])
        yield from refs(e[3])
    elif k == "call":
        for a in e[2]:
            yield from refs(a)


def unique_refs(e: Expr | None) -> list[str]:
    if e is None:
        return []
    return list(dict.fromkeys(refs(e)))


def negated_refs(e: Expr, neg: bool = False) -> Iterator[tuple[str, bool]]:
    """(path, negated) for each reference: negated when it sits under an odd number of NOTs."""
    k = e[0]
    if k == "ref":
        yield e[1], neg
    elif k == "not":
        yield from negated_refs(e[1], not neg)
    elif k == "neg":
        yield from negated_refs(e[1], neg)
    elif k == "bin":
        yield from negated_refs(e[2], neg)
        yield from negated_refs(e[3], neg)
    elif k == "call":
        for a in e[2]:
            yield from negated_refs(a, neg)


def AND(*es: Expr | None) -> Expr | None:
    parts = [e for e in es if e is not None]
    if not parts:
        return None
    out = parts[0]
    for p in parts[1:]:
        out = ("bin", "AND", out, p)
    return out


def NOT(e: Expr) -> Expr:
    if e[0] == "not":
        return e[1]
    if e[0] == "lit" and e[2] == "BOOL":
        return ("lit", not e[1], "BOOL")
    return ("not", e)


# --- evaluation ---------------------------------------------------------------

def _limit(mn, x, mx):
    return max(mn, min(x, mx))


FUNCTIONS: dict[str, Callable[..., Any]] = {
    "MAX": max,
    "MIN": min,
    "ABS": abs,
    "LIMIT": _limit,
    "SEL": lambda g, a, b: b if g else a,
    "MUX": lambda k, *xs: xs[int(k)],
    "BOOL_TO_INT": int,
    "INT_TO_BOOL": bool,
    "INT_TO_REAL": float,
    "REAL_TO_INT": lambda x: int(round(x)),
    "TRUNC": int,
}


def evaluate(e: Expr, get: Callable[[str], Any], functions=None) -> Any:
    k = e[0]
    if k == "lit":
        return e[1]
    if k == "ref":
        return get(e[1])
    if k == "not":
        v = evaluate(e[1], get, functions)
        return (not v) if isinstance(v, bool) else ~v
    if k == "neg":
        return -evaluate(e[1], get, functions)
    if k == "bin":
        op = e[1]
        a = evaluate(e[2], get, functions)
        if op == "AND" and isinstance(a, bool) and not a:
            return False
        if op == "OR" and isinstance(a, bool) and a:
            return True
        b = evaluate(e[3], get, functions)
        return _binop(op, a, b)
    if k == "call":
        fn = (functions or {}).get(e[1]) or FUNCTIONS.get(e[1])
        if fn is None:
            raise KeyError(f"unknown function {e[1]}")
        return fn(*[evaluate(a, get, functions) for a in e[2]])
    raise ValueError(f"bad expression {e!r}")


def _binop(op, a, b):
    if op == "AND":
        return (a and b) if isinstance(a, bool) else a & b
    if op == "OR":
        return (a or b) if isinstance(a, bool) else a | b
    if op == "XOR":
        return (a != b) if isinstance(a, bool) else a ^ b
    if op == "=":
        return a == b
    if op == "<>":
        return a != b
    if op == "<":
        return a < b
    if op == ">":
        return a > b
    if op == "<=":
        return a <= b
    if op == ">=":
        return a >= b
    if op == "+":
        return a + b
    if op == "-":
        return a - b
    if op == "*":
        return a * b
    if op == "/":
        if isinstance(a, int) and isinstance(b, int):
            return 0 if b == 0 else int(a / b)
        return a / b
    if op == "MOD":
        return 0 if b == 0 else a - b * int(a / b)    # IEC: sign of the dividend
    raise ValueError(op)


# --- printing -----------------------------------------------------------------

def fmt_lit(value, typ) -> str:
    if typ == "BOOL":
        return "TRUE" if value else "FALSE"
    if typ == "TIME":
        ms = int(value)
        if ms % 1000 == 0:
            return f"T#{ms // 1000}S"
        return f"T#{ms}MS"
    if typ == "STRING":
        return f"'{value}'"
    return str(value)


def to_st(e: Expr | None, short: Callable[[str], str] | None = None, prec: int = 0) -> str:
    """Print an expression as Structured Text. `short` shortens reference paths."""
    if e is None:
        return "TRUE"
    k = e[0]
    if k == "lit":
        return fmt_lit(e[1], e[2])
    if k == "ref":
        p = e[1] if isinstance(e[1], str) else ".".join(e[1])
        return short(p) if short else p
    if k == "not":
        return "NOT " + to_st(e[1], short, 8)
    if k == "neg":
        return "-" + to_st(e[1], short, 8)
    if k == "call":
        return f"{e[1]}({', '.join(to_st(a, short) for a in e[2])})"
    if k == "bin":
        p = _PREC[e[1]]
        s = f"{to_st(e[2], short, p)} {e[1]} {to_st(e[3], short, p + 1)}"
        return f"({s})" if p < prec else s
    raise ValueError(f"bad expression {e!r}")
