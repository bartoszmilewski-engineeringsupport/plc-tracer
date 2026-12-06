"""IEC 61131-3 behaviour of the supported subset that the demo line never exercises.

Coverage showed these paths never ran in any test: CASE in the scan engine, and the F_TRIG, SR, RS,
CTU and CTD function blocks. The expected values follow the standard function block bodies in
IEC 61131-3 (2.5.2.3.1 bistables, .2 edge detection, .3 counters). This checks the subset only:
it is not a claim of full IEC 61131-3 compliance."""
import pytest

from plctrace.program import build
from plctrace.sim.engine import Engine
from plctrace.st.parser import parse_text


def eng(src: str) -> Engine:
    return Engine(build(parse_text(src)))


def step(e: Engine, **inputs):
    for name, value in inputs.items():
        e.set_input(f"P.{name}", value)
    e.scan(20)


# --- CASE -------------------------------------------------------------------------------------

CASE_SRC = """PROGRAM P
VAR sel : INT; out : INT := 99; END_VAR
  CASE sel OF
    1: out := 10;
    2..4: out := 20;
    6, 7: out := 30;
    -3..-1: out := 40;
  ELSE
    out := 0;
  END_CASE;
END_PROGRAM"""


@pytest.mark.parametrize("sel, expected", [(1, 10), (2, 20), (3, 20), (4, 20), (6, 30), (7, 30),
                                           (-1, 40), (-3, 40), (5, 0), (8, 0), (-4, 0)])
def test_case_picks_the_matching_label_or_else(sel, expected):
    e = eng(CASE_SRC)
    step(e, sel=sel)
    assert e.get("P.out") == expected


def test_case_without_else_and_no_match_writes_nothing():
    e = eng("""PROGRAM P
VAR sel : INT; out : INT := 99; END_VAR
  CASE sel OF
    1: out := 10;
  END_CASE;
END_PROGRAM""")
    step(e, sel=5)
    assert e.get("P.out") == 99


def test_case_runs_only_the_first_matching_branch():
    e = eng("""PROGRAM P
VAR sel : INT; a : INT; b : INT; END_VAR
  CASE sel OF
    1..5: a := 1;
    3: b := 1;
  END_CASE;
END_PROGRAM""")
    step(e, sel=3)
    assert (e.get("P.a"), e.get("P.b")) == (1, 0)


# --- bistables --------------------------------------------------------------------------------

BISTABLE_SRC = """PROGRAM P
VAR s : BOOL; r : BOOL; q_sr : BOOL; q_rs : BOOL; fsr : SR; frs : RS; END_VAR
  fsr(SET1 := s, RESET := r);
  q_sr := fsr.Q1;
  frs(SET := s, RESET1 := r);
  q_rs := frs.Q1;
END_PROGRAM"""


def test_sr_is_set_dominant_and_rs_is_reset_dominant():
    e = eng(BISTABLE_SRC)
    step(e, s=True, r=True)
    assert e.get("P.q_sr") is True       # SR: Q1 := SET1 OR (NOT RESET AND Q1)
    assert e.get("P.q_rs") is False      # RS: Q1 := NOT RESET1 AND (SET OR Q1)


def test_bistables_hold_their_state_with_both_inputs_false():
    e = eng(BISTABLE_SRC)
    step(e, s=True, r=False)
    step(e, s=False, r=False)
    assert (e.get("P.q_sr"), e.get("P.q_rs")) == (True, True)
    step(e, s=False, r=True)
    step(e, s=False, r=False)
    assert (e.get("P.q_sr"), e.get("P.q_rs")) == (False, False)


# --- edge detection ---------------------------------------------------------------------------

def test_f_trig_gives_one_scan_pulse_on_a_falling_edge():
    e = eng("""PROGRAM P
VAR clk : BOOL; q : BOOL; ft : F_TRIG; END_VAR
  ft(CLK := clk);
  q := ft.Q;
END_PROGRAM""")
    seen = []
    for clk in [True, True, False, False, True, False]:
        step(e, clk=clk)
        seen.append(e.get("P.q"))
    assert seen == [False, False, True, False, False, True]


def test_r_trig_gives_one_scan_pulse_on_a_rising_edge():
    e = eng("""PROGRAM P
VAR clk : BOOL; q : BOOL; rt : R_TRIG; END_VAR
  rt(CLK := clk);
  q := rt.Q;
END_PROGRAM""")
    seen = []
    for clk in [False, True, True, False, True]:
        step(e, clk=clk)
        seen.append(e.get("P.q"))
    assert seen == [False, True, False, False, True]


# --- counters ---------------------------------------------------------------------------------

def test_ctu_counts_rising_edges_and_resets():
    e = eng("""PROGRAM P
VAR cu : BOOL; r : BOOL; q : BOOL; cv : INT; c : CTU; END_VAR
  c(CU := cu, R := r, PV := 3);
  q := c.Q;
  cv := c.CV;
END_PROGRAM""")
    for _ in range(3):                    # a held input counts once: only rising edges count
        step(e, cu=True)
        step(e, cu=True)
        step(e, cu=False)
    assert (e.get("P.cv"), e.get("P.q")) == (3, True)    # Q := CV >= PV
    step(e, cu=True, r=True)              # R wins over CU
    assert (e.get("P.cv"), e.get("P.q")) == (0, False)


def test_ctd_loads_counts_down_and_flags_zero():
    e = eng("""PROGRAM P
VAR cd : BOOL; ld : BOOL; q : BOOL; cv : INT; c : CTD; END_VAR
  c(CD := cd, LD := ld, PV := 2);
  q := c.Q;
  cv := c.CV;
END_PROGRAM""")
    step(e, ld=True)
    assert (e.get("P.cv"), e.get("P.q")) == (2, False)
    step(e, ld=False)
    seen = []
    for _ in range(3):
        step(e, cd=True)
        step(e, cd=False)
        seen.append((e.get("P.cv"), e.get("P.q")))
    assert seen == [(1, False), (0, True), (-1, True)]   # Q := CV <= 0; CV goes on down to the INT minimum
