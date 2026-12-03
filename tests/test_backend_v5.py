from pathlib import Path
import sys
import threading
import time

import pytest


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from drivers.angular_stage import PhiReading
from moke_control.backend_v5 import (
    AngularPositionError,
    AngularSignalQualityError,
    MokeHardwareControllerV5,
    MotorPowerVerificationError,
    validate_angular_signal_check,
)


class FakeStage:
    nominal_steps_per_revolution = 12_288

    def __init__(self):
        self.commanded_steps = 0
        self.calibration = object()


class PositioningController(MokeHardwareControllerV5):
    def __init__(self, feedback_offset_deg=3.0):
        self.angular_stage = FakeStage()
        self.feedback_offset_deg = feedback_offset_deg
        self.moves = []
        self.zero_checks = 0
        self._command_lock = threading.RLock()
        self._sleep = lambda _seconds: None
        self.connected = True
        self.last_phi = None

    def _check_connected(self):
        return None

    def _establish_zero_output(self):
        self.zero_checks += 1

    def move_stage_steps(self, steps, *, step_delay_ms=75.0, settle_s=0.2):
        self.moves.append((steps, step_delay_ms, settle_s))
        self.angular_stage.commanded_steps += steps
        nominal = (
            self.angular_stage.commanded_steps
            * 360.0
            / self.angular_stage.nominal_steps_per_revolution
        )
        calibrated = (nominal - self.feedback_offset_deg) % 360.0
        reading = PhiReading(
            measured_at_s=time.time(),
            raw_angle_deg=calibrated,
            sensor_relative_phi_deg=calibrated,
            magnitude=50,
            agc=64,
            raw_angle_count=None,
            magnet_detected=True,
            magnet_too_weak=False,
            magnet_too_strong=False,
            commanded_steps=self.angular_stage.commanded_steps,
            nominal_commanded_phi_deg=nominal,
            calibrated_phi_deg=calibrated,
            calibration_distance=0.01,
        )
        self.last_phi = reading
        return reading


class MotionStage:
    nominal_steps_per_revolution = 12_288

    def __init__(self, powered=True):
        self.powered = powered
        self.raw_angle_deg = 15.0
        self.commanded_steps = 0

    def _reading(self):
        return PhiReading(
            measured_at_s=time.time(),
            raw_angle_deg=self.raw_angle_deg,
            sensor_relative_phi_deg=self.raw_angle_deg,
            magnitude=73,
            agc=64,
            raw_angle_count=None,
            magnet_detected=True,
            magnet_too_weak=False,
            magnet_too_strong=False,
            commanded_steps=self.commanded_steps,
            nominal_commanded_phi_deg=(
                self.commanded_steps * 360.0 / self.nominal_steps_per_revolution
            ),
            calibrated_phi_deg=None,
            calibration_distance=None,
        )

    def read_phi(self):
        return self._reading()

    def set_zero(self):
        self.commanded_steps = 0
        return self._reading()

    def move_steps(self, steps, **_kwargs):
        self.commanded_steps += steps
        if self.powered:
            self.raw_angle_deg = (
                self.raw_angle_deg
                + steps * 360.0 / self.nominal_steps_per_revolution
            ) % 360.0
        return self._reading()


class MotionCheckController(MokeHardwareControllerV5):
    def __init__(self, powered=True):
        self.angular_stage = MotionStage(powered=powered)
        self.lockin = FakeLockin()
        self._command_lock = threading.RLock()
        self._sleep = lambda _seconds: None
        self.connected = True
        self.last_phi = None
        self.zero_checks = 0

    def _check_connected(self):
        return None

    def _establish_zero_output(self):
        self.zero_checks += 1


class FakeLockin:
    def __init__(self, *, overload=False, magnitude=0.002):
        self.overload = overload
        self.magnitude = magnitude

    def read_V(self):
        return {
            "X_V": self.magnitude,
            "Y_V": 0.0,
            "R_V": self.magnitude,
            "theta_deg": 0.0,
            "status": 2 if self.overload else 0,
            "overload": self.overload,
        }


