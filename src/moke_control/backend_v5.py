"""V5 backend for feedback-checked angular positioning."""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Callable

from drivers.angular_stage import PhiReading

from .backend_v4 import MokeHardwareControllerV4


class AngularPositionError(RuntimeError):
    """Raised when calibrated phi cannot reach the requested tolerance."""


class AngularMoveAborted(AngularPositionError):
    """Raised when an angular movement is cancelled between motor chunks."""


class MotorPowerVerificationError(AngularPositionError):
    """Raised when a guarded motion test cannot verify external motor power."""


class AngularSignalQualityError(AngularPositionError):
    """Raised when the lock-in preflight is unusable at one or more angles."""


@dataclass(frozen=True)
class AngularMoveProgress:
    """One observable checkpoint during calibrated angular positioning."""

    phase: str
    target_phi_deg: float
    chunk_steps: int
    remaining_steps: int
    reading: PhiReading
    error_deg: float | None


@dataclass(frozen=True)
class PhiCalibrationAcquisitionPoint:
    """One raw angle+magnitude observation during a detailed rotation."""

    index: int
    total: int
    travel_phi_deg: float
    revolution: int
    reading: PhiReading


@dataclass(frozen=True)
class MotorMotionCheck:
    """Measured result of a forward-and-return motor-power test."""

    test_steps: int
    motion_deg: float
    return_error_deg: float
    start: PhiReading
    moved: PhiReading
    returned: PhiReading


@dataclass(frozen=True)
class AngularSignalCheckPoint:
    """One lock-in observation acquired at a nominal diagnostic angle."""

    index: int
    total: int
    target_phi_deg: float
    reading: PhiReading
    lockin: dict[str, Any]


@dataclass(frozen=True)
class AngularSignalMotionProgress:
    """One live encoder update during an angular signal-check movement."""

    phase: str
    angle_index: int
    angle_total: int
    target_phi_deg: float
    total_steps: int
    remaining_steps: int
    reading: PhiReading


def circular_angle_error_deg(target_deg: float, measured_deg: float) -> float:
    return (target_deg - measured_deg + 180.0) % 360.0 - 180.0


def validate_angular_signal_check(
    samples: tuple[AngularSignalCheckPoint, ...],
    *,
    minimum_absolute_r_V: float = 1e-9,
    minimum_relative_r: float = 0.05,
) -> dict[str, float | int]:
    """Validate finite, non-overloaded lock-in signal at every checked angle."""

    if not samples:
        raise AngularSignalQualityError("No angular lock-in samples were acquired")
    if minimum_absolute_r_V <= 0 or not math.isfinite(minimum_absolute_r_V):
        raise ValueError("minimum_absolute_r_V must be finite and positive")
    if not 0 < minimum_relative_r <= 1 or not math.isfinite(minimum_relative_r):
        raise ValueError("minimum_relative_r must be within (0, 1]")
    magnitudes: list[float] = []
    for sample in samples:
        values: dict[str, float] = {}
        for key in ("X_V", "Y_V", "R_V", "theta_deg"):
            try:
                value = float(sample.lockin[key])
            except (KeyError, TypeError, ValueError) as exc:
                raise AngularSignalQualityError(
                    f"Anfatec reading at {sample.target_phi_deg:g}° has no valid {key}"
                ) from exc
            if not math.isfinite(value):
                raise AngularSignalQualityError(
                    f"Anfatec {key} is not finite at {sample.target_phi_deg:g}°"
                )
            values[key] = value
        if bool(sample.lockin.get("overload", False)):
            raise AngularSignalQualityError(
                f"Anfatec overload detected at {sample.target_phi_deg:g}°"
            )
        magnitudes.append(values["R_V"])

    sorted_magnitudes = sorted(magnitudes)
    middle = len(sorted_magnitudes) // 2
    median_r = (
        sorted_magnitudes[middle]
        if len(sorted_magnitudes) % 2
        else (sorted_magnitudes[middle - 1] + sorted_magnitudes[middle]) / 2.0
    )
    minimum_r = min(magnitudes)
    maximum_r = max(magnitudes)
    required_r = max(minimum_absolute_r_V, median_r * minimum_relative_r)
    if minimum_r < required_r:
        failing = samples[magnitudes.index(minimum_r)]
        raise AngularSignalQualityError(
            "Anfatec signal dropout at "
            f"{failing.target_phi_deg:g}°: R={minimum_r:.6g} V, required at "
            f"least {required_r:.6g} V (5% of median or 1 nV). Check beam "
            "alignment, detector power, reference lock, gain, and sample clearance."
        )
    return {
        "samples": len(samples),
        "minimum_r_V": minimum_r,
        "maximum_r_V": maximum_r,
        "median_r_V": median_r,
    }


