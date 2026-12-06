from pathlib import Path

import pytest

from plctrace.st.model import Assign, Case, FbCall, If
from plctrace.st.parser import StParseError, parse_files, parse_text, parse_time

DEMO = Path(__file__).parents[1] / "demo" / "line" / "line.st"


def test_time_literals():
    assert parse_time("T#1S") == 1000
    assert parse_time("t#500ms") == 500
    assert parse_time("TIME#1m30s") == 90_000
    assert parse_time("T#1.5s") == 1500
    assert parse_time("T#1_500ms") == 1500
    with pytest.raises(ValueError):
        parse_time("T#5x")


def test_demo_program_parses():
    s = parse_files([DEMO])
    assert set(s.pous) == {"fb_zone", "fb_scale", "line"}
    zone, line = s.pou("FB_Zone"), s.pou("Line")
    assert zone.kind == "FUNCTION_BLOCK" and line.kind == "PROGRAM"
    pe5 = line.var("PE5")
    assert pe5.addr == "%IX2.4" and pe5.type == "BOOL"
    assert pe5.comment == "photo-eye at the end of C5, palletiser infeed"
    jam = zone.var("JamTimer")
    assert jam.type == "TON" and jam.init == {"PT": ("lit", 8000, "TIME")}
    assert zone.var("Fault").section == "VAR_OUTPUT"


def test_statements_and_expressions():
    s = parse_text("""
PROGRAM P
VAR a, b : BOOL; n : INT := 3; t : TON; END_VAR
    a := NOT b AND (n > 2 OR n = -1) XOR TRUE;
    t(IN := a, PT := T#2S, Q => b);
    IF a THEN n := 1; ELSIF b THEN n := 2; ELSE n := n MOD 2 + 16#10; END_IF;
    CASE n OF
      1, 2: a := TRUE;
      3..5: a := FALSE;
    ELSE
      b := MAX(n, 4) > 0;
    END_CASE;
END_PROGRAM
""")
    p = s.pou("P")
    a, call, if_, case = p.body
    assert isinstance(a, Assign) and a.target == ("a",)
    assert a.expr[0:2] == ("bin", "XOR")
    assert a.expr[2] == ("bin", "AND", ("not", ("ref", ("b",))),
                         ("bin", "OR", ("bin", ">", ("ref", ("n",)), ("lit", 2, "INT")),
                          ("bin", "=", ("ref", ("n",)), ("lit", -1, "INT"))))
    assert isinstance(call, FbCall) and call.outputs == [("Q", ("b",))]
    assert isinstance(if_, If) and len(if_.branches) == 2 and if_.else_body
    assert if_.else_body[0].expr == ("bin", "+", ("bin", "MOD", ("ref", ("n",)), ("lit", 2, "INT")),
                                     ("lit", 16, "INT"))
    assert isinstance(case, Case) and case.branches[1][0] == [(3, 5)]
    assert case.else_body[0].expr[2] == ("call", "MAX", (("ref", ("n",)), ("lit", 4, "INT")))
    assert p.var("n").init == ("lit", 3, "INT")


def test_keywords_are_case_insensitive_and_names_are_not_keywords():
    s = parse_text("program p var android, notice, orbit : bool; end_var "
                   "android := notice or orbit; end_program")
    assert s.pou("p").body[0].expr == ("bin", "OR", ("ref", ("notice",)), ("ref", ("orbit",)))


def test_syntax_error_has_file_and_line():
    with pytest.raises(StParseError) as e:
        parse_text("PROGRAM P\nVAR a : BOOL; END_VAR\n  a := ;\nEND_PROGRAM", file="bad.st")
    assert e.value.line == 3 and "bad.st:3" in str(e.value)
