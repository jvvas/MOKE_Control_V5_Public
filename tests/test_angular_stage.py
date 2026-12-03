from pathlib import Path
import sys

import pytest


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from drivers.angular_stage import PicoAngularStage
from drivers.phi_calibration import PhiEstimate


class FakePico:
    def __init__(self, angles):
        self.angles = iter(angles)
        self.events = []

    def read_angle(self):
        angle = next(self.angles)
        return {
            "degrees": angle,
            "magnitude": 50,
            "agc": 64,
            "raw": round(angle / 360 * 4096) % 4096,
            "magnet_detected": True,
            "magnet_too_weak": False,
            "magnet_too_strong": False,
        }

    def move_steps(self, steps, *, step_delay_ms):
        self.events.append(("move", steps, step_delay_ms))
        return {"moved_steps": steps}

    def release_motor(self):
        self.events.append(("release",))
        return {"energized": False}


def test_phi_unwraps_across_360_and_tracks_commanded_steps():
    pico = FakePico((359.0, 1.0))
    stage = PicoAngularStage(pico, sleep=lambda _seconds: None)

    start = stage.set_zero()
    moved = stage.move_steps(32, step_delay_ms=75, settle_s=0)

    assert start.sensor_relative_phi_deg == pytest.approx(0.0)
    assert moved.sensor_relative_phi_deg == pytest.approx(2.0)
    assert moved.commanded_steps == 32
    assert moved.nominal_commanded_phi_deg == pytest.approx(0.9375)
    assert pico.events == [("move", 32, 75.0), ("release",)]


def test_motor_is_released_if_move_raises():
    class FailingPico(FakePico):
        def move_steps(self, steps, *, step_delay_ms):
            raise RuntimeError("motor failed")

    pico = FailingPico((0.0,))
    stage = PicoAngularStage(pico, sleep=lambda _seconds: None)

    with pytest.raises(RuntimeError, match="motor failed"):
        stage.move_steps(10, settle_s=0)

    assert pico.events == [("release",)]


def test_quick_calibration_uses_angle_and_magnitude_to_set_sample_zero():
    class FakeCalibration:
        def estimate(self, sensor_angle_deg, magnitude, *, prior_phi_deg):
            assert magnitude == 50
            return PhiEstimate(
                phi_deg=26.279,
                normalized_distance=0.02,
                segment_index=3,
            )

    pico = FakePico((123.0, 123.0))
    stage = PicoAngularStage(
        pico,
        calibration=FakeCalibration(),
        sleep=lambda _seconds: None,
    )

    zero = stage.quick_calibrate_zero()
    following = stage.read_phi()

    assert stage.phi_zero_offset_deg == pytest.approx(26.279)
    assert zero.calibrated_phi_deg == pytest.approx(0.0)
    assert following.calibrated_phi_deg == pytest.approx(0.0)

