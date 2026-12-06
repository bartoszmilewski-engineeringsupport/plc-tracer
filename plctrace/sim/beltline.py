"""A belt-conveyor line simulator that drives the PLC engine's inputs.

Totes enter C1, ride each belt while its motor runs, wait at a zone's end while the next
belt is stopped, and leave C5 into the palletiser when it is ready. Faults can be injected:
a stuck tote, a dirty eye, a broken motor, an e-stop, the guard door, low air, a pallet
change.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..plant import Plant
from .engine import Engine

TOTE_M = 0.4          # tote length along the belt
GAP_M = 0.0           # queued totes touch, so an end eye always sees a queue
EYE_FROM_END_M = 0.15
FB_ON_MS = 150        # contactor feedback delay
FB_OFF_MS = 100


@dataclass
class Tote:
    id: int
    front: float          # metres from the zone's start
    stuck: bool = False


class BeltLine:
    def __init__(self, plant: Plant, engine: Engine, arrival_s: float = 1.6):
        self.plant, self.e = plant, engine
        self.zones = plant.zones
        self.totes: list[list[Tote]] = [[] for _ in self.zones]
        self.next_id = 1
        self.arrival_ms = int(arrival_s * 1000)
        self.next_arrival = 0
        self.fb = {z.motor.name: False for z in self.zones}
        self.fb_since = {z.motor.name: 0 for z in self.zones}
        self.broken: set[str] = set()
        self.eye_forced: dict[str, bool] = {}
        self.jam_next: set[int] = set()      # zone indexes where the next tote at the eye sticks
        self.pressed: dict[str, int] = {}    # button -> release time (ms)
        self.held: set[str] = set()          # e-stops pressed, doors open: devices not healthy
        self.air_ok = True
        self.analog: dict[str, int] = {}     # load cells and other analog inputs: raw counts
        self.pallet_hold = False
        self.pallet_busy_until = 0
        self.delivered = 0
        self.infeed_on = True
        self._apply_inputs()

    # --- actions ---------------------------------------------------------------
    def _device(self, name, kinds: tuple[str, ...], action: str) -> str:
        """The device an action targets, checked: it exists and is a kind the action can act on."""
        if not isinstance(name, str) or not name:
            raise ValueError(f"{action} needs a 'target': one of the {' / '.join(kinds)} devices")
        d = self.plant.device(name)
        if d.kind not in kinds:
            raise ValueError(f"{action} works on a {' or '.join(k.replace('_', ' ') for k in kinds)}, "
                             f"and {d.name} is a {d.kind.replace('_', ' ')}")
        return d.name

    def press(self, button: str | None, ms: int = 300):
        self.pressed[self._device(button, ("start_button", "stop_button"), "press")] = self.e.t + ms

    def hold(self, device: str | None, on: bool = True):
        """E-stop pressed / guard door open (on=True), or released / closed."""
        name = self._device(device, ("estop", "guard_door"), "hold" if on else "release")
        (self.held.add if on else self.held.discard)(name)

    def break_motor(self, motor: str | None, broken: bool = True):
        name = self._device(motor, ("motor",), "break_motor")
        (self.broken.add if broken else self.broken.discard)(name)

    def jam(self, zone_or_eye: str | None):
        self.jam_next.add(self._zone_index(zone_or_eye))

    def clear_jam(self, zone_or_eye: str | None):
        i = self._zone_index(zone_or_eye)
        self.jam_next.discard(i)
        self.totes[i] = [t for t in self.totes[i] if not t.stuck]

    def eye(self, eye: str | None, blocked: bool | None):
        """Force an eye blocked (dirty lens, misaligned) or back to normal (None)."""
        name = self._device(eye, ("photo_eye",), "eye")
        if blocked is None:
            self.eye_forced.pop(name, None)
        else:
            self.eye_forced[name] = blocked

    def set_value(self, device: str | None, value):
        """Set an analog input's raw value (counts; the card reports 32767 for over range)."""
        name = self._device(device, ("load_cell",), "set")
        if type(value) is not int or not -32768 <= value <= 32767:
            raise ValueError(f"set needs a 'value': raw counts -32768..32767, got {value!r}")
        self.analog[name] = value

    def air(self, ok: bool):
        self.air_ok = ok

    def pallet(self, hold: bool):
        self.pallet_hold = hold

    def _zone_index(self, name: str | None) -> int:
        if not isinstance(name, str) or not name:
            raise ValueError("jam / clear_jam needs a 'target': a zone (C3), its eye (PE3) or its motor (M3)")
        for i, z in enumerate(self.zones):
            if name.lower() in (z.name.lower(), z.eye.name.lower(), z.motor.name.lower()):
                return i
        raise ValueError(f"no zone, eye or motor called {name!r}")

    # --- simulation ------------------------------------------------------------
    def tick(self, dt_ms: int):
        t = self.e.t
        v = self.e.v
        # motors follow the contactor outputs
        for z in self.zones:
            m = z.motor.name
            want = bool(v[z.motor.signals["run"]]) and m not in self.broken
            if want != self.fb[m]:
                if self.fb_since[m] == 0:
                    self.fb_since[m] = t
                if t - self.fb_since[m] >= (FB_ON_MS if want else FB_OFF_MS):
                    self.fb[m] = want
                    self.fb_since[m] = 0
            else:
                self.fb_since[m] = 0
        self._move(dt_ms / 1000.0)
        if self.infeed_on and t >= self.next_arrival:
            self.next_arrival = t + self.arrival_ms
            c1 = self.totes[0]
            if not c1 or c1[-1].front - TOTE_M >= TOTE_M + GAP_M:
                c1.append(Tote(self.next_id, TOTE_M))
                self.next_id += 1
        for b, until in list(self.pressed.items()):
            if t >= until:
                del self.pressed[b]
        self._apply_inputs()
        self.e.scan(dt_ms)

    def _moving(self, i: int) -> bool:
        return self.fb[self.zones[i].motor.name]

    def _pallet_ready(self) -> bool:
        return not self.pallet_hold and self.e.t >= self.pallet_busy_until

    def _move(self, dt: float):
        n = len(self.zones)
        for i in range(n - 1, -1, -1):
            z = self.zones[i]
            L = z.length_m
            keep = []
            ahead_rear = None                        # rear of the tote ahead, in this zone's metres
            nxt = self.totes[i + 1] if i + 1 < n else []
            if nxt:
                ahead_rear = nxt[-1].front - TOTE_M + L
            for tote in self.totes[i]:               # ordered front (downstream) first
                f = tote.front
                if i in self.jam_next and f >= L - EYE_FROM_END_M + 0.05:
                    tote.stuck = True
                    self.jam_next.discard(i)
                if self._moving(i) and not tote.stuck:
                    f += z.speed_mps * dt
                limit = (ahead_rear - GAP_M) if ahead_rear is not None else None
                if f > L:
                    if i + 1 < n:
                        if self._moving(i + 1) and (limit is None or f <= limit):
                            tote.front = f - L
                            self.totes[i + 1].append(tote)
                            ahead_rear = tote.front - TOTE_M + L
                            continue
                    elif self._pallet_ready():
                        self.delivered += 1
                        ds = self.plant.downstream           # optional in plant.yaml: no machine, no busy time
                        cycle_s = float(ds.extra.get("cycle_s", 0)) if ds else 0.0
                        self.pallet_busy_until = self.e.t + int(cycle_s * 1000)
                        continue
                    f = L
                if limit is not None and f > limit:
                    f = max(tote.front, limit)
                tote.front = f
                ahead_rear = f - TOTE_M
                keep.append(tote)
            self.totes[i] = keep

    def _eye_blocked(self, i: int) -> bool:
        z = self.zones[i]
        if z.eye.name in self.eye_forced:
            return self.eye_forced[z.eye.name]
        x = z.length_m - EYE_FROM_END_M
        for t in self.totes[i]:
            if t.front - TOTE_M <= x <= t.front:
                return True
        if i + 1 < len(self.zones):                  # a tote half-way onto the next belt
            for t in self.totes[i + 1]:
                if t.front - TOTE_M + z.length_m <= x:
                    return True
        return False

    def _apply_inputs(self):
        e = self.e
        for i, z in enumerate(self.zones):
            e.set_input(z.motor.signals["feedback"], self.fb[z.motor.name])
            e.set_input(z.eye.signals["blocked"], self._eye_blocked(i))
        if self.plant.downstream:
            e.set_input(self.plant.downstream.signals["ready"], self._pallet_ready())
        for d in self.plant.devices.values():
            if "contact" not in d.signals or d.kind == "lamp":
                continue
            if d.kind in ("start_button", "stop_button"):
                pressed = d.name in self.pressed
                val = (not pressed) if d.normally_closed else pressed
            elif d.kind in ("estop", "guard_door"):
                val = d.name not in self.held
            elif d.kind == "pressure_switch":
                val = self.air_ok
            elif d.kind == "safety_relay":
                val = all(f not in self.held for f in d.fed_by)
            elif d.kind == "load_cell":
                val = self.analog.get(d.name, 0)
            else:
                continue
            e.set_input(d.signals["contact"], val)

    # --- view --------------------------------------------------------------------
    def state(self) -> dict:
        return {
            "t_ms": self.e.t,
            "delivered": self.delivered,
            "zones": [
                {"name": z.name, "moving": self._moving(i), "eye": self._eye_blocked(i),
                 "totes": [{"id": t.id, "front": round(t.front, 3), "stuck": t.stuck} for t in self.totes[i]]}
                for i, z in enumerate(self.zones)
            ],
            "pallet_ready": self._pallet_ready(),
        }
