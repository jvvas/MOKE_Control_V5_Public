from pathlib import Path
import sys

import pytest


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from moke_control.backend_v4 import MokeHardwareControllerV4


class FakeSupply:
    def __init__(self):
        self.current_A = 0.1
        self.output_enabled = True
        self.events = []

    def connect(self):
        self.events.append(("connect",))

    def identify(self):
        return "PWS4305 test"

    def set_current(self, value):
        self.current_A = float(value)
        self.events.append(("set_current", self.current_A))

    def output_off(self):
        self.output_enabled = False
        self.events.append(("output_off",))

    def measure_current(self):
        return 0.0 if not self.output_enabled else self.current_A

    def disconnect(self):
        self.events.append(("disconnect",))


class FakePico:
    def __init__(self, supply):
        self.supply = supply
        self.events = []
        self.angle = 10.0

    def connect(self):
        self.events.append(("connect",))

    def firmware_version(self):
        return {"firmware": "test", "protocol": 1}

    def ping(self):
        return {"message": "pong"}

    def read_angle(self):
        return {
            "degrees": self.angle,
            "magnitude": 40,
            "agc": 64,
            "raw": 114,
        }

    def move_steps(self, steps, *, step_delay_ms):
        assert self.supply.output_enabled is False
        assert self.supply.current_A == pytest.approx(0.0)
        self.events.append(("move", steps, step_delay_ms))
        self.angle += 1.0
        return {"moved_steps": steps}

    def release_motor(self):
        self.events.append(("release",))
        return {"energized": False}

    def set_polarity(self, polarity, *, current_is_zero=False):
        self.events.append(("polarity", polarity))
        return {"polarity": polarity}

    def abort(self):
        self.events.append(("abort",))

    def disconnect(self):
        self.events.append(("disconnect",))


def test_stage_move_forces_supply_to_verified_zero_first():
    supply = FakeSupply()
    pico = FakePico(supply)
    controller = MokeHardwareControllerV4(
        supply, pico, sleep=lambda _seconds: None
    )
    controller.connect()

    reading = controller.move_stage_steps(32, step_delay_ms=75, settle_s=0)

    assert supply.events[-2:] == [("set_current", 0.0), ("output_off",)]
    assert ("move", 32, 75.0) in pico.events
    assert reading.commanded_steps == 32
    assert reading.raw_angle_deg == pytest.approx(11.0)

