"""Expression helpers: evaluate, list references, print as Structured Text.

Resolved expressions use ('ref', 'Line.C3.Run'), a full path string, where the parser
produces ('ref', ('C3', 'Run')). Everything else is the same tuple form as in st.model.
"""

from __future__ import annotations

import math
from typing import Any
from collections.abc import Callable, Iterator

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

class EvalError(ArithmeticError):
    """An expression with no defined value (x / 0, a conversion out of range, ...)."""


INT_RANGE = {"SINT": (-2**7, 2**7 - 1), "INT": (-2**15, 2**15 - 1), "DINT": (-2**31, 2**31 - 1),
             "LINT": (-2**63, 2**63 - 1), "USINT": (0, 2**8 - 1), "UINT": (0, 2**16 - 1),
             "UDINT": (0, 2**32 - 1), "ULINT": (0, 2**64 - 1), "BYTE": (0, 2**8 - 1),
             "WORD": (0, 2**16 - 1), "DWORD": (0, 2**32 - 1), "LWORD": (0, 2**64 - 1)}


def _to_int(fn: str, x, typ: str, rnd: bool) -> int:
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        raise EvalError(f"{fn}: {x!r} is not a number")
    if isinstance(x, float) and not math.isfinite(x):
        raise EvalError(f"{fn}: {x} has no {typ} value")
    v = int(round(x)) if rnd else int(x)
    lo, hi = INT_RANGE[typ]
    if not lo <= v <= hi:
        raise EvalError(f"{fn}: {x} is outside {typ} ({lo}..{hi})")
    return v


def _bool_to_int(x) -> int:
    if not isinstance(x, bool):
        raise EvalError(f"BOOL_TO_INT: {x!r} is not a BOOL")
    return int(x)


def _int_to_bool(x) -> bool:
    if isinstance(x, bool) or not isinstance(x, int):
        raise EvalError(f"INT_TO_BOOL: {x!r} is not an integer")
    return x != 0                       # 0 is FALSE, any other value TRUE


def _int_to_real(x) -> float:
    if isinstance(x, bool) or not isinstance(x, int):
        raise EvalError(f"INT_TO_REAL: {x!r} is not an integer")
    return float(x)


def _nums(fn: str, *xs):
    for x in xs:
        if isinstance(x, bool) or not isinstance(x, (int, float)):
            raise EvalError(f"{fn}: {x!r} is not a number")
    return xs


def _limit(mn, x, mx):
    _nums("LIMIT", mn, x, mx)
    return max(mn, min(x, mx))           # MN > MX gives MN (IEC leaves it open)


def _sel(g, a, b):
    if not isinstance(g, bool):
        raise EvalError(f"SEL: the selector {g!r} is not a BOOL")
    return b if g else a


def _mux(k, *xs):
    if isinstance(k, bool) or not isinstance(k, int):
        raise EvalError(f"MUX: the selector {k!r} is not an integer")
    return xs[max(0, min(k, len(xs) - 1))]   # out of range: the nearest input (IEC leaves it open)


FUNCTIONS: dict[str, Callable[..., Any]] = {
    "MAX": lambda *xs: max(_nums("MAX", *xs)),
    "MIN": lambda *xs: min(_nums("MIN", *xs)),
    "ABS": lambda x: abs(_nums("ABS", x)[0]),
    "LIMIT": _limit,
    "SEL": _sel,
    "MUX": _mux,
    "BOOL_TO_INT": _bool_to_int,
    "INT_TO_BOOL": _int_to_bool,
    "INT_TO_REAL": _int_to_real,
    "REAL_TO_INT": lambda x: _to_int("REAL_TO_INT", x, "INT", True),   # Python round: ties to even
    "TRUNC": lambda x: _to_int("TRUNC", x, "DINT", False),
}


# number of arguments: (least, most); None = no upper limit
ARITY: dict[str, tuple[int, int | None]] = {
    "MAX": (2, None), "MIN": (2, None), "ABS": (1, 1), "LIMIT": (3, 3), "SEL": (3, 3), "MUX": (2, None),
    "BOOL_TO_INT": (1, 1), "INT_TO_BOOL": (1, 1), "INT_TO_REAL": (1, 1), "REAL_TO_INT": (1, 1), "TRUNC": (1, 1),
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
    if op in ("AND", "OR", "XOR") and isinstance(a, bool) != isinstance(b, bool):
        raise EvalError(f"{op} of a BOOL and a number ({a!r}, {b!r})")
    r = _binop2(op, a, b)
    if isinstance(r, float) and not math.isfinite(r):
        raise EvalError(f"REAL overflow: {a!r} {op} {b!r}")
    return r


def _binop2(op, a, b):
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
        if b == 0:
            raise EvalError(f"division by zero: {a!r} / 0")
        if isinstance(a, int) and isinstance(b, int):
            return _idiv(a, b)
        return a / b
    if op == "MOD":
        if not (isinstance(a, int) and isinstance(b, int)):
            raise EvalError(f"MOD needs integers, not {a!r} MOD {b!r}")
        if b == 0:
            raise EvalError(f"division by zero: {a!r} MOD 0")
        return a - b * _idiv(a, b)    # IEC: the sign of the dividend
    raise ValueError(op)


# --- printing -----------------------------------------------------------------

def _idiv(a: int, b: int) -> int:
    """Integer division truncating toward zero, exact for 64-bit values (a / b goes through float)."""
    q = abs(a) // abs(b)
    return q if (a < 0) == (b < 0) else -q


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
    if isinstance(value, float):
        r = repr(value)                     # ST needs a digit after the point: 1e-07 -> 1.0e-07
        mant, _, exp = r.partition("e")
        if "." not in mant and mant.lstrip("-").isdigit():
            mant += ".0"
        return mant + ("e" + exp if exp else "")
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
        level = _PREC[e[1]]
        s = f"{to_st(e[2], short, level)} {e[1]} {to_st(e[3], short, level + 1)}"
        return f"({s})" if level < prec else s
    raise ValueError(f"bad expression {e!r}")
