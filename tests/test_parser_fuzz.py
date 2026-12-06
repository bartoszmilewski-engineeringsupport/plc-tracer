"""Parser and compiler robustness: corrupted Structured Text must give a descriptive error with its
file and line (StParseError, ProgramError), never a crash inside the parser, the builder or the engine.

The exact cases pin the line and column of each error. The fuzz test mutates the demo program
(deletes, duplicates or swaps a token, inserts a character, cuts the file short) and accepts only two
outcomes: a clean error, or a program that builds and then runs."""
import re
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from plctrace.program import ProgramError, build
from plctrace.sim.engine import Engine
from plctrace.st.parser import StParseError, parse_text

LINE_ST = (Path(__file__).parents[1] / "demo" / "line" / "line.st").read_text(encoding="utf-8")
H = "PROGRAM P\nVAR x : INT; y : INT; END_VAR\n"


@pytest.mark.parametrize("src, line, col, words", [
    (H + "x := 1\ny := 2;\nEND_PROGRAM", 4, 1, "Unexpected token"),            # missing semicolon
    (H + "x := INT#99999;\nEND_PROGRAM", 3, 6, "INT#99999 is outside INT"),      # literal wider than INT
    (H + "x := SINT#-129;\nEND_PROGRAM", 3, 6, "outside SINT"),
    (H + "x := 1;\n  y := T#5;\nEND_PROGRAM", 4, 8, "bad TIME literal"),          # TIME needs a unit
    (H + "x := BOOL#2;\nEND_PROGRAM", 3, 6, "bad BOOL literal"),
    (H + "x := 16#XYZ;\nEND_PROGRAM", 3, 8, "No terminal matches"),
    (H + "x := 8#9;\nEND_PROGRAM", 3, 7, "No terminal matches"),
    (H + "IF x > 1 THEN\n  y := 2;\nEND_PROGRAM", 5, 1, "END_PROGRAM"),          # missing END_IF
    (H + "x := 1 2;\nEND_PROGRAM", 3, 8, "Unexpected token"),
    (H + "1 := x;\nEND_PROGRAM", 3, 1, "Unexpected token"),                      # assignment to a literal
    ("PROGRAM P\nVAR x : INT;\nx := 1;\nEND_PROGRAM", 3, 4, "Unexpected token"),  # missing END_VAR
])
def test_syntax_errors_point_at_the_exact_line_and_column(src, line, col, words):
    with pytest.raises(StParseError) as e:
        parse_text(src, "f.st")
    assert (e.value.file, e.value.line, e.value.column) == ("f.st", line, col)
    assert words in str(e.value) and str(e.value).startswith(f"f.st:{line}:{col}:")


@pytest.mark.parametrize("src, msg", [
    (H + "z := 1;\nEND_PROGRAM", "f.st:3: unknown variable z in P"),
    ("", "no PROGRAM found"),
])
def test_semantic_errors_name_the_file_and_line(src, msg):
    with pytest.raises(ProgramError, match=re.escape(msg)):
        build(parse_text(src, "f.st"))


# A-19: an unknown type name was accepted; `x : BOOOL` then behaved as an integer starting at 0
@pytest.mark.parametrize("decl", ["x : FOO;", "x : BOOOL;", "x : INTT;", "x : REAL_;"])
def test_a19_unknown_type_is_a_compile_error(decl):
    with pytest.raises(ProgramError, match=r"f\.st:2: unknown type"):
        build(parse_text(f"PROGRAM P\nVAR {decl} END_VAR\nEND_PROGRAM", "f.st"))


@pytest.mark.parametrize("typ", ["BOOL", "bool", "SINT", "INT", "DINT", "LINT", "USINT", "UINT", "UDINT", "ULINT",
                                 "BYTE", "WORD", "DWORD", "LWORD", "REAL", "LREAL", "TIME", "LTIME", "STRING",
                                 "STRING[10]", "TON", "ctu"])
def test_every_supported_type_is_still_accepted(typ):
    build(parse_text(f"PROGRAM P\nVAR x : {typ}; END_VAR\nEND_PROGRAM", "f.st"))


# --- fuzzing -----------------------------------------------------------------------------------

TOKENS = re.findall(r"\s+|[A-Za-z_][A-Za-z0-9_]*(?:#[A-Za-z0-9_.#+-]+)?|\d[\d_.]*|:=|=>|<>|<=|>=|\(\*|\*\)|.", LINE_ST)


@st.composite
def mutated(draw):
    toks = list(TOKENS)
    for _ in range(draw(st.integers(1, 3))):
        if not toks:
            break
        i = draw(st.integers(0, len(toks) - 1))
        kind = draw(st.sampled_from(["delete", "duplicate", "swap", "insert", "truncate"]))
        if kind == "delete":
            del toks[i]
        elif kind == "duplicate":
            toks.insert(i, toks[i])
        elif kind == "swap" and i + 1 < len(toks):
            toks[i], toks[i + 1] = toks[i + 1], toks[i]
        elif kind == "insert":
            toks.insert(i, draw(st.sampled_from(list(";:=()#.,*\"'{}[]0Aé\t") + ["END_IF", "THEN", "T#", "16#"])))
        elif kind == "truncate":
            toks = toks[:i]
    return "".join(toks)


@settings(max_examples=300, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(mutated())
def test_corrupted_programs_fail_cleanly_or_run(src):
    n_lines = src.count("\n") + 1
    try:
        program = build(parse_text(src, "line.st"))
    except StParseError as e:
        assert e.file == "line.st" and 1 <= e.line <= n_lines + 1
        return
    except ProgramError as e:
        assert str(e)
        return
    engine = Engine(program)            # it built: it must also run (runtime errors are faults, not crashes)
    for _ in range(3):
        engine.scan(20)
