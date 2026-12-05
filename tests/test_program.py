from pathlib import Path

import pytest

from plctrace import expr as X
from plctrace.program import ProgramError, build
from plctrace.st.parser import parse_files, parse_text

DEMO = Path(__file__).parents[1] / "demo" / "line" / "line.st"


@pytest.fixture(scope="module")
def prog():
    return build(parse_files([DEMO]))


def test_instances_and_tags(prog):
    assert prog.programs == ["Line"]
    assert {f"Line.C{i}" for i in range(1, 6)} <= set(prog.instances)
    assert prog.instances["Line.C3.JamTimer"].builtin
    pe5 = prog.tags["Line.PE5"]
    assert (pe5.io, pe5.addr) == ("DI", "%IX2.4")
    assert prog.tags["Line.M3Run"].io == "DQ"
    assert prog.tags["Line.C3.JamTimer.PT"].init == 8000
    assert prog.tags["Line.C3.Fault"].io == "OUT"


def test_find_is_case_insensitive_and_accepts_short_names(prog):
    assert prog.find("line.c3.fault") == "Line.C3.Fault"
    assert prog.find("c3.fault") == "Line.C3.Fault"
    assert prog.find("M1Run") == "Line.M1Run"
    assert prog.find("nothing") is None


def test_latch_writes_carry_if_guards(prog):
    ws = prog.writers("Line.C3.Fault")
    assert [X.to_st(w.expr) for w in ws] == ["TRUE", "TRUE", "FALSE"]
    assert X.to_st(ws[1].guard, prog.short) == "NOT C3.FbTimer.Q AND C3.JamTimer.Q"
    assert X.to_st(ws[2].guard, prog.short) == "NOT C3.FbTimer.Q AND NOT C3.JamTimer.Q AND C3.Ack"


def test_fb_call_inputs_link_zones(prog):
    (w,) = prog.writers("Line.C1.NextAvailable")
    assert w.kind == "fbin" and w.expr == ("ref", "Line.C2.Available")
    assert "C1(LineRun := LineRun" in w.text and "Ack := StartEdge.Q);" in w.text
    (q,) = prog.writers("Line.C3.JamTimer.Q")
    assert q.kind == "builtin" and q.fb == "TON" and q.expr == ("ref", "Line.C3.JamTimer.IN")


def test_readers(prog):
    ids = {w.tag for w in prog.readers("Line.PE5")}
    assert ids == {"Line.C5.EyeBlocked"}


def test_unknown_variable_is_reported_with_line():
    src = parse_text("PROGRAM P\nVAR a : BOOL; END_VAR\n  a := b;\nEND_PROGRAM", file="x.st")
    with pytest.raises(ProgramError, match="x.st:3: unknown variable b"):
        build(src)


def test_case_guards():
    src = parse_text("""PROGRAM P VAR s : INT; a : BOOL; END_VAR
CASE s OF 1: a := TRUE; 2..3: a := FALSE; END_CASE; END_PROGRAM""")
    p = build(src)
    g = [X.to_st(w.guard, p.short) for w in p.writers("P.a")]
    assert g == ["s = 1", "NOT (s = 1) AND (s >= 2 AND s <= 3)"]
