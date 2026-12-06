"""Plant description (plant.yaml): zones, devices, wiring to PLC signals, alarms."""

from __future__ import annotations

import fnmatch
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .program import Program


class PlantError(ValueError):
    pass


@dataclass
class Device:
    name: str
    kind: str
    location: str = ""
    signals: dict[str, str] = field(default_factory=dict)    # role -> tag path
    normally_closed: bool = False
    fed_by: list[str] = field(default_factory=list)
    zone: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class Zone:
    name: str
    description: str
    length_m: float
    speed_mps: float
    motor: Device
    eye: Device


@dataclass
class Alarm:
    code: str
    text: str
    tag: str
    value: Any


@dataclass
class Plant:
    line: str
    program: str
    zones: list[Zone]
    devices: dict[str, Device]
    downstream: Device | None
    alarms: list[Alarm]
    roles: dict[str, str] = field(default_factory=dict)     # tag pattern -> role (wait, fault)

    def role(self, short_path: str) -> str:
        for pat, role in self.roles.items():
            if fnmatch.fnmatch(short_path.lower(), pat.lower()):
                return role
        return ""

    def zone(self, name: str) -> Zone:
        for z in self.zones:
            if z.name.lower() == name.lower():
                return z
        raise PlantError(f"no zone {name}")

    def device(self, name: str) -> Device:
        for d in self.devices.values():
            if d.name.lower() == name.lower():
                return d
        raise PlantError(f"no device {name}")

    def device_for_signal(self, path: str) -> tuple[Device, str] | None:
        for d in self.devices.values():
            for role, p in d.signals.items():
                if p == path:
                    return d, role
        return None


def load_plant(path: str | Path, program: Program) -> Plant:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    where = str(path)

    def sig(name: str) -> str:
        p = program.find(name)
        if p is None:
            raise PlantError(f"{where}: signal {name} is not a variable of the PLC program")
        return p

    devices: dict[str, Device] = {}

    def add(d: Device):
        if d.name in devices:
            raise PlantError(f"{where}: device {d.name} defined twice")
        devices[d.name] = d

    zones = []
    for z in data.get("zones", []):
        m, e = z["motor"], z["eye"]
        motor = Device(m["name"], "motor", m.get("location", ""),
                       {"run": sig(m["run"]), "feedback": sig(m["feedback"])}, zone=z["name"])
        eye = Device(e["name"], "photo_eye", e.get("location", ""), {"blocked": sig(e["signal"])},
                     zone=z["name"])
        add(motor)
        add(eye)
        zones.append(Zone(z["name"], z.get("description", ""), float(z["length_m"]),
                          float(z["speed_mps"]), motor, eye))
    downstream = None
    if data.get("downstream"):
        d = data["downstream"]
        downstream = Device(d["name"], d.get("kind", "machine"), d.get("location", ""),
                            {"ready": sig(d["signal"])}, extra={"cycle_s": float(d.get("cycle_s", 1.0))})
        add(downstream)
    for d in data.get("devices", []):
        add(Device(d["name"], d["kind"], d.get("location", ""), {"contact": sig(d["signal"])},
                   bool(d.get("normally_closed", False)), list(d.get("fed_by", []))))
    for d in devices.values():
        for f in d.fed_by:
            if f not in devices:
                raise PlantError(f"{where}: {d.name} is fed by unknown device {f}")
    alarms = [Alarm(a["code"], a["text"], sig(a["tag"]), a["value"]) for a in data.get("alarms", [])]
    return Plant(data.get("line", "line"), data.get("program", ""), zones, devices, downstream, alarms,
                 dict(data.get("tag_roles", {})))


OUTPUT_KINDS = {"lamp"}                     # a device whose `contact` the PLC drives, not reads


def check(plant: Plant, program: Program) -> list[str]:
    """Wiring that loads but is probably wrong: a device on a signal the program never uses the right
    way, a signal shared by two devices, a physical input or output with no device. Broken references
    (an unknown signal or device) are errors in load_plant; these are only warnings."""
    read = {r for w in program.writes for r in w.reads()}
    written = {w.tag for w in program.writes}
    feeding = {f for d in plant.devices.values() for f in d.fed_by}   # e.g. e-stops into safety relay K1
    out: list[str] = []
    by_signal: dict[str, list[str]] = {}
    for d in plant.devices.values():
        for role, path in d.signals.items():
            by_signal.setdefault(path, []).append(d.name)
            is_output = role == "run" or (role == "contact" and d.kind in OUTPUT_KINDS)
            if is_output and path not in written:
                out.append(f"{d.name} ({d.kind}) is wired to {path}, which the program never writes")
            if not is_output and path not in read and d.name not in feeding:   # a diagnostic contact
                out.append(f"{d.name} ({d.kind}) is wired to {path}, which the program never reads")
    for path, names in sorted(by_signal.items()):
        if len(names) > 1:
            out.append(f"{path} is wired to more than one device: {', '.join(sorted(names))}")
    for path, t in sorted(program.tags.items()):
        if t.io in ("DI", "AI", "DQ", "AQ") and path not in by_signal:
            kind = "input" if t.io in ("DI", "AI") else "output"
            out.append(f"{path} is a physical {kind} wired to no device")
    return out
