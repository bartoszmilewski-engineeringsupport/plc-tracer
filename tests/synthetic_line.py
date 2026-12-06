"""A synthetic N-zone conveyor line for scale tests: the demo's own FB_Zone, used N times in series.

Zones share AIR_GROUPS compressed-air pressure switches (zone i's Permit is AirOk of its group, so one
switch feeds many zones: diamond dependencies), and LineRun is a seal-in latch as in the demo.
Every zone has a motor (run output, feedback input), an end eye and two alarms."""
from __future__ import annotations

import re
from pathlib import Path

DEMO = Path(__file__).parents[1] / "demo" / "line"
AIR_GROUPS = 3


def _fb_zone() -> str:
    text = (DEMO / "line.st").read_text(encoding="utf-8")
    m = re.search(r"FUNCTION_BLOCK FB_Zone.*?END_FUNCTION_BLOCK", text, re.S)
    assert m
    return m.group(0)


def _addr(area: str, n: int) -> str:
    return f"%{area}X{n // 8}.{n % 8}"


def write_line(folder: Path, zones: int = 50) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    groups = [min(i * AIR_GROUPS // zones, AIR_GROUPS - 1) for i in range(zones)]
    ins, outs = [], []
    ins += ["StartPb", "StopPb", "SafetyOk", "PalletReady"] + [f"AirOk{g + 1}" for g in range(AIR_GROUPS)]
    for i in range(1, zones + 1):
        ins += [f"M{i}Fb", f"PE{i}"]
        outs.append(f"M{i}Run")
    outs += ["LampRun", "LampFault"]
    decl = [f"    {n} AT {_addr('I', k)} : BOOL;" for k, n in enumerate(ins)]
    decl += [f"    {n} AT {_addr('Q', k)} : BOOL;" for k, n in enumerate(outs)]
    decl += ["    StartEdge : R_TRIG;", "    LineRun : BOOL;", "    AnyFault : BOOL;"]
    decl += [f"    C{i} : FB_Zone;" for i in range(1, zones + 1)]
    body = ["    StartEdge(CLK := StartPb);",
            "    AnyFault := " + " OR ".join(f"C{i}.Fault" for i in range(1, zones + 1)) + ";",
            "    IF NOT SafetyOk OR NOT StopPb THEN",
            "        LineRun := FALSE;",
            "    ELSIF StartEdge.Q AND NOT AnyFault THEN",
            "        LineRun := TRUE;",
            "    END_IF;"]
    for i in range(zones, 0, -1):            # from the end back to the infeed, as in the demo
        nxt_av, nxt_run = ("TRUE", "PalletReady") if i == zones else (f"C{i + 1}.Available", f"C{i + 1}.Running")
        body.append(f"    C{i}(LineRun := LineRun, Permit := AirOk{groups[i - 1] + 1}, NextAvailable := {nxt_av}, "
                    f"NextRunning := {nxt_run}, MotorFb := M{i}Fb, EyeBlocked := PE{i}, Ack := StartEdge.Q);")
    body += [f"    M{i}Run := C{i}.Run;" for i in range(1, zones + 1)]
    body += ["    LampRun := LineRun;", "    LampFault := AnyFault OR NOT SafetyOk;"]
    st = (f"(* synthetic {zones}-zone line for scale tests *)\n\n{_fb_zone()}\n\n"
          "PROGRAM Line\nVAR\n" + "\n".join(decl) + "\nEND_VAR\n\n" + "\n".join(body) + "\nEND_PROGRAM\n")
    (folder / "line.st").write_text(st, encoding="utf-8")

    y = [f"line: Synthetic line ({zones} zones)", "program: Line", "zones:"]
    for i in range(1, zones + 1):
        y += [f"  - name: C{i}", f"    description: Conveyor {i}", "    length_m: 0.5", "    speed_mps: 0.5",
              f"    motor: {{name: M{i}, run: M{i}Run, feedback: M{i}Fb, location: \"C{i} tail\"}}",
              f"    eye: {{name: PE{i}, signal: PE{i}, location: \"C{i} discharge\"}}"]
    y += ["downstream: {name: PAL1, kind: palletiser, signal: PalletReady, location: End of line, cycle_s: 0.6}",
          "devices:",
          "  - {name: S1, kind: start_button, signal: StartPb, location: OS1}",
          "  - {name: S2, kind: stop_button, signal: StopPb, normally_closed: true, location: OS1}",
          "  - {name: K1, kind: safety_relay, signal: SafetyOk, location: CP1}"]
    y += [f"  - {{name: PS{g + 1}, kind: pressure_switch, signal: AirOk{g + 1}, location: \"air group {g + 1}\"}}"
          for g in range(AIR_GROUPS)]
    y += ["  - {name: H1, kind: lamp, signal: LampRun, location: OS1}",
          "  - {name: H2, kind: lamp, signal: LampFault, location: OS1}",
          "tag_roles:", '  "*.Waiting": wait', '  "*.Fault": fault', "alarms:"]
    for i in range(1, zones + 1):
        y += [f"  - {{code: A{i}01, text: \"C{i} motor M{i}: no feedback\", tag: C{i}.FaultCode, value: 1}}",
              f"  - {{code: A{i}02, text: \"C{i} jam at PE{i}\", tag: C{i}.FaultCode, value: 2}}"]
    (folder / "plant.yaml").write_text("\n".join(y) + "\n", encoding="utf-8")

    (folder / "scenarios.yaml").write_text(
        "warmup_s: 60\nscenarios:\n"
        f"  jam_last:\n    title: A tote jams at the end of C{zones}\n    ask: M1Run\n"
        f"    steps:\n      - {{at: 0, do: jam, target: C{zones}}}\n    run_s: 12\n"
        f"  air_low_1:\n    title: Air group 1 drops\n    ask: M1Run\n"
        "    steps:\n      - {at: 0, do: air, value: false}\n    run_s: 3\n", encoding="utf-8")
    return folder
