"""MOKE Control V4 backend with guarded motor and raw-phi control."""

from __future__ import annotations

from typing import Any

from drivers.angular_stage import PhiReading, PicoAngularStage
from drivers.pico_serial import PicoSerial
from drivers.tektronix_pws4305 import TektronixPWS4305

from .backend_v3 import (
    DEFAULT_HARDWARE_LIMITS_PATH,
    MokeHardwareController,
    load_hardware_limits,
)


class MokeHardwareControllerV4(MokeHardwareController):
    """V3 measurement controller plus a motor/AS5600 angular stage."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.angular_stage = PicoAngularStage(self.pico)
        self.last_phi: PhiReading | None = None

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
        limits_path=DEFAULT_HARDWARE_LIMITS_PATH,
    ) -> "MokeHardwareControllerV4":
        if not power_supply_resource.strip():
            raise ValueError("A PWS4305 VISA resource is required")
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
        status = super().connect()
        try:
            self.last_phi = self.angular_stage.set_zero()
        except Exception:
            try:
                super().disconnect()
            finally:
                self.last_phi = None
            raise
        return {**status, "phi": self.last_phi}

    def read_phi(self) -> PhiReading:
        with self._command_lock:
            self._check_connected()
            self.last_phi = self.angular_stage.read_phi()
            return self.last_phi

    def load_phi_calibration(self, path) -> dict[str, Any]:
        with self._command_lock:
            calibration = self.angular_stage.load_calibration(path)
            return {
                "path": str(calibration.source),
                "points": len(calibration.points),
                "phi_min_deg": calibration.phi_min_deg,
                "phi_max_deg": calibration.phi_max_deg,
            }

    def clear_phi_calibration(self) -> None:
        with self._command_lock:
            self.angular_stage.clear_calibration()

    def set_phi_zero(self) -> PhiReading:
        with self._command_lock:
            self._check_connected()
            self._establish_zero_output()
            self.last_phi = self.angular_stage.set_zero()
            return self.last_phi

    def quick_calibrate_phi_zero(self) -> PhiReading:
        """Use the present angle+magnitude pair as sample-relative phi zero."""

        with self._command_lock:
            self._check_connected()
            self._establish_zero_output()
            self.last_phi = self.angular_stage.quick_calibrate_zero()
            return self.last_phi

    def move_stage_steps(
        self,
        steps: int,
        *,
        step_delay_ms: float = 75.0,
        settle_s: float = 0.20,
    ) -> PhiReading:
        """Move only after the supply is at verified zero with output off."""

        with self._command_lock:
            self._check_connected()
            self._establish_zero_output()
            self.last_phi = self.angular_stage.move_steps(
                steps,
                step_delay_ms=step_delay_ms,
                settle_s=settle_s,
            )
            return self.last_phi

    def release_stage(self) -> dict[str, Any]:
        with self._command_lock:
            self._check_connected()
            return self.angular_stage.release()

    def safe_stop(self) -> None:
        try:
            self.angular_stage.release()
        finally:
            super().safe_stop()