def test_positioning_uses_nominal_move_then_small_calibrated_correction():
    controller = PositioningController(feedback_offset_deg=3.0)

    reading = controller.move_stage_to_phi(
        90.0, settle_s=0.0, maximum_chunk_steps=4096
    )

    assert controller.moves[0][0] == 3072
    assert controller.moves[1][0] == 102
    assert reading.calibrated_phi_deg == pytest.approx(90.0, abs=0.02)


def test_positioning_blocks_large_feedback_correction():
    controller = PositioningController(feedback_offset_deg=20.0)

    with pytest.raises(AngularPositionError, match="automatic correction was blocked"):
        controller.move_stage_to_phi(
            90.0, settle_s=0.0, maximum_chunk_steps=4096
        )

    assert [move[0] for move in controller.moves] == [3072]


def test_positioning_requires_calibration():
    controller = PositioningController()
    controller.angular_stage.calibration = None

    with pytest.raises(AngularPositionError, match="calibration must be loaded"):
        controller.move_stage_to_phi(45.0)


def test_long_move_is_chunked_for_abort_checkpoints():
    controller = PositioningController(feedback_offset_deg=0.0)

    controller.move_stage_to_phi(
        30.0,
        settle_s=0.0,
        maximum_chunk_steps=256,
    )

    assert [move[0] for move in controller.moves] == [256, 256, 256, 256]


def test_positioning_reports_chunk_and_final_rotation_feedback():
    controller = PositioningController(feedback_offset_deg=0.0)
    progress = []

    controller.move_stage_to_phi(
        30.0,
        settle_s=0.0,
        maximum_chunk_steps=256,
        on_progress=progress.append,
    )

    assert [item.phase for item in progress[:-1]] == ["moving"] * 4
    assert [item.remaining_steps for item in progress[:-1]] == [768, 512, 256, 0]
    assert progress[-1].phase == "positioned"
    assert progress[-1].error_deg == pytest.approx(0.0)


def test_motor_power_check_observes_motion_and_returns_to_start():
    controller = MotionCheckController(powered=True)

    result = controller.verify_motor_motion(settle_s=0.0)

    assert result.motion_deg == pytest.approx(0.9375)
    assert result.return_error_deg == pytest.approx(0.0)
    assert result.returned.commanded_steps == 0
    assert controller.zero_checks == 1


def test_motor_power_check_rejects_no_encoder_motion():
    controller = MotionCheckController(powered=False)

    with pytest.raises(MotorPowerVerificationError, match="5 V USB supply"):
        controller.verify_motor_motion(settle_s=0.0)

    assert controller.angular_stage.commanded_steps == 0


def test_angular_signal_check_samples_lockin_and_returns_to_start():
    controller = MotionCheckController(powered=True)
    motion = []

    samples = controller.acquire_angular_signal_check(
        (0.0, 45.0, 90.0),
        step_delay_ms=1.0,
        settle_s=0.0,
        maximum_chunk_steps=1024,
        on_motion=motion.append,
    )
    summary = validate_angular_signal_check(samples)

    assert [sample.target_phi_deg for sample in samples] == [0.0, 45.0, 90.0]
    assert summary["samples"] == 3
    assert summary["minimum_r_V"] == pytest.approx(0.002)
    assert controller.angular_stage.commanded_steps == 0
    assert any(update.phase == "checking" for update in motion)
    returning = [update for update in motion if update.phase == "returning"]
    assert returning
    assert returning[-1].remaining_steps == 0
    assert returning[-1].reading.commanded_steps == 0


def test_angular_signal_check_rejects_overload():
    controller = MotionCheckController(powered=True)
    controller.lockin = FakeLockin(overload=True)
    samples = controller.acquire_angular_signal_check(
        (0.0,), step_delay_ms=1.0, settle_s=0.0
    )

    with pytest.raises(AngularSignalQualityError, match="overload"):
        validate_angular_signal_check(samples)


def test_full_rotation_signal_check_rezeros_without_reverse_return():
    controller = MotionCheckController(powered=True)
    motion = []

    controller.acquire_angular_signal_check(
        (0.0, 180.0, 360.0),
        step_delay_ms=1.0,
        settle_s=0.0,
        maximum_chunk_steps=4096,
        on_motion=motion.append,
    )

    assert not any(update.phase == "returning" for update in motion)
    assert controller.angular_stage.commanded_steps == 0
