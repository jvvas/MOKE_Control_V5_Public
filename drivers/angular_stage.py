"""Host-side motor and phi acquisition driver for the Pico angular stage."""

from __future__ import annotations

from dataclasses import dataclass, replace
import math
import threading
import time
from typing import Any

from .phi_calibration import PhiCalibration


class AngularStageError(RuntimeError):
    """Raised when the motor/encoder stage returns an invalid result."""


@dataclass(frozen=True)
class PhiReading:
    measured_at_s: float
    raw_angle_deg: float
    sensor_relative_phi_deg: float
    magnitude: int
    agc: int | None
    raw_angle_count: int | None
    magnet_detected: bool | None
    magnet_too_weak: bool | None
    magnet_too_strong: bool | None
    commanded_steps: int
    nominal_commanded_phi_deg: float
    calibrated_phi_deg: float | None
    calibration_distance: float | None


class PicoAngularStage:
    """Coordinate signed motor steps and direct AS5600 phi observations.

    ``sensor_relative_phi_deg`` is an unwrapped change from the most recent
    ``set_zero()`` call. It is deliberately not described as calibrated
    mechanical phi. ``nominal_commanded_phi_deg`` uses the configured nominal
    steps per revolution and is retained separately from the sensor reading.
    """

    def __init__(
        self,
        pico: Any,
        *,
        nominal_steps_per_revolution: int = 12_288,
        default_step_delay_ms: float = 75.0,
        default_settle_s: float = 0.20,
        calibration: PhiCalibration | None = None,
        sleep=time.sleep,
    ) -> None:
        if (
            isinstance(nominal_steps_per_revolution, bool)
            or not isinstance(nominal_steps_per_revolution, int)
            or nominal_steps_per_revolution <= 0
        ):
            raise ValueError("nominal_steps_per_revolution must be a positive integer")
        if not math.isfinite(default_step_delay_ms) or default_step_delay_ms <= 0:
            raise ValueError("default_step_delay_ms must be finite and positive")
        if not math.isfinite(default_settle_s) or default_settle_s < 0:
            raise ValueError("default_settle_s must be finite and non-negative")
        self.pico = pico
        self.nominal_steps_per_revolution = nominal_steps_per_revolution
        self.default_step_delay_ms = float(default_step_delay_ms)
        self.default_settle_s = float(default_settle_s)
        self._sleep = sleep
        self.calibration = calibration
        self._lock = threading.RLock()
        self._last_raw_angle_deg: float | None = None
        self._unwrapped_angle_deg = 0.0
        self._zero_unwrapped_angle_deg = 0.0
        self._commanded_steps = 0
        self._calibrated_phi_hint_deg: float | None = None
        self._phi_zero_offset_deg = 0.0

    @property
    def commanded_steps(self) -> int:
        return self._commanded_steps

    @property
    def nominal_commanded_phi_deg(self) -> float:
        return (
            self._commanded_steps
            * 360.0
            / self.nominal_steps_per_revolution
        )

    @property
    def phi_zero_offset_deg(self) -> float:
        return self._phi_zero_offset_deg

    @staticmethod
    def _optional_bool(value: object) -> bool | None:
        return None if value is None else bool(value)

    @staticmethod
    def _optional_int(value: object) -> int | None:
        return None if value is None else int(value)

    def _read_locked(self) -> PhiReading:
        sample = dict(self.pico.read_angle())
        try:
            raw_angle_deg = float(sample["degrees"])
            magnitude = int(sample["magnitude"])
        except (KeyError, TypeError, ValueError) as exc:
            raise AngularStageError(
                f"Invalid AS5600 sample returned by Pico: {sample}"
            ) from exc
        if not math.isfinite(raw_angle_deg):
            raise AngularStageError("AS5600 returned a non-finite angle")
        raw_angle_deg %= 360.0
        if self._last_raw_angle_deg is None:
            self._unwrapped_angle_deg = raw_angle_deg
            self._zero_unwrapped_angle_deg = raw_angle_deg
        else:
            delta = (raw_angle_deg - self._last_raw_angle_deg + 180.0) % 360.0 - 180.0
            self._unwrapped_angle_deg += delta
        self._last_raw_angle_deg = raw_angle_deg
        estimate = (
            self.calibration.estimate(
                raw_angle_deg,
                magnitude,
                prior_phi_deg=(
                    self.nominal_commanded_phi_deg % 360.0
                    if self._calibrated_phi_hint_deg is None
                    else self._calibrated_phi_hint_deg
                ),
            )
            if self.calibration is not None
            else None
        )
        if estimate is not None:
            self._calibrated_phi_hint_deg = estimate.phi_deg
        return PhiReading(
            measured_at_s=time.time(),
            raw_angle_deg=raw_angle_deg,
            sensor_relative_phi_deg=(
                self._unwrapped_angle_deg - self._zero_unwrapped_angle_deg
            ),
            magnitude=magnitude,
            agc=self._optional_int(sample.get("agc")),
            raw_angle_count=self._optional_int(sample.get("raw")),
            magnet_detected=self._optional_bool(sample.get("magnet_detected")),
            magnet_too_weak=self._optional_bool(sample.get("magnet_too_weak")),
            magnet_too_strong=self._optional_bool(sample.get("magnet_too_strong")),
            commanded_steps=self._commanded_steps,
            nominal_commanded_phi_deg=self.nominal_commanded_phi_deg,
            calibrated_phi_deg=(
                None
                if estimate is None
                else (estimate.phi_deg - self._phi_zero_offset_deg) % 360.0
            ),
            calibration_distance=(
                None if estimate is None else estimate.normalized_distance
            ),
        )

    def read_phi(self) -> PhiReading:
        """Read angle and magnitude without moving the motor."""

        with self._lock:
            return self._read_locked()

    def set_zero(self) -> PhiReading:
        """Define the present motor position and sensor reading as phi zero."""

        with self._lock:
            reading = self._read_locked()
            self._zero_unwrapped_angle_deg = self._unwrapped_angle_deg
            self._commanded_steps = 0
            if self.calibration is not None:
                self._calibrated_phi_hint_deg = self._phi_zero_offset_deg
            return replace(
                reading,
                sensor_relative_phi_deg=0.0,
                commanded_steps=0,
                nominal_commanded_phi_deg=0.0,
            )

    def quick_calibrate_zero(
        self,
        *,
        maximum_normalized_distance: float = 0.25,
    ) -> PhiReading:
        """Use the current angle+magnitude pair as the new sample phi zero."""

        if (
            not math.isfinite(maximum_normalized_distance)
            or maximum_normalized_distance <= 0
        ):
            raise ValueError("maximum_normalized_distance must be positive")
        with self._lock:
            if self.calibration is None:
                raise AngularStageError(
                    "Load a full-rotation phi calibration before quick calibration"
                )
            reading = self._read_locked()
            if reading.calibrated_phi_deg is None:
                raise AngularStageError("Calibration did not return a phi estimate")
            if (
                reading.calibration_distance is None
                or reading.calibration_distance > maximum_normalized_distance
            ):
                raise AngularStageError(
                    "Current angle+magnitude pair is too far from the installed "
                    "calibration path; run a detailed calibration"
                )
            base_phi_deg = (
                reading.calibrated_phi_deg + self._phi_zero_offset_deg
            ) % 360.0
            self._phi_zero_offset_deg = base_phi_deg
            self._calibrated_phi_hint_deg = base_phi_deg
            self._zero_unwrapped_angle_deg = self._unwrapped_angle_deg
            self._commanded_steps = 0
            return replace(
                reading,
                sensor_relative_phi_deg=0.0,
                commanded_steps=0,
                nominal_commanded_phi_deg=0.0,
                calibrated_phi_deg=0.0,
            )

    def load_calibration(self, path) -> PhiCalibration:
        with self._lock:
            self.calibration = PhiCalibration.from_csv(path)
            self._phi_zero_offset_deg = 0.0
            self._calibrated_phi_hint_deg = self.nominal_commanded_phi_deg % 360.0
            return self.calibration

    def clear_calibration(self) -> None:
        with self._lock:
            self.calibration = None
            self._calibrated_phi_hint_deg = None
            self._phi_zero_offset_deg = 0.0

    def release(self) -> dict[str, Any]:
        with self._lock:
            return dict(self.pico.release_motor())

    def move_steps(
        self,
        steps: int,
        *,
        step_delay_ms: float | None = None,
        settle_s: float | None = None,
    ) -> PhiReading:
        """Move signed half-steps, release the coils, settle, then read phi."""

        if isinstance(steps, bool) or not isinstance(steps, int) or steps == 0:
            raise ValueError("steps must be a non-zero integer")
        delay_ms = self.default_step_delay_ms if step_delay_ms is None else float(step_delay_ms)
        wait_s = self.default_settle_s if settle_s is None else float(settle_s)
        if not math.isfinite(delay_ms) or delay_ms <= 0:
            raise ValueError("step_delay_ms must be finite and positive")
        if not math.isfinite(wait_s) or wait_s < 0:
            raise ValueError("settle_s must be finite and non-negative")
        with self._lock:
            moved = False
            try:
                self.pico.move_steps(steps, step_delay_ms=delay_ms)
                moved = True
            finally:
                self.pico.release_motor()
            if moved:
                self._commanded_steps += steps
                if self._calibrated_phi_hint_deg is not None:
                    self._calibrated_phi_hint_deg = (
                        self._calibrated_phi_hint_deg
                        + steps * 360.0 / self.nominal_steps_per_revolution
                    ) % 360.0
            if wait_s:
                self._sleep(wait_s)
            return self._read_locked()