class MokeHardwareControllerV5(MokeHardwareControllerV4):
    """V4 controller plus closed-loop calibrated angular positioning."""

    def acquire_angular_signal_check(
        self,
        angles_deg: tuple[float, ...],
        *,
        step_delay_ms: float = 75.0,
        settle_s: float = 0.20,
        maximum_chunk_steps: int = 16,
        should_abort: Callable[[], bool] = lambda: False,
        on_sample: Callable[[AngularSignalCheckPoint], None] = lambda _sample: None,
        on_motion: Callable[[AngularSignalMotionProgress], None] = lambda _progress: None,
    ) -> tuple[AngularSignalCheckPoint, ...]:
        """Rotate through configured angles and read the Anfatec with output off.

        Movement is nominal and independent of the phi calibration so this
        diagnostic can distinguish optical signal coverage from calibration
        quality.  On success the stage returns by the shortest nominal path to
        its starting orientation and re-establishes that orientation as zero.
        """

        if not angles_deg:
            raise ValueError("At least one diagnostic angle is required")
        angles = tuple(float(angle) for angle in angles_deg)
        if not all(math.isfinite(angle) for angle in angles):
            raise ValueError("Diagnostic angles must be finite")
        if not math.isfinite(step_delay_ms) or step_delay_ms <= 0:
            raise ValueError("step_delay_ms must be finite and positive")
        if not math.isfinite(settle_s) or settle_s < 0:
            raise ValueError("settle_s must be finite and non-negative")
        if (
            isinstance(maximum_chunk_steps, bool)
            or not isinstance(maximum_chunk_steps, int)
            or maximum_chunk_steps < 1
        ):
            raise ValueError("maximum_chunk_steps must be a positive integer")

        samples: list[AngularSignalCheckPoint] = []
        with self._command_lock:
            self._check_connected()
            if self.lockin is None:
                raise AngularPositionError(
                    "Enable and connect the Anfatec before checking signal versus angle"
                )
            self._establish_zero_output()
            self.angular_stage.set_zero()
            steps_per_revolution = self.angular_stage.nominal_steps_per_revolution

            def move_nominal(
                delta_steps: int,
                *,
                final_settle_s: float,
                phase: str,
                angle_index: int,
                target_phi_deg: float,
            ) -> PhiReading:
                remaining = delta_steps
                total_steps = abs(delta_steps)
                reading: PhiReading | None = None
                while remaining:
                    if should_abort():
                        raise AngularMoveAborted(
                            "Angular signal diagnostic was aborted"
                        )
                    direction = 1 if remaining > 0 else -1
                    chunk = direction * min(abs(remaining), maximum_chunk_steps)
                    remaining -= chunk
                    reading = self.angular_stage.move_steps(
                        chunk,
                        step_delay_ms=step_delay_ms,
                        settle_s=final_settle_s if remaining == 0 else 0.0,
                    )
                    on_motion(
                        AngularSignalMotionProgress(
                            phase=phase,
                            angle_index=angle_index,
                            angle_total=len(angles),
                            target_phi_deg=target_phi_deg,
                            total_steps=total_steps,
                            remaining_steps=abs(remaining),
                            reading=reading,
                        )
                    )
                    if should_abort():
                        raise AngularMoveAborted(
                            "Angular signal diagnostic was aborted"
                        )
                if reading is None:
                    reading = self.angular_stage.read_phi()
                    if final_settle_s:
                        self._sleep(final_settle_s)
                    on_motion(
                        AngularSignalMotionProgress(
                            phase=phase,
                            angle_index=angle_index,
                            angle_total=len(angles),
                            target_phi_deg=target_phi_deg,
                            total_steps=0,
                            remaining_steps=0,
                            reading=reading,
                        )
                    )
                return reading

            for index, target_phi_deg in enumerate(angles, start=1):
                target_steps = round(
                    target_phi_deg * steps_per_revolution / 360.0
                )
                reading = move_nominal(
                    target_steps - self.angular_stage.commanded_steps,
                    final_settle_s=settle_s,
                    phase="checking",
                    angle_index=index,
                    target_phi_deg=target_phi_deg,
                )
                lockin_values = dict(self.lockin.read_V())
                sample = AngularSignalCheckPoint(
                    index=index,
                    total=len(angles),
                    target_phi_deg=target_phi_deg,
                    reading=reading,
                    lockin=lockin_values,
                )
                samples.append(sample)
                on_sample(sample)

            # Return to the closest equivalent full-revolution position.
            current_steps = self.angular_stage.commanded_steps
            equivalent_zero_steps = (
                round(current_steps / steps_per_revolution) * steps_per_revolution
            )
            return_steps = equivalent_zero_steps - current_steps
            if return_steps:
                move_nominal(
                    return_steps,
                    final_settle_s=settle_s,
                    phase="returning",
                    angle_index=len(angles),
                    target_phi_deg=0.0,
                )
            self.last_phi = self.angular_stage.set_zero()
        return tuple(samples)

    def verify_motor_motion(
        self,
        *,
        test_steps: int = 32,
        step_delay_ms: float = 75.0,
        settle_s: float = 0.10,
        minimum_motion_deg: float = 0.20,
        maximum_return_error_deg: float = 2.0,
        should_abort: Callable[[], bool] = lambda: False,
    ) -> MotorMotionCheck:
        """Infer external 5 V motor power from encoder-observed movement.

        The power-only USB supply has no address to query.  This guarded test
        therefore moves a small positive distance and immediately returns by
        the same number of steps.  Raw AS5600 angle is used, so an existing phi
        calibration is neither required nor trusted for this check.
        """

        if isinstance(test_steps, bool) or not isinstance(test_steps, int):
            raise TypeError("test_steps must be an integer")
        if test_steps < 1:
            raise ValueError("test_steps must be positive")
        values = (
            step_delay_ms,
            settle_s,
            minimum_motion_deg,
            maximum_return_error_deg,
        )
        if not all(math.isfinite(value) for value in values):
            raise ValueError("Motor-power test settings must be finite")
        if step_delay_ms <= 0 or settle_s < 0:
            raise ValueError("Motor-power test timing is invalid")
        if minimum_motion_deg <= 0 or maximum_return_error_deg <= 0:
            raise ValueError("Motor-power test angle limits must be positive")

        with self._command_lock:
            self._check_connected()
            self._establish_zero_output()
            start = self.angular_stage.read_phi()
            moved = self.angular_stage.move_steps(
                test_steps,
                step_delay_ms=step_delay_ms,
                settle_s=settle_s,
            )
            # Always return before honoring Abort so this diagnostic does not
            # intentionally leave the stage displaced.
            returned = self.angular_stage.move_steps(
                -test_steps,
                step_delay_ms=step_delay_ms,
                settle_s=settle_s,
            )
            self.last_phi = returned

        if should_abort():
            raise AngularMoveAborted("Motor-power verification was aborted")
        motion_deg = abs(
            circular_angle_error_deg(moved.raw_angle_deg, start.raw_angle_deg)
        )
        return_error_deg = abs(
            circular_angle_error_deg(returned.raw_angle_deg, start.raw_angle_deg)
        )
        if motion_deg < minimum_motion_deg:
            raise MotorPowerVerificationError(
                "Motor-power check failed: the encoder changed by only "
                f"{motion_deg:.3f}°. Verify the separate 5 V USB supply, "
                "ULN2003 power LED, common ground, and motor wiring."
            )
        if return_error_deg > maximum_return_error_deg:
            raise MotorPowerVerificationError(
                "Motor moved, but did not return close to its starting angle "
                f"(error {return_error_deg:.3f}°). Check for obstruction, "
                "slip, backlash, or wiring order."
            )
        return MotorMotionCheck(
            test_steps=test_steps,
            motion_deg=motion_deg,
            return_error_deg=return_error_deg,
            start=start,
            moved=moved,
            returned=returned,
        )

    def acquire_phi_calibration(
        self,
        revolutions: int,
        *,
        sample_step_count: int = 32,
        step_delay_ms: float = 75.0,
        should_abort: Callable[[], bool] = lambda: False,
        on_sample: Callable[[PhiCalibrationAcquisitionPoint], None] = (
            lambda _sample: None
        ),
    ) -> tuple[PhiCalibrationAcquisitionPoint, ...]:
        """Acquire a guarded 360° or 720° angle+magnitude rotation scan."""

        if revolutions not in (1, 2):
            raise ValueError("Detailed calibration must use one or two revolutions")
        if (
            isinstance(sample_step_count, bool)
            or not isinstance(sample_step_count, int)
            or sample_step_count < 1
        ):
            raise ValueError("sample_step_count must be a positive integer")
        if not math.isfinite(step_delay_ms) or step_delay_ms <= 0:
            raise ValueError("step_delay_ms must be finite and positive")
        steps_per_revolution = self.angular_stage.nominal_steps_per_revolution
        if steps_per_revolution % sample_step_count:
            raise ValueError(
                "sample_step_count must divide the configured steps per revolution"
            )
        total_intervals = revolutions * steps_per_revolution // sample_step_count
        samples: list[PhiCalibrationAcquisitionPoint] = []
        with self._command_lock:
            self._check_connected()
            self._establish_zero_output()
            initial = self.angular_stage.set_zero()

            def record(index: int, reading: PhiReading) -> None:
                travel_phi_deg = (
                    index * sample_step_count * 360.0 / steps_per_revolution
                )
                sample = PhiCalibrationAcquisitionPoint(
                    index=index,
                    total=total_intervals,
                    travel_phi_deg=travel_phi_deg,
                    revolution=min(
                        revolutions,
                        int(travel_phi_deg // 360.0) + 1,
                    ),
                    reading=reading,
                )
                samples.append(sample)
                on_sample(sample)

            record(0, initial)
            for index in range(1, total_intervals + 1):
                if should_abort():
                    raise AngularMoveAborted("Detailed phi calibration was aborted")
                reading = self.angular_stage.move_steps(
                    sample_step_count,
                    step_delay_ms=step_delay_ms,
                    settle_s=0.0,
                )
                if should_abort():
                    raise AngularMoveAborted("Detailed phi calibration was aborted")
                record(index, reading)
            self.last_phi = self.angular_stage.set_zero()
        return tuple(samples)

    def move_stage_to_phi(
        self,
        target_phi_deg: float,
        *,
        step_delay_ms: float = 75.0,
        settle_s: float = 0.50,
        tolerance_deg: float = 2.0,
        maximum_corrections: int = 3,
        maximum_correction_deg: float = 12.0,
        maximum_chunk_steps: int = 256,
        should_abort: Callable[[], bool] = lambda: False,
        on_progress: Callable[[AngularMoveProgress], None] = lambda _progress: None,
    ) -> PhiReading:
        """Move to an absolute phi relative to the most recent stage zero.

        The nominal motor position performs the main move. The calibrated
        AS5600 ``(angle, magnitude)`` estimate then permits only small
        corrections, preventing a bad or ambiguous sensor reading from
        commanding a large unexpected movement.
        """

        values = (
            target_phi_deg,
            step_delay_ms,
            settle_s,
            tolerance_deg,
            maximum_correction_deg,
        )
        if not all(math.isfinite(float(value)) for value in values):
            raise ValueError("Angular positioning values must be finite")
        if step_delay_ms <= 0 or settle_s < 0 or tolerance_deg <= 0:
            raise ValueError("Step delay and tolerance must be positive; settle cannot be negative")
        if maximum_corrections < 0:
            raise ValueError("maximum_corrections cannot be negative")
        if (
            isinstance(maximum_chunk_steps, bool)
            or not isinstance(maximum_chunk_steps, int)
            or maximum_chunk_steps < 1
        ):
            raise ValueError("maximum_chunk_steps must be a positive integer")
        if maximum_correction_deg <= tolerance_deg:
            raise ValueError("maximum_correction_deg must exceed tolerance_deg")
        if self.angular_stage.calibration is None:
            raise AngularPositionError(
                "A phi calibration must be loaded before automatic angular movement"
            )

        steps_per_revolution = self.angular_stage.nominal_steps_per_revolution

        target_modulo = float(target_phi_deg) % 360.0

        def report_progress(
            phase: str,
            *,
            chunk_steps: int,
            remaining_steps: int,
            reading: PhiReading,
        ) -> None:
            error_deg = (
                None
                if reading.calibrated_phi_deg is None
                else circular_angle_error_deg(
                    target_modulo, reading.calibrated_phi_deg
                )
            )
            on_progress(
                AngularMoveProgress(
                    phase=phase,
                    target_phi_deg=target_modulo,
                    chunk_steps=chunk_steps,
                    remaining_steps=remaining_steps,
                    reading=reading,
                    error_deg=error_deg,
                )
            )

        def move_checked(steps: int, phase: str) -> PhiReading:
            remaining = steps
            reading: PhiReading | None = None
            while remaining:
                if should_abort():
                    raise AngularMoveAborted("Angular movement was aborted")
                direction = 1 if remaining > 0 else -1
                chunk = direction * min(abs(remaining), maximum_chunk_steps)
                remaining -= chunk
                reading = self.move_stage_steps(
                    chunk,
                    step_delay_ms=step_delay_ms,
                    settle_s=settle_s if remaining == 0 else 0.0,
                )
                report_progress(
                    phase,
                    chunk_steps=chunk,
                    remaining_steps=remaining,
                    reading=reading,
                )
            if reading is None:
                raise AngularPositionError("No motor movement was requested")
            return reading

        target_steps = round(float(target_phi_deg) * steps_per_revolution / 360.0)
        coarse_steps = target_steps - self.angular_stage.commanded_steps
        if coarse_steps:
            reading = move_checked(coarse_steps, "moving")
        else:
            with self._command_lock:
                self._check_connected()
                self._establish_zero_output()
                if settle_s:
                    self._sleep(settle_s)
                reading = self.angular_stage.read_phi()
                self.last_phi = reading

        for correction_index in range(maximum_corrections + 1):
            if reading.calibrated_phi_deg is None:
                raise AngularPositionError(
                    "The angular-stage reading did not contain calibrated phi"
                )
            error_deg = circular_angle_error_deg(
                target_modulo, reading.calibrated_phi_deg
            )
            if abs(error_deg) <= tolerance_deg:
                report_progress(
                    "positioned",
                    chunk_steps=0,
                    remaining_steps=0,
                    reading=reading,
                )
                return reading
            if correction_index >= maximum_corrections:
                break
            if abs(error_deg) > maximum_correction_deg:
                raise AngularPositionError(
                    f"Phi feedback differs from target by {error_deg:+.3f}°; "
                    "automatic correction was blocked"
                )
            correction_steps = round(error_deg * steps_per_revolution / 360.0)
            if correction_steps == 0:
                break
            reading = move_checked(correction_steps, "correcting")

        measured = reading.calibrated_phi_deg
        error = circular_angle_error_deg(target_modulo, measured or 0.0)
        raise AngularPositionError(
            f"Could not reach phi={target_modulo:.3f}° within "
            f"±{tolerance_deg:.3f}°; measured {measured:.3f}° "
            f"(error {error:+.3f}°)"
        )
