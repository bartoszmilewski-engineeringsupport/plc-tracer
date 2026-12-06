"""Load a demo (program + plant + scenarios) and run scenarios."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from ..plant import Plant, load_plant
from ..program import Program, build
from ..st.parser import parse_files
from .beltline import BeltLine
from .engine import Engine

DT_MS = 20


@dataclass
class Demo:
    folder: Path
    program: Program
    plant: Plant
    scenarios: dict[str, dict[str, Any]] = field(default_factory=dict)
    warmup_s: float = 30.0
    notes: dict[str, str] = field(default_factory=dict)      # file name -> markdown


def load_demo(folder: str | Path) -> Demo:
    folder = Path(folder)
    sts = sorted(folder.glob("*.st"))
    if not sts:
        raise FileNotFoundError(f"no .st files in {folder}")
    program = build(parse_files(sts, folder))
    if not (folder / "plant.yaml").exists():
        raise FileNotFoundError(f"no plant.yaml in {folder}: it maps devices to tags (see demo/line/plant.yaml)")
    plant = load_plant(folder / "plant.yaml", program)
    demo = Demo(folder, program, plant)
    sc = folder / "scenarios.yaml"
    if sc.exists():
        data = yaml.safe_load(sc.read_text(encoding="utf-8"))
        demo.scenarios = data.get("scenarios", {})
        demo.warmup_s = float(data.get("warmup_s", 30))
    notes = folder / "notes"
    if notes.is_dir():
        demo.notes = {p.name: p.read_text(encoding="utf-8") for p in sorted(notes.glob("*.md"))}
    return demo


def _flag(act: str, value, default: bool | None = None) -> bool:
    """An action's true/false value. Strings are refused: bool("false") would be True."""
    if value is None and default is not None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    raise ValueError(f"{act} needs value true or false, not {value!r}")


class Sim:
    def __init__(self, demo: Demo, dt_ms: int = DT_MS):
        self.demo = demo
        self.engine = Engine(demo.program)
        self.line = BeltLine(demo.plant, self.engine)
        self.dt = dt_ms

    def run(self, seconds: float):
        for _ in range(int(round(seconds * 1000 / self.dt))):
            self.line.tick(self.dt)

    def start_line(self):
        for d in self.demo.plant.devices.values():
            if d.kind == "start_button":
                self.line.press(d.name)
                return
        raise ValueError("the plant has no start button")

    def do(self, step: dict):
        act, target, value = step["do"], step.get("target"), step.get("value")
        b = self.line
        if act == "press":
            b.press(target)
        elif act == "hold":
            b.hold(target, _flag(act, value, True))
        elif act == "release":
            b.hold(target, False)
        elif act == "break_motor":
            b.break_motor(target, _flag(act, value, True))
        elif act == "jam":
            b.jam(target)
        elif act == "clear_jam":
            b.clear_jam(target)
        elif act == "eye":
            b.eye(target, None if value is None else _flag(act, value))
        elif act == "air":
            b.air(_flag(act, value))
        elif act == "pallet":
            b.pallet(_flag(act, value))
        elif act == "start":
            self.start_line()
        elif act == "set":
            b.set_value(target, value)
        else:
            raise ValueError(f"unknown action {act!r}")


def run_scenario(demo: Demo, name: str | None) -> Sim:
    """Start the line, warm up, apply the scenario. name=None: normal running only."""
    sim = Sim(demo)
    sim.run(1.0)
    sim.start_line()
    sim.run(demo.warmup_s)
    if name is None:
        return sim
    sc = demo.scenarios[name]
    play(sim, sc.get("steps", []), float(sc.get("run_s", 5)))
    return sim


def play(sim: Sim, steps: list[dict], run_s: float):
    """Do each step at its `at` (seconds from now), then run until `run_s`.

    Times are counted in whole scans from the start, so rounding never adds up. At least one scan
    follows the last step, so a step at `at == run_s` still reaches the program."""
    done = 0

    def until(seconds: float):
        nonlocal done
        for _ in range(int(round(seconds * 1000 / sim.dt)) - done):
            sim.line.tick(sim.dt)
            done += 1

    acted = -1
    for st in sorted(steps, key=lambda s: float(s.get("at", 0))):
        until(float(st.get("at", 0)))
        sim.do(st)
        acted = done
    until(run_s)
    if acted == done:
        sim.line.tick(sim.dt)
