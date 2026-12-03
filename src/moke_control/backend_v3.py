"""Safety-focused hardware backend for MOKE Control V3.

The backend keeps hardware sequencing out of Tkinter.  Construction and
``connect()`` are passive with respect to the PWS4305 output: they open
communications and query identities only.  Output commands are issued only by
``run_sweep()``, ``safe_stop()``, ``emergency_stop()``, or ``disconnect()``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
import sys
import threading
import time
from typing import Any, Callable

from .sweep_profile import build_loop_current_profile


class HardwareBackendError(RuntimeError):
    """Base error raised by the V3 hardware backend."""


class SafetyInterlockError(HardwareBackendError):
    """Raised when zero current cannot be established for relay switching."""


class SweepAborted(HardwareBackendError):
    """Raised after an orderly user-requested sweep abort."""


RESOURCE_ROOT = Path(
    getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2])
)
DEFAULT_HARDWARE_LIMITS_PATH = RESOURCE_ROOT / "config" / "hardware_limits_v3.json"
EXPECTED_HARDWARE_LIMITS_SHA256 = (
    "e0513660d1d6d4e0f890008f85ec50ac87ec8de5004e334abd01fa9fb61b984a"
)


@dataclass(frozen=True)
class HardwareLimits:
    maximum_current_A: float
    maximum_voltage_V: float
    zero_current_tolerance_A: float
    delay_before_relay_switch_s: float
    delay_after_relay_switch_s: float
    zero_sample_interval_s: float
    zero_required_consecutive_samples: int
    zero_verification_timeout_s: float
    signal_check_step_delay_ms: float
    alignment_step_delay_ms: float
    minimum_points_per_loop: int
    default_starting_current_A: float
    default_maximum_current_A: float
    default_minimum_current_A: float
    default_loops: int
    default_points_per_loop: int
    default_dwell_s: float

    def validate(self) -> None:
        positive_values = {
            "maximum_current_A": self.maximum_current_A,
            "maximum_voltage_V": self.maximum_voltage_V,
            "zero_verification_timeout_s": self.zero_verification_timeout_s,
            "signal_check_step_delay_ms": self.signal_check_step_delay_ms,
            "alignment_step_delay_ms": self.alignment_step_delay_ms,
        }
        for name, value in positive_values.items():
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be a finite positive number")
        non_negative_values = {
            "zero_current_tolerance_A": self.zero_current_tolerance_A,
            "delay_before_relay_switch_s": self.delay_before_relay_switch_s,
            "delay_after_relay_switch_s": self.delay_after_relay_switch_s,
            "zero_sample_interval_s": self.zero_sample_interval_s,
        }
        for name, value in non_negative_values.items():
            if not math.isfinite(value) or value < 0:
                raise ValueError(f"{name} must be finite and non-negative")
        if (
            isinstance(self.zero_required_consecutive_samples, bool)
            or self.zero_required_consecutive_samples < 1
        ):
            raise ValueError("zero_required_consecutive_samples must be at least 1")
        if (
            isinstance(self.minimum_points_per_loop, bool)
            or self.minimum_points_per_loop < 5
        ):
            raise ValueError("minimum_points_per_loop must be at least 5")
        if (
            not math.isfinite(self.default_maximum_current_A)
            or self.default_maximum_current_A <= 0
            or self.default_maximum_current_A > self.maximum_current_A
        ):
            raise ValueError(
                "default_maximum_current_A must be positive and no greater than "
                "maximum_current_A"
            )
        if (
            not math.isfinite(self.default_minimum_current_A)
            or self.default_minimum_current_A >= self.default_maximum_current_A
        ):
            raise ValueError(
                "default_minimum_current_A must be finite and below the default maximum"
            )
        if not (
            self.default_minimum_current_A
            <= self.default_starting_current_A
            <= self.default_maximum_current_A
        ):
            raise ValueError(
                "default_starting_current_A must lie between default minimum and maximum"
            )
        if isinstance(self.default_loops, bool) or self.default_loops < 1:
            raise ValueError("default_loops must be a positive integer")
        if (
            isinstance(self.default_points_per_loop, bool)
            or self.default_points_per_loop < self.minimum_points_per_loop
        ):
            raise ValueError(
                "default_points_per_loop cannot be below minimum_points_per_loop"
            )
        if not math.isfinite(self.default_dwell_s) or self.default_dwell_s < 0:
            raise ValueError("default_dwell_s must be finite and non-negative")


def load_hardware_limits(
    path: Path | str = DEFAULT_HARDWARE_LIMITS_PATH,
) -> HardwareLimits:
    """Load and strictly validate the non-UI V3 hardware limits file."""

    source = Path(path)
    try:
        raw = source.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        if source.resolve() == DEFAULT_HARDWARE_LIMITS_PATH.resolve() and (
            digest != EXPECTED_HARDWARE_LIMITS_SHA256
        ):
            raise ValueError(
                "integrity check failed; the approved limits file was modified"
            )
        document = json.loads(raw.decode("utf-8"))
        if document.get("schema_version") != 1:
            raise ValueError("schema_version must be 1")
        supply = document["power_supply"]
        relay = document["relay_interlock"]
        rotation_stage = document["rotation_stage"]
        sweep = document["sweep"]
        defaults = sweep["defaults"]
        limits = HardwareLimits(
            maximum_current_A=float(supply["maximum_current_A"]),
            maximum_voltage_V=float(supply["maximum_voltage_V"]),
            zero_current_tolerance_A=float(relay["zero_current_tolerance_A"]),
            delay_before_relay_switch_s=float(
                relay["delay_before_relay_switch_s"]
            ),
            delay_after_relay_switch_s=float(
                relay["delay_after_relay_switch_s"]
            ),
            zero_sample_interval_s=float(relay["sample_interval_s"]),
            zero_required_consecutive_samples=int(
                relay["required_consecutive_samples"]
            ),
            zero_verification_timeout_s=float(relay["verification_timeout_s"]),
            signal_check_step_delay_ms=float(
                rotation_stage["signal_check_step_delay_ms"]
            ),
            alignment_step_delay_ms=float(
                rotation_stage["alignment_step_delay_ms"]
            ),
            minimum_points_per_loop=int(sweep["minimum_points_per_loop"]),
            default_starting_current_A=float(defaults["starting_current_A"]),
            default_maximum_current_A=float(defaults["maximum_current_A"]),
            default_minimum_current_A=float(defaults["minimum_current_A"]),
            default_loops=int(defaults["loops"]),
            default_points_per_loop=int(defaults["points_per_loop"]),
            default_dwell_s=float(defaults["dwell_s"]),
        )
    except (
        OSError,
        UnicodeDecodeError,
        KeyError,
        TypeError,
        json.JSONDecodeError,
        ValueError,
    ) as exc:
        raise HardwareBackendError(
            f"Cannot load hardware limits from {source}: {exc}"
        ) from exc
    limits.validate()
    return limits


@dataclass(frozen=True)
class HardwareSweepPoint:
    loop: int
    point_in_loop: int
    branch: str
    current_A: float


@dataclass(frozen=True)
class HardwareReading:
    point: HardwareSweepPoint
    measured_at: datetime
    polarity: str
    commanded_current_A: float
    measured_current_A: float
    measured_voltage_V: float
    lockin_x_V: float | None = None
    lockin_y_V: float | None = None
    lockin_r_V: float | None = None
    lockin_theta_deg: float | None = None
    lockin_status: int | None = None
    lockin_overload: bool | None = None


def build_zero_origin_sequence(
    maximum_current_A: float,
    loops: int,
    points_per_loop: int,
    *,
    starting_current_A: float = 0.0,
    minimum_current_A: float | None = None,
    minimum_points_per_loop: int = 5,
) -> tuple[HardwareSweepPoint, ...]:
    """Build exact-count ``start -> max -> min -> max`` current loops."""

    if not math.isfinite(maximum_current_A) or maximum_current_A <= 0:
        raise ValueError("maximum_current_A must be a finite positive number")
    minimum = (
        -float(maximum_current_A)
        if minimum_current_A is None
        else float(minimum_current_A)
    )
    starting = float(starting_current_A)
    if not math.isfinite(minimum) or minimum >= maximum_current_A:
        raise ValueError("minimum_current_A must be finite and below maximum")
    if not math.isfinite(starting) or not minimum <= starting <= maximum_current_A:
        raise ValueError(
            "starting_current_A must be finite and between minimum and maximum"
        )
    if isinstance(loops, bool) or not isinstance(loops, int) or loops < 1:
        raise ValueError("loops must be a positive integer")
    if (
        isinstance(points_per_loop, bool)
        or not isinstance(points_per_loop, int)
        or points_per_loop < minimum_points_per_loop
    ):
        raise ValueError(
            "points_per_loop must be an integer of at least "
            f"{minimum_points_per_loop}"
        )

    result: list[HardwareSweepPoint] = []
    for loop_index in range(1, loops + 1):
        profile = build_loop_current_profile(
            starting,
            float(maximum_current_A),
            minimum,
            points_per_loop,
        )
        for point_index, (branch, current_A) in enumerate(profile, start=1):
            result.append(
                HardwareSweepPoint(
                    loop=loop_index,
                    point_in_loop=point_index,
                    branch=branch,
                    current_A=current_A,
                )
            )
    return tuple(result)


class MokeHardwareController:
    """Coordinate the PWS4305, Pico relay and optional Anfatec lock-in."""

    def __init__(
        self,
        power_supply: Any,
        pico: Any,
        *,
        lockin: Any | None = None,
        limits: HardwareLimits | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.limits = limits if limits is not None else load_hardware_limits()
        self.limits.validate()
        self.power_supply = power_supply
        self.pico = pico
        self.lockin = lockin
        self._sleep = sleep
        self.connected = False
        self.power_supply_identity = ""
        self.pico_identity: dict[str, Any] = {}
        self.lockin_identity = ""
        self._polarity = "positive"
        self._output_enabled = False
        self._command_lock = threading.RLock()
        self._emergency_requested = threading.Event()

    @classmethod
    def from_resources(
        cls,
        power_supply_resource: str,
        *,
        pico_port: str | None = None,
        use_lockin: bool = False,
        lockin_time_constant_index: int = 12,
        lockin_roll_off_index: int = 2,
        lockin_hard_gain: int = 1,
        limits_path: Path | str = DEFAULT_HARDWARE_LIMITS_PATH,
    ) -> MokeHardwareController:
        if not power_supply_resource.strip():
            raise ValueError("A PWS4305 VISA resource is required")
        from drivers.pico_serial import PicoSerial
        from drivers.tektronix_pws4305 import TektronixPWS4305

        lockin = None
        if use_lockin:
            from drivers.anafatec_usblockin250 import AnafatecLockIn250
            lockin = AnafatecLockIn250(
                simulation=False,
                time_constant_index=lockin_time_constant_index,
                roll_off_index=lockin_roll_off_index,
                hard_gain=lockin_hard_gain,
                reference_mode=1,
            )

        return cls(
            TektronixPWS4305(
                resource_name=power_supply_resource.strip(), simulation=False
            ),
            PicoSerial(port=pico_port or None),
            lockin=lockin,
            limits=load_hardware_limits(limits_path),
        )

    def connect(self) -> dict[str, Any]:
        """Connect instruments without changing the PWS4305 output."""

        with self._command_lock:
            if self.connected:
                return self.status()
            supply_connected = False
            try:
                self.power_supply.connect()
                supply_connected = True
                self.power_supply_identity = self.power_supply.identify()
                self.pico.connect()
                self.pico_identity = self.pico.firmware_version()
                self.pico.ping()
                if self.lockin is not None:
                    self.lockin.connect()
                    self.lockin_identity = self.lockin.identify()
            except Exception:
                try:
                    if self.lockin is not None:
                        self.lockin.disconnect()
                finally:
                    try:
                        self.pico.disconnect()
                    finally:
                        if supply_connected:
                            self.power_supply.disconnect()
                raise
            self.connected = True
            return self.status()

    def status(self) -> dict[str, Any]:
        return {
            "connected": self.connected,
            "power_supply": self.power_supply_identity,
            "pico": dict(self.pico_identity),
            "polarity": self._polarity,
            "output_enabled": self._output_enabled,
            "lockin": self.lockin_identity if self.lockin is not None else "not_used",
        }

    def read_lockin(self) -> dict[str, Any]:
        """Read the connected Anfatec without changing its configuration."""

        with self._command_lock:
            self._check_connected()
            if self.lockin is None:
                raise HardwareBackendError("The Anfatec lock-in is not enabled")
            return dict(self.lockin.read_V())

    def _check_connected(self) -> None:
        if not self.connected:
            raise HardwareBackendError("Hardware controller is not connected")

    def _measure_zero_current(self) -> float:
        consecutive = 0
        last_measured = math.inf
        deadline = time.monotonic() + self.limits.zero_verification_timeout_s
        while True:
            measured = abs(float(self.power_supply.measure_current()))
            last_measured = measured
            if not math.isfinite(measured):
                raise SafetyInterlockError(
                    "PWS4305 returned a non-finite current reading"
                )
            if measured <= self.limits.zero_current_tolerance_A:
                consecutive += 1
                if consecutive >= self.limits.zero_required_consecutive_samples:
                    return measured
            else:
                consecutive = 0
            if time.monotonic() >= deadline:
                raise SafetyInterlockError(
                    f"Relay switch blocked: measured current {last_measured:.6g} A "
                    f"did not remain below the configured "
                    f"{self.limits.zero_current_tolerance_A:.6g} A tolerance"
                )
            self._sleep(self.limits.zero_sample_interval_s)

    def _establish_zero_output(self) -> None:
        self.power_supply.set_current(0.0)
        self.power_supply.output_off()
        self._output_enabled = False
        self._measure_zero_current()

    def _set_polarity_at_zero(self, polarity: str) -> None:
        if polarity not in {"positive", "negative"}:
            raise ValueError("polarity must be 'positive' or 'negative'")
        self._establish_zero_output()
        self._sleep(self.limits.delay_before_relay_switch_s)
        self.pico.set_polarity(polarity, current_is_zero=True)
        self._polarity = polarity
        self._sleep(self.limits.delay_after_relay_switch_s)

    def _wait(self, dwell_s: float, should_abort: Callable[[], bool]) -> None:
        if dwell_s <= 0:
            return
        deadline = time.monotonic() + dwell_s
        while True:
            if should_abort():
                raise SweepAborted("Sweep abort requested")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            self._sleep(min(remaining, 0.05))

    def run_sweep(
        self,
        *,
        maximum_current_A: float,
        starting_current_A: float = 0.0,
        minimum_current_A: float | None = None,
        loops: int,
        points_per_loop: int,
        dwell_s: float,
        on_point: Callable[[int, int, HardwareReading], None],
        should_abort: Callable[[], bool] = lambda: False,
        wait_until_ready: Callable[[], bool] = lambda: True,
    ) -> None:
        """Run a complete sweep and report supply and optional lock-in data."""

        if not math.isfinite(dwell_s) or dwell_s < 0:
            raise ValueError("dwell_s must be finite and non-negative")
        sequence = build_zero_origin_sequence(
            maximum_current_A,
            loops,
            points_per_loop,
            starting_current_A=starting_current_A,
            minimum_current_A=minimum_current_A,
            minimum_points_per_loop=self.limits.minimum_points_per_loop,
        )
        minimum = (
            -maximum_current_A
            if minimum_current_A is None
            else minimum_current_A
        )
        if max(abs(maximum_current_A), abs(minimum), abs(starting_current_A)) > (
            self.limits.maximum_current_A
        ):
            raise ValueError(
                f"Selected current range exceeds the configured hardware limit of "
                f"{self.limits.maximum_current_A:g} A"
            )
        self._check_connected()
        total = len(sequence)
        self._emergency_requested.clear()

        try:
            with self._command_lock:
                initial_polarity = (
                    "negative" if starting_current_A < 0 else "positive"
                )
                self._set_polarity_at_zero(initial_polarity)
            for index, point in enumerate(sequence, start=1):
                if (
                    self._emergency_requested.is_set()
                    or should_abort()
                    or not wait_until_ready()
                ):
                    raise SweepAborted("Sweep abort requested")

                with self._command_lock:
                    if self._emergency_requested.is_set():
                        raise SweepAborted("Emergency stop requested")
                    desired_polarity = (
                        "negative" if point.current_A < 0 else "positive"
                    )
                    if desired_polarity != self._polarity:
                        self._set_polarity_at_zero(desired_polarity)

                    magnitude_A = abs(point.current_A)
                    ramp_current = getattr(
                        self.power_supply,
                        "ramp_current",
                        None,
                    )
                    if point.point_in_loop == 1 and callable(ramp_current):
                        if magnitude_A > 0 and not self._output_enabled:
                            self.power_supply.set_current(0.0)
                            self.power_supply.output_on()
                            self._output_enabled = True
                        ramp_current(magnitude_A)
                    else:
                        self.power_supply.set_current(magnitude_A)
                    if magnitude_A > 0 and not self._output_enabled:
                        self.power_supply.output_on()
                        self._output_enabled = True

                self._wait(
                    dwell_s,
                    lambda: self._emergency_requested.is_set() or should_abort(),
                )
                with self._command_lock:
                    if self._emergency_requested.is_set():
                        raise SweepAborted("Emergency stop requested")
                    measured_current_A = float(self.power_supply.measure_current())
                    measured_voltage_V = float(self.power_supply.measure_voltage())
                    lockin_values = self.lockin.read_V() if self.lockin is not None else {}
                    signed_measured_current_A = (
                        -abs(measured_current_A)
                        if self._polarity == "negative"
                        else abs(measured_current_A)
                    )
                    reading = HardwareReading(
                        point=point,
                        measured_at=datetime.now().astimezone(),
                        polarity=self._polarity,
                        commanded_current_A=point.current_A,
                        measured_current_A=signed_measured_current_A,
                        measured_voltage_V=measured_voltage_V,
                        lockin_x_V=_optional_float(lockin_values.get("X_V")),
                        lockin_y_V=_optional_float(lockin_values.get("Y_V")),
                        lockin_r_V=_optional_float(lockin_values.get("R_V")),
                        lockin_theta_deg=_optional_float(lockin_values.get("theta_deg")),
                        lockin_status=_optional_int(lockin_values.get("status")),
                        lockin_overload=_optional_bool(lockin_values.get("overload")),
                    )
                    if math.isclose(magnitude_A, 0.0, abs_tol=1e-15):
                        self._establish_zero_output()
                on_point(index, total, reading)
        except BaseException:
            try:
                self.safe_stop()
            except Exception:
                pass
            raise
        else:
            self.safe_stop()

    def safe_stop(self) -> None:
        """Set zero, disable output, and restore positive polarity if verified."""

        with self._command_lock:
            self._check_connected()
            self._establish_zero_output()
            self.pico.set_polarity("positive", current_is_zero=True)
            self._polarity = "positive"

    def emergency_stop(self) -> None:
        """Best-effort independent stop commands; raise if any command fails."""

        self._emergency_requested.set()
        with self._command_lock:
            self._check_connected()
            errors: list[str] = []
            try:
                self.power_supply.emergency_stop()
                self._output_enabled = False
            except Exception as exc:
                errors.append(f"PWS4305: {exc}")
            try:
                self.pico.abort()
            except Exception as exc:
                errors.append(f"Pico abort: {exc}")
            try:
                self._measure_zero_current()
                self.pico.set_polarity("positive", current_is_zero=True)
                self._polarity = "positive"
            except Exception as exc:
                errors.append(f"relay safe state: {exc}")
            if errors:
                raise HardwareBackendError("; ".join(errors))

    def disconnect(self) -> None:
        """Safely stop, then close both communication channels."""

        with self._command_lock:
            if not self.connected:
                return
            errors: list[str] = []
            try:
                self.safe_stop()
            except Exception as exc:
                errors.append(f"safe stop: {exc}")
            try:
                if self.lockin is not None:
                    self.lockin.disconnect()
            except Exception as exc:
                errors.append(f"Anfatec disconnect: {exc}")
            try:
                self.pico.disconnect()
            except Exception as exc:
                errors.append(f"Pico disconnect: {exc}")
            try:
                self.power_supply.disconnect()
            except Exception as exc:
                errors.append(f"PWS4305 disconnect: {exc}")
            self.connected = False
            if errors:
                raise HardwareBackendError("; ".join(errors))


def _optional_float(value: Any) -> float | None:
    return None if value is None else float(value)


def _optional_int(value: Any) -> int | None:
    return None if value is None else int(value)


def _optional_bool(value: Any) -> bool | None:
    return None if value is None else bool(value)
