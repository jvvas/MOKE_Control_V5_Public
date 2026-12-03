"""MOKE Control V5 with automated calibrated hardware angular scans."""

from __future__ import annotations

import csv
from datetime import datetime
import json
import math
from pathlib import Path
from queue import Empty, Queue
import threading
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Callable

from drivers.phi_calibration_builder import build_phi_calibration

from .backend_v3 import HardwareReading, SweepAborted
from .backend_v5 import (
    AngularSignalCheckPoint,
    AngularSignalMotionProgress,
    AngularMoveAborted,
    AngularMoveProgress,
    MokeHardwareControllerV5,
    PhiCalibrationAcquisitionPoint,
    validate_angular_signal_check,
)
from .frontend import (
    Hdf5DependencyError,
    SampleMetadata,
    SweepConfig,
    USER_CONFIG_DIRECTORY,
    calculate_coercivity,
    correct_drift_from_repeated_loops,
    safe_filename,
)
from .frontend_v2 import AngularScanConfig
from .frontend_v3 import _nan_if_none
from .frontend_v4 import MokeFrontendV4
from .storage_v5 import (
    CsvHardwareAngularMeasurementWriter,
    Hdf5HardwareAngularMeasurementWriter,
)


class MokeFrontendV5(MokeFrontendV4):
    """V4 interface plus end-to-end hardware angular acquisition."""

    HARDWARE_CONTROLLER_CLASS = MokeHardwareControllerV5
    SIGNAL_CHECK_ANGLES = tuple(float(angle) for angle in range(0, 361, 5))

    def __init__(self, master: tk.Tk) -> None:
        self._hardware_angular_active = False
        self._calibration_scan_active = False
        self._signal_check_active = False
        self._alignment_active = False
        self._angular_preflight_signature: tuple[object, ...] | None = None
        self._calibration_requested_revolutions = 0
        self._calibration_last_percent = 0.0
        self._calibration_events: Queue[tuple[str, object]] = Queue()
        super().__init__(master)
        self._log(
            "MOKE Control V5 loaded. Calibrated hardware angular scans are enabled."
        )
        self.after(self.POLL_MS, self._poll_calibration_events)

    def _configure_window(self) -> None:
        super()._configure_window()
        self.master.title("MOKE Control V5 · Amity")

    def _build_rotation_feedback(self, parent: ttk.Frame, *, row: int) -> None:
        super()._build_rotation_feedback(parent, row=row)
        self.angular_signal_check_button = ttk.Button(
            self.rotation_feedback_actions,
            text="Check signal\nvs angle",
            command=self._start_angular_signal_preflight,
        )
        self.angular_signal_check_button.pack(fill="x")
        self.angular_align_button = ttk.Button(
            self.rotation_feedback_actions,
            text="Align",
            command=self._start_alignment_rotation,
        )
        self.angular_align_button.pack(fill="x", pady=(self._px(4), 0))
        self.rotation_feedback_label.configure(font=("Arial", 9, "bold"))
        self.rotation_feedback_content.bind(
            "<Configure>",
            self._fit_rotation_feedback_text,
            add="+",
        )

    def _fit_rotation_feedback_text(self, event: tk.Event) -> None:
        """Use all text width left between the icon and action button."""

        available_width = max(self._px(80), int(event.width) - self._px(2))
        if int(self.rotation_feedback_label.cget("wraplength")) != available_width:
            self.rotation_feedback_label.configure(wraplength=available_width)

    def _build_status_card(self, parent: ttk.Frame) -> None:
        super()._build_status_card(parent)
        calibration_row = ttk.Frame(self.angular_stage_panel, style="Card.TFrame")
        calibration_row.grid(
            row=0,
            column=0,
            columnspan=3,
            sticky="e",
            padx=(self._px(8), 0),
            pady=(2, 5),
        )
        calibration_row.columnconfigure((0, 1), weight=0)
        self.phi_quick_calibration_button = ttk.Button(
            calibration_row,
            text="Quick calibrate",
            command=lambda: self._start_stage_action("quick_zero"),
        )
        self.phi_quick_calibration_button.grid(
            row=0, column=0, sticky="ew", padx=(0, 2)
        )
        self.phi_360_calibration_button = ttk.Button(
            calibration_row,
            text="Detailed 360°",
            command=lambda: self._start_detailed_calibration(1),
        )
        self.phi_360_calibration_button.grid(
            row=0, column=1, sticky="ew", padx=(2, 0)
        )
        self._calibration_widgets = self._calibration_widgets + (
            self.phi_quick_calibration_button,
            self.phi_360_calibration_button,
        )

    def _toggle_connection(self) -> None:
        """Invalidate a cached angular preflight across connections."""

        if not self._connected:
            self._angular_preflight_signature = None
        super()._toggle_connection()
        if not self._connected:
            self._angular_preflight_signature = None
            self._set_controls("offline")

    def _set_controls(self, state: str) -> None:
        super()._set_controls(state)
        if not hasattr(self, "angular_enable_checkboxes"):
            return
        running = state == "running"
        emergency = state == "emergency" or self._emergency_latched
        # Hardware Start can perform the complete preflight automatically.
        angular_allowed = not self._using_hardware() or self._connected
        if not angular_allowed and self.angular_scan_enabled.get():
            self.angular_scan_enabled.set(False)
            self._update_start_button_text()
        for checkbox in self.angular_enable_checkboxes:
            checkbox.configure(
                state=(
                    "normal"
                    if angular_allowed and not running and not emergency
                    else "disabled"
                )
            )
        if hasattr(self, "angular_signal_check_button"):
            signal_check_enabled = (
                self._using_hardware()
                and self._connected
                and self.use_anafatec.get()
                and not running
                and not emergency
                and not self._stage_busy
            )
            self.angular_signal_check_button.configure(
                state="normal" if signal_check_enabled else "disabled"
            )
        if hasattr(self, "angular_align_button"):
            alignment_enabled = (
                self._using_hardware()
                and self._connected
                and not running
                and not emergency
                and not self._stage_busy
            )
            self.angular_align_button.configure(
                state="normal" if alignment_enabled else "disabled"
            )

    def _start_stage_action(self, action: str) -> None:
        if action not in {"read", "release"}:
            self._angular_preflight_signature = None
        super()._start_stage_action(action)

    def _angular_preflight_key(
        self,
        angular: AngularScanConfig,
        step_delay_ms: float,
    ) -> tuple[object, ...]:
        return (
            id(self.hardware_controller),
            tuple(round(angle, 9) for angle in angular.angles),
            round(step_delay_ms, 6),
            round(angular.settle_s, 6),
            self.phi_calibration_path.get().strip(),
            self.lockin_time_constant.get(),
            self.lockin_roll_off.get(),
            self.lockin_dynamic_gain.get(),
        )

    def _write_angular_signal_check(
        self,
        samples: tuple[AngularSignalCheckPoint, ...],
    ) -> Path:
        save_directory = Path(self.save_directory.get()).expanduser()
        save_directory.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now().astimezone()
        sample_label = safe_filename(self.sample_name.get().strip() or "sample")
        path = save_directory / (
            f"{sample_label}_angular_signal_check_{timestamp:%Y%m%d_%H%M%S}.csv"
        )
        with path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(
                (
                    "target_phi_deg",
                    "calibrated_phi_deg",
                    "raw_sensor_angle_deg",
                    "sensor_magnitude",
                    "X_V",
                    "Y_V",
                    "R_V",
                    "theta_deg",
                    "status",
                    "overload",
                )
            )
            for sample in samples:
                reading = sample.reading
                values = sample.lockin
                writer.writerow(
                    (
                        sample.target_phi_deg,
                        ""
                        if reading.calibrated_phi_deg is None
                        else reading.calibrated_phi_deg,
                        reading.raw_angle_deg,
                        reading.magnitude,
                        values.get("X_V", ""),
                        values.get("Y_V", ""),
                        values.get("R_V", ""),
                        values.get("theta_deg", ""),
                        values.get("status", ""),
                        int(bool(values.get("overload", False))),
                    )
                )
        return path

    def _execute_angular_preflight(
        self,
        controller: MokeHardwareControllerV5,
        angular: AngularScanConfig,
        step_delay_ms: float,
        emit: Callable[[str, object], None],
    ) -> tuple[
        object,
        tuple[AngularSignalCheckPoint, ...],
        dict[str, float | int],
        Path,
    ]:
        """Run quick calibration and the full-rotation signal check."""

        signal_check_step_delay_ms = min(
            step_delay_ms,
            controller.limits.signal_check_step_delay_ms,
        )
        quick_zero = controller.quick_calibrate_phi_zero()
        emit("preflight_quick_calibration", quick_zero)
        samples = controller.acquire_angular_signal_check(
            self.SIGNAL_CHECK_ANGLES,
            step_delay_ms=signal_check_step_delay_ms,
            settle_s=angular.settle_s,
            should_abort=self._abort.is_set,
            on_sample=lambda sample: emit("preflight_sample", sample),
            on_motion=lambda progress: emit("preflight_motion", progress),
        )
        summary = validate_angular_signal_check(samples)
        path = self._write_angular_signal_check(samples)
        return quick_zero, samples, summary, path

    def _start_angular_signal_preflight(self) -> None:
        controller = self.hardware_controller
        if not self._connected or controller is None:
            messagebox.showinfo("Connect first", "Connect V5 hardware first.")
            return
        if controller.lockin is None:
            messagebox.showerror(
                "Anfatec required",
                "Enable and connect the Anfatec before checking signal versus angle.",
            )
            return
        if self._stage_busy or self._hardware_run_active:
            return
        try:
            angular = self._read_angular_config()
            step_delay_ms = float(self.stage_step_delay_ms.get())
            if step_delay_ms <= 0:
                raise ValueError("Stage delay must be positive")
        except ValueError as exc:
            messagebox.showerror("Invalid angular preflight setting", str(exc))
            return
        steps_per_revolution = controller.angular_stage.nominal_steps_per_revolution
        signal_check_step_delay_ms = min(
            step_delay_ms,
            controller.limits.signal_check_step_delay_ms,
        )
        travel_steps = 0
        previous_steps = 0
        for angle in self.SIGNAL_CHECK_ANGLES:
            target_steps = round(angle * steps_per_revolution / 360.0)
            travel_steps += abs(target_steps - previous_steps)
            previous_steps = target_steps
        equivalent_zero = round(previous_steps / steps_per_revolution) * steps_per_revolution
        travel_steps += abs(equivalent_zero - previous_steps)
        minutes = travel_steps * signal_check_step_delay_ms / 60_000.0
        if not messagebox.askyesno(
            "Angular signal preflight",
            "Run quick angle calibration and acquire Anfatec "
            f"readings through a full 360° at all "
            f"{len(self.SIGNAL_CHECK_ANGLES)} check angles?\n\n"
            f"Estimated motor time: {minutes:.1f} minutes at "
            f"{signal_check_step_delay_ms:g} ms/step. The normal angular "
            f"movement setting remains {step_delay_ms:g} ms/step. The PWS4305 output "
            "will remain off and the stage will return to its starting orientation.",
        ):
            return
        self._abort.clear()
        self._angular_preflight_signature = None
        self._signal_check_active = True
        self._stage_busy = True
        self._set_controls("running")
        self.progress.configure(value=0, maximum=100)
        self.progress_text.set("Angular preflight · verifying motor motion…")
        self.rotation_stage_feedback.set(
            "Preflight running · motor, quick calibration, then Anfatec at all angles"
        )
        signature = self._angular_preflight_key(angular, step_delay_ms)

        def emit(event: str, payload: object) -> None:
            self._calibration_events.put((event, payload))

        def worker() -> None:
            try:
                result = self._execute_angular_preflight(
                    controller, angular, step_delay_ms, emit
                )
            except AngularMoveAborted:
                self._calibration_events.put(("preflight_aborted", None))
            except Exception as exc:
                self._calibration_events.put(("preflight_error", str(exc)))
            else:
                self._calibration_events.put(
                    ("preflight_complete", (signature, result))
                )

        self._worker = threading.Thread(target=worker, daemon=True)
        self._worker.start()

    def _start_alignment_rotation(self) -> None:
        """Run one fast, observable revolution for manual optical alignment."""

        controller = self.hardware_controller
        if not self._connected or controller is None:
            messagebox.showinfo("Connect first", "Connect V5 hardware first.")
            return
        if self._stage_busy or self._hardware_run_active:
            return

        step_delay_ms = controller.limits.alignment_step_delay_ms
        steps_per_revolution = controller.angular_stage.nominal_steps_per_revolution
        estimated_seconds = steps_per_revolution * step_delay_ms / 1000.0
        if not messagebox.askyesno(
            "Fast alignment rotation",
            "Rotate the stage through one complete 360° revolution for manual "
            "optical alignment?\n\n"
            f"Speed: {step_delay_ms:g} ms/step\n"
            f"Estimated motor time: {estimated_seconds:.1f} seconds\n\n"
            "The PWS4305 output will remain off. Keep the stage clear. The stage "
            "finishes at the same nominal orientation.",
        ):
            return

        self._abort.clear()
        self._angular_preflight_signature = None
        self._alignment_active = True
        self._stage_busy = True
        self._set_controls("running")
        self.progress.configure(value=0, maximum=100)
        self.progress_text.set("Alignment rotation · 0.0% · starting…")
        self.rotation_stage_feedback.set(
            f"Aligning · fast 360° rotation at {step_delay_ms:g} ms/step"
        )

        def worker() -> None:
            try:
                samples = controller.acquire_phi_calibration(
                    1,
                    sample_step_count=32,
                    step_delay_ms=step_delay_ms,
                    should_abort=self._abort.is_set,
                    on_sample=lambda sample: self._calibration_events.put(
                        ("alignment_sample", sample)
                    ),
                )
                reading = controller.read_phi()
            except AngularMoveAborted:
                self._calibration_events.put(("alignment_aborted", None))
            except Exception as exc:
                self._calibration_events.put(("alignment_error", str(exc)))
            else:
                self._calibration_events.put(
                    ("alignment_complete", (reading, len(samples)))
                )

        self._worker = threading.Thread(target=worker, daemon=True)
        self._worker.start()

    @staticmethod
    def _fold_calibration_samples(
        samples: tuple[PhiCalibrationAcquisitionPoint, ...],
        revolutions: int,
    ) -> list[tuple[float, float, float]]:
        """Average corresponding angle+magnitude vectors across revolutions."""

        intervals = (len(samples) - 1) // revolutions
        rows = []
        for index in range(intervals + 1):
            observations = [
                samples[index + revolution * intervals].reading
                for revolution in range(revolutions)
            ]
            field_x = sum(
                reading.magnitude * math.cos(math.radians(reading.raw_angle_deg))
                for reading in observations
            ) / len(observations)
            field_y = sum(
                reading.magnitude * math.sin(math.radians(reading.raw_angle_deg))
                for reading in observations
            ) / len(observations)
            rows.append(
                (
                    index * 360.0 / intervals,
                    math.degrees(math.atan2(field_y, field_x)) % 360.0,
                    math.hypot(field_x, field_y),
                )
            )
        return rows

    def _write_detailed_calibration(
        self,
        samples: tuple[PhiCalibrationAcquisitionPoint, ...],
        revolutions: int,
    ):
        USER_CONFIG_DIRECTORY.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now().astimezone().strftime("%Y%m%d_%H%M%S")
        raw_path = USER_CONFIG_DIRECTORY / (
            f"phi_calibration_raw_{360 * revolutions}deg_{timestamp}.csv"
        )
        with raw_path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(
                (
                    "phi_deg",
                    "revolution",
                    "sensor_angle_deg",
                    "magnitude",
                    "agc",
                    "magnet_detected",
                )
            )
            for sample in samples:
                reading = sample.reading
                writer.writerow(
                    (
                        f"{sample.travel_phi_deg:.9g}",
                        sample.revolution,
                        f"{reading.raw_angle_deg:.9g}",
                        reading.magnitude,
                        "" if reading.agc is None else reading.agc,
                        "" if reading.magnet_detected is None else int(reading.magnet_detected),
                    )
                )

        fit_path = USER_CONFIG_DIRECTORY / (
            f"phi_calibration_fit_input_{timestamp}.csv"
        )
        with fit_path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(("phi_deg", "sensor_angle_deg", "magnitude"))
            writer.writerows(self._fold_calibration_samples(samples, revolutions))
        result = build_phi_calibration(
            fit_path,
            USER_CONFIG_DIRECTORY / "phi_calibration_auto.csv",
        )
        return raw_path, fit_path, result

    def _start_detailed_calibration(self, revolutions: int) -> None:
        self._angular_preflight_signature = None
        controller = self.hardware_controller
        if not self._connected or controller is None:
            messagebox.showinfo("Connect first", "Connect V5 hardware first.")
            return
        if self._stage_busy or self._hardware_run_active or self._calibration_scan_active:
            return
        minutes = 16 if revolutions == 1 else 31
        if not messagebox.askyesno(
            "Detailed phi calibration",
            f"Rotate the stage through {360 * revolutions}° and acquire angle "
            f"plus magnitude data?\n\nExpected duration: approximately {minutes} "
            "minutes. The PWS4305 output will remain off.",
        ):
            return
        try:
            step_delay_ms = float(self.stage_step_delay_ms.get())
            if step_delay_ms <= 0:
                raise ValueError("Stage delay must be positive")
        except ValueError as exc:
            messagebox.showerror("Invalid calibration setting", str(exc))
            return
        self._abort.clear()
        self._stage_busy = True
        self._calibration_scan_active = True
        self._calibration_requested_revolutions = revolutions
        self._calibration_last_percent = 0.0
        self._set_controls("running")
        self.progress.configure(value=0, maximum=100)
        self.progress_text.set(
            f"Detailed {360 * revolutions}° calibration · 0.0% · "
            f"revolution 1/{revolutions}"
        )
        self.rotation_stage_feedback.set(
            f"Detailed {360 * revolutions}° calibration starting · angle + magnitude"
        )

        def worker() -> None:
            try:
                samples = controller.acquire_phi_calibration(
                    revolutions,
                    # Short blocks keep abort latency near 1.2 s at the
                    # default 75 ms step delay while preserving total travel.
                    sample_step_count=16,
                    step_delay_ms=step_delay_ms,
                    should_abort=self._abort.is_set,
                    on_sample=lambda sample: self._calibration_events.put(
                        ("sample", sample)
                    ),
                )
                raw_path, fit_path, result = self._write_detailed_calibration(
                    samples, revolutions
                )
                controller.load_phi_calibration(result.calibration_path)
                zero_reading = controller.quick_calibrate_phi_zero()
            except AngularMoveAborted:
                self._calibration_events.put(("aborted", None))
            except Exception as exc:
                self._calibration_events.put(("error", str(exc)))
            else:
                self._calibration_events.put(
                    (
                        "complete",
                        (raw_path, fit_path, result, zero_reading, revolutions),
                    )
                )

        # Retain the worker so the common Abort control can observe it.  All
        # motor and sensor I/O remains off the Tk event-loop thread.
        self._worker = threading.Thread(target=worker, daemon=True)
        self._worker.start()

    def _abort_sweep(self) -> None:
        """Abort a detailed calibration as well as an ordinary measurement."""

        if (
            self._calibration_scan_active
            or self._signal_check_active
            or getattr(self, "_alignment_active", False)
        ):
            self._abort.set()
            self.abort_button.configure(state="disabled")
            operation = (
                "Alignment"
                if getattr(self, "_alignment_active", False)
                else "Calibration"
            )
            self.progress_text.set(
                f"{operation} abort requested · finishing the current motor block…"
            )
            self.rotation_stage_feedback.set(
                "Abort requested · releasing stage after the current motor block"
            )
            self._log(
                "Stage operation abort requested; waiting for the current "
                "short motor block to finish and release."
            )
            return
        super()._abort_sweep()

    def _show_angular_preflight_motion(
        self,
        progress: AngularSignalMotionProgress,
    ) -> None:
        """Publish the encoder reading already acquired after each motor block."""

        completed_fraction = (
            1.0
            if progress.total_steps == 0
            else 1.0 - progress.remaining_steps / progress.total_steps
        )
        if progress.phase == "returning":
            percent = 90.0 + 10.0 * completed_fraction
            action = "Returning to zero"
        else:
            percent = 90.0 * (
                (progress.angle_index - 1 + completed_fraction)
                / max(progress.angle_total, 1)
            )
            action = (
                f"Signal check {progress.angle_index}/{progress.angle_total} · "
                f"toward {progress.target_phi_deg:+.2f}°"
            )
        reading = progress.reading
        measured = (
            reading.calibrated_phi_deg
            if reading.calibrated_phi_deg is not None
            else reading.sensor_relative_phi_deg
        )
        self.progress.configure(value=max(0.0, min(percent, 100.0)))
        self._show_phi(reading)
        self.current_angle_status.set(
            f"{action} · current phi {measured:+.3f}° · "
            f"{progress.remaining_steps} steps remaining"
        )
        self.rotation_stage_feedback.set(
            f"{action} · current phi {measured:+.3f}° · raw "
            f"{reading.raw_angle_deg:.3f}° · mag {reading.magnitude} · "
            f"{progress.remaining_steps} steps remaining"
        )

    def _poll_calibration_events(self) -> None:
        try:
            while True:
                event, payload = self._calibration_events.get_nowait()
                if event == "preflight_quick_calibration":
                    self._show_phi(payload)
                    self.progress_text.set(
                        "Quick calibration complete · checking Anfatec at all angles…"
                    )
                elif event == "preflight_motion":
                    self._show_angular_preflight_motion(payload)
                elif event == "preflight_sample":
                    sample: AngularSignalCheckPoint = payload
                    percent = sample.index / max(sample.total, 1) * 90.0
                    values = sample.lockin
                    self.progress.configure(value=percent)
                    self.progress_text.set(
                        f"Angular preflight {sample.index}/{sample.total} · "
                        f"target {sample.target_phi_deg:+.2f}° · "
                        f"R {float(values['R_V']):.4g} V · "
                        f"X {float(values['X_V']):+.4g} V"
                    )
                    self.latest_signal.set(self._format_lockin_live(values))
                    self._show_phi(sample.reading)
                    self.rotation_stage_feedback.set(
                        f"Signal check {percent:.1f}% · target "
                        f"{sample.target_phi_deg:+.2f}° · raw "
                        f"{sample.reading.raw_angle_deg:.2f}° · mag "
                        f"{sample.reading.magnitude}"
                    )
                elif event == "alignment_sample":
                    sample: PhiCalibrationAcquisitionPoint = payload
                    percent = sample.index / max(sample.total, 1) * 100.0
                    self.progress.configure(value=percent)
                    self.progress_text.set(
                        f"Alignment rotation {percent:.1f}% · "
                        f"travel {sample.travel_phi_deg:.1f}° · "
                        f"raw angle {sample.reading.raw_angle_deg:.2f}° · "
                        f"magnitude {sample.reading.magnitude}"
                    )
                    self._show_phi(sample.reading)
                    self.rotation_stage_feedback.set(
                        f"Aligning {sample.travel_phi_deg:.1f}°/360° · "
                        f"raw {sample.reading.raw_angle_deg:.2f}° · "
                        f"mag {sample.reading.magnitude} · {percent:.1f}%"
                    )
                elif event in {
                    "alignment_complete",
                    "alignment_aborted",
                    "alignment_error",
                }:
                    self._stage_busy = False
                    self._alignment_active = False
                    self._set_controls("ready" if self._connected else "offline")
                    if event == "alignment_complete":
                        reading, sample_count = payload
                        self.progress.configure(value=100)
                        self.progress_text.set("Alignment rotation complete · 360.0°")
                        self._show_phi(reading)
                        self.rotation_stage_feedback.set(
                            f"Alignment complete · raw {reading.raw_angle_deg:.2f}° · "
                            f"mag {reading.magnitude} · stage released"
                        )
                        self._log(
                            "Fast 360-degree alignment rotation completed with "
                            f"{sample_count} encoder samples."
                        )
                    elif event == "alignment_aborted":
                        self.progress_text.set("Alignment rotation aborted")
                        self.rotation_stage_feedback.set(
                            "Alignment aborted · stage coils released"
                        )
                        self._log("Fast alignment rotation aborted.")
                    else:
                        self.progress_text.set("Alignment rotation failed")
                        self.rotation_stage_feedback.set(
                            f"Alignment failed · {payload}"
                        )
                        self._log(f"Fast alignment rotation failed: {payload}")
                        messagebox.showerror("Alignment rotation failed", str(payload))
                elif event in {
                    "preflight_complete",
                    "preflight_aborted",
                    "preflight_error",
                }:
                    self._stage_busy = False
                    self._signal_check_active = False
                    if event == "preflight_complete":
                        signature, result = payload
                        quick_zero, _samples, summary, path = result
                        self._angular_preflight_signature = signature
                        self._set_controls("ready" if self._connected else "offline")
                        self.progress.configure(value=100)
                        self.progress_text.set(
                            "Angular preflight passed · next unchanged angular run "
                            "will reuse it"
                        )
                        self._show_phi(quick_zero)
                        self.rotation_stage_feedback.set(
                            f"Preflight passed · {summary['samples']} angles · "
                            f"R min {summary['minimum_r_V']:.4g} V · "
                            f"R max {summary['maximum_r_V']:.4g} V"
                        )
                        self._log(f"Angular signal preflight passed and saved to {path}.")
                        messagebox.showinfo(
                            "Angular preflight passed",
                            f"Checked {summary['samples']} angles.\n"
                            f"Minimum R: {summary['minimum_r_V']:.6g} V\n"
                            f"Maximum R: {summary['maximum_r_V']:.6g} V\n\n"
                            f"Saved to:\n{path}\n\n"
                            "The next angular run with unchanged settings will "
                            "reuse this preflight.",
                        )
                    else:
                        self._angular_preflight_signature = None
                        self._set_controls("ready" if self._connected else "offline")
                        if event == "preflight_aborted":
                            self.progress_text.set("Angular preflight aborted")
                            self.rotation_stage_feedback.set(
                                "Angular preflight aborted · stage released"
                            )
                            self._log("Angular signal preflight aborted.")
                        else:
                            self.progress_text.set("Angular preflight failed")
                            self.rotation_stage_feedback.set(
                                f"Angular preflight failed · {payload}"
                            )
                            self._log(f"Angular signal preflight failed: {payload}")
                            messagebox.showerror(
                                "Angular preflight failed", str(payload)
                            )
                elif event == "sample":
                    sample = payload
                    reading = sample.reading
                    percent = sample.index / max(sample.total, 1) * 100.0
                    self._calibration_last_percent = percent
                    revolution_count = max(
                        1, self._calibration_requested_revolutions
                    )
                    self.progress.configure(value=percent)
                    self.progress_text.set(
                        f"Calibration {percent:.1f}% · revolution "
                        f"{sample.revolution}/{revolution_count} · "
                        f"travel {sample.travel_phi_deg:.1f}° · "
                        f"raw angle {reading.raw_angle_deg:.2f}° · "
                        f"magnitude {reading.magnitude} · "
                        f"step {sample.index}/{sample.total}"
                    )
                    self.rotation_stage_feedback.set(
                        f"Calibrating {sample.travel_phi_deg:.1f}° · "
                        f"raw {reading.raw_angle_deg:.2f}° · mag {reading.magnitude} · "
                        f"{percent:.1f}%"
                    )
                    self.current_angle_status.set(
                        f"Calibration rotation {sample.travel_phi_deg:.1f}° · "
                        f"angle {reading.raw_angle_deg:.2f}° · mag {reading.magnitude}"
                    )
                elif event in {"complete", "aborted", "error"}:
                    self._stage_busy = False
                    self._calibration_scan_active = False
                    self._set_controls("ready" if self._connected else "offline")
                    if event == "complete":
                        raw_path, _fit_path, result, zero_reading, revolutions = payload
                        self._set_controls("ready" if self._connected else "offline")
                        self.progress.configure(value=100)
                        self.progress_text.set(
                            f"Detailed {360 * revolutions}° calibration complete · "
                            "100.0%"
                        )
                        self.phi_calibration_path.set(str(result.calibration_path))
                        self._save_frontend_state()
                        self._show_phi(zero_reading)
                        self.rotation_stage_feedback.set(
                            f"Detailed {360 * revolutions}° calibration complete · "
                            f"angle RMSE {result.angle_rmse_deg:.3f}° · "
                            f"magnitude RMSE {result.magnitude_rmse:.3f}"
                        )
                        self._log(
                            f"Detailed calibration complete: {raw_path}; "
                            f"model order {result.harmonic_order}."
                        )
                        messagebox.showinfo(
                            "Detailed phi calibration complete",
                            f"Raw angle+magnitude data:\n{raw_path}\n\n"
                            f"Angle RMS: {result.angle_rmse_deg:.3f}°\n"
                            f"Magnitude RMS: {result.magnitude_rmse:.3f}",
                        )
                    elif event == "aborted":
                        self.progress_text.set(
                            "Detailed calibration aborted at "
                            f"{self._calibration_last_percent:.1f}%"
                        )
                        self.rotation_stage_feedback.set(
                            "Detailed calibration aborted · stage coils released"
                        )
                        self._log("Detailed phi calibration aborted.")
                    else:
                        self.progress_text.set(
                            "Detailed calibration failed at "
                            f"{self._calibration_last_percent:.1f}%"
                        )
                        self.rotation_stage_feedback.set(
                            f"Detailed calibration failed · {payload}"
                        )
                        self._log(f"Detailed phi calibration failed: {payload}")
                        messagebox.showerror(
                            "Detailed phi calibration failed", str(payload)
                        )
        except Empty:
            pass
        self.after(self.POLL_MS, self._poll_calibration_events)

    def _prepare_hardware_angular_measurement_file(
        self,
        metadata: SampleMetadata,
        sweep: SweepConfig,
        angular: AngularScanConfig,
    ) -> None:
        save_directory = Path(self.save_directory.get()).expanduser()
        if save_directory.exists() and not save_directory.is_dir():
            raise OSError(f"Save location is not a folder: {save_directory}")
        timestamp = datetime.now().astimezone()
        use_csv = self.storage_format.get() == "CSV for Excel (.csv)"
        extension = ".csv" if use_csv else ".h5"
        filename = (
            f"{safe_filename(metadata.name)}_v5_angular_"
            f"{timestamp:%Y%m%d_%H%M%S}{extension}"
        )
        self._measurement_path = save_directory / filename
        suffix = 2
        while self._measurement_path.exists():
            filename = (
                f"{safe_filename(metadata.name)}_v5_angular_"
                f"{timestamp:%Y%m%d_%H%M%S}_{suffix}{extension}"
            )
            self._measurement_path = save_directory / filename
            suffix += 1

        controller = self.hardware_controller
        writer_class = (
            CsvHardwareAngularMeasurementWriter
            if use_csv
            else Hdf5HardwareAngularMeasurementWriter
        )
        measurement_metadata = {
            "sample_name": metadata.name,
            "operator": metadata.operator,
            "project": metadata.project,
            "started_at": timestamp.isoformat(timespec="seconds"),
            "mode": "hardware_angular_with_anafatec"
            if self.use_anafatec.get()
            else "hardware_angular_control_only",
            "signal_source": "Anfatec X"
            if self.use_anafatec.get()
            else "PWS4305 voltage readback",
            "power_supply_identity": (
                controller.power_supply_identity if controller is not None else ""
            ),
            "pws4305_resource": self.pws4305_resource.get(),
            "pico_port": self.pico_port.get().strip() or "AUTO",
            "lockin_identity": (
                controller.lockin_identity if controller is not None else ""
            ),
            "phi_calibration_source": self.phi_calibration_path.get().strip(),
            "phi_zero_reference": (
                "Physical stage position at scan start; must match calibration zero"
            ),
        }
        processing_script = self.processing_script_path.get().strip()
        if processing_script:
            measurement_metadata["processing_script"] = processing_script
        if self.calibration is not None:
            measurement_metadata.update(
                {
                    "field_calibration_source": str(self.calibration.source_path),
                    "field_calibration_unit": self.calibration.field_unit,
                    "field_calibration_current_A_json": json.dumps(
                        self.calibration.current_A
                    ),
                    "field_calibration_field_json": json.dumps(self.calibration.field),
                }
            )

        self._measurement_writer = writer_class(
            self._measurement_path,
            metadata=measurement_metadata,
            sweep={
                "maximum_current_A": sweep.maximum_current_A,
                "starting_current_A": sweep.effective_starting_current_A,
                "minimum_current_A": sweep.effective_minimum_current_A,
                "loops_per_angle": sweep.loops,
                "points_per_loop": sweep.points_per_loop,
                "dwell_s": sweep.dwell_s,
                "current_path": (
                    "starting current to maximum to minimum to maximum"
                ),
                "angle_start_deg": angular.start_deg,
                "angle_stop_deg": angular.stop_deg,
                "angle_count": angular.angle_count,
                "angle_step_deg": angular.step_deg,
                "angle_settle_s": angular.settle_s,
                "angles_deg_json": json.dumps(angular.angles),
                "total_points": angular.angle_count * sweep.total_points,
                "motor_interlock": (
                    "verified zero current and PWS output off before every movement"
                ),
            },
        )
        self.last_saved_file.set(str(self._measurement_path))
        self.save_directory.set(str(self._measurement_path.parent))
        self._save_frontend_state()

    def _start_sweep(self) -> None:
        if not (
            self._using_hardware()
            and self.angular_scan_enabled.get()
        ):
            super()._start_sweep()
            return
        if self._emergency_latched:
            messagebox.showerror(
                "Emergency stop active",
                "Reset the emergency stop before starting.",
            )
            return
        controller = self.hardware_controller
        if not self._connected or controller is None:
            messagebox.showinfo("Connect first", "Connect V5 hardware first.")
            return
        if controller.lockin is None:
            messagebox.showerror(
                "Anfatec required for angular preflight",
                "Enable and connect the Anfatec. Angular Start must verify "
                "usable lock-in readings at every configured angle before the "
                "current sweep begins.",
            )
            return
        if controller.angular_stage.calibration is None:
            messagebox.showerror(
                "Phi calibration required",
                "Load or build a full-rotation phi calibration before an angular scan.",
            )
            return
        try:
            sweep = self._read_config()
            angular = self._read_angular_config()
            limits = controller.limits
            if sweep.points_per_loop < limits.minimum_points_per_loop:
                raise ValueError(
                    f"Points per loop must be at least {limits.minimum_points_per_loop}."
                )
            if max(
                abs(sweep.maximum_current_A),
                abs(sweep.effective_minimum_current_A),
                abs(sweep.effective_starting_current_A),
            ) > limits.maximum_current_A:
                raise ValueError(
                    "Selected current range exceeds the configured hardware limit of "
                    f"{limits.maximum_current_A:g} A."
                )
            step_delay_ms = float(self.stage_step_delay_ms.get())
            if step_delay_ms <= 0:
                raise ValueError("Angular-stage delay must be positive.")
        except ValueError as exc:
            messagebox.showerror("Invalid angular scan", str(exc))
            return

        preflight_key = self._angular_preflight_key(angular, step_delay_ms)
        preflight_required = self._angular_preflight_signature != preflight_key
        # A standalone preflight is single-use: the next matching run may
        # consume it, but later runs must establish fresh conditions.
        self._angular_preflight_signature = None

        metadata = SampleMetadata(
            self.sample_name.get().strip(),
            self.operator.get().strip(),
            self.project.get().strip(),
        )
        if not metadata.name:
            messagebox.showerror("Missing sample", "Enter a sample name first.")
            return
        if self.calibration is not None and any(
            self.calibration.convert(current_A) is None
            for current_A in (
                sweep.effective_minimum_current_A,
                sweep.maximum_current_A,
            )
        ):
            messagebox.showerror(
                "Field calibration range too small",
                "The field calibration does not cover the selected maximum current.",
            )
            return
        try:
            self._prepare_hardware_angular_measurement_file(
                metadata, sweep, angular
            )
        except (OSError, Hdf5DependencyError) as exc:
            messagebox.showerror("Cannot save data", str(exc))
            return

        self._save_failed = False
        self.angular_plot.clear()
        self.angular_plot.set_unit(
            self.calibration.field_unit if self.calibration else "A"
        )
        self.plot.clear()
        self.plot.set_measurement_shape(sweep.points_per_loop)
        self.plot.set_x_axis_label(
            f"Magnetic field ({self.calibration.field_unit})"
            if self.calibration is not None
            else "PWS4305 measured current (signed A)"
        )
        self.plot.set_y_axis_label(
            "Anfatec lock-in X (V)"
            if self.use_anafatec.get()
            else "PWS4305 output voltage (V)"
        )
        self.plot.set_drift_correction(False, self.drift_smoothing_percent.get())
        self.plot.set_coercivity(False)
        self._angular_correct_drift = self.drift_correction_enabled.get()
        self._angular_smoothing_percent = self.drift_smoothing_percent.get()
        total = angular.angle_count * sweep.total_points
        self.progress.configure(value=0)
        self.progress_text.set(
            "Angular preflight required before acquisition…"
            if preflight_required
            else f"Preflight reused · 0 / {total} points"
        )
        self.latest_current.set("—")
        self.latest_signal.set("—")
        self.current_angle_status.set("phi: establishing zero…")
        self._abort.clear()
        self._pause_requested.clear()
        self._hardware_run_active = True
        self._hardware_angular_active = True
        self._set_controls("running")
        self._log(
            f"Starting V5 hardware angular scan: {angular.angle_count} angles "
            f"from {angular.start_deg:g}° to {angular.stop_deg:g}°. The present "
            "stage position is treated as the known calibration zero. "
            + (
                "Motor, quick-calibration, and all-angle Anfatec preflight will run first."
                if preflight_required
                else "The immediately preceding matching preflight will be reused."
            )
        )
        self._worker = threading.Thread(
            target=self._run_hardware_angular_scan,
            args=(sweep, angular, step_delay_ms, preflight_required),
            daemon=True,
        )
        self._worker.start()

    def _run_hardware_angular_scan(
        self,
        sweep: SweepConfig,
        angular: AngularScanConfig,
        step_delay_ms: float,
        preflight_required: bool = True,
    ) -> None:
        controller = self.hardware_controller
        if controller is None:
            self._angular_events.put(("hardware_error", "Hardware controller disappeared"))
            return
        total = angular.angle_count * sweep.total_points
        global_index = 0
        try:
            if preflight_required:
                def emit_preflight(event: str, payload: object) -> None:
                    self._angular_events.put((f"hardware_{event}", payload))

                preflight_result = self._execute_angular_preflight(
                    controller,
                    angular,
                    step_delay_ms,
                    emit_preflight,
                )
                self._angular_events.put(
                    ("hardware_preflight_complete", preflight_result)
                )
            else:
                self._angular_events.put(("hardware_preflight_reused", None))
            for angle_index, target_phi_deg in enumerate(angular.angles, start=1):
                if self._abort.is_set() or not self._wait_if_paused():
                    raise SweepAborted("Angular scan abort requested")
                self._angular_events.put(
                    (
                        "hardware_rotation_start",
                        (angle_index, angular.angle_count, target_phi_deg),
                    )
                )

                def on_rotation_progress(progress: AngularMoveProgress) -> None:
                    self._angular_events.put(
                        (
                            "hardware_rotation_progress",
                            (angle_index, angular.angle_count, progress),
                        )
                    )

                phi_reading = controller.move_stage_to_phi(
                    target_phi_deg,
                    step_delay_ms=step_delay_ms,
                    settle_s=angular.settle_s,
                    should_abort=self._abort.is_set,
                    on_progress=on_rotation_progress,
                )
                self._angular_events.put(
                    ("hardware_angle_start", (angle_index, target_phi_deg, phi_reading))
                )
                fields: list[float] = []
                signals: list[float] = []
                branches: list[str] = []
                loops: list[int] = []

                def on_point(
                    _local_index: int,
                    _local_total: int,
                    reading: HardwareReading,
                ) -> None:
                    nonlocal global_index
                    global_index += 1
                    signal = (
                        reading.lockin_x_V
                        if reading.lockin_x_V is not None
                        else reading.measured_voltage_V
                    )
                    field = reading.measured_current_A
                    if self.calibration is not None:
                        converted = self.calibration.convert(reading.measured_current_A)
                        if converted is not None:
                            field = converted
                    fields.append(field)
                    signals.append(signal)
                    branches.append(reading.point.branch)
                    loops.append(reading.point.loop)
                    self._angular_events.put(
                        (
                            "hardware_point",
                            (
                                global_index,
                                total,
                                angle_index,
                                target_phi_deg,
                                phi_reading,
                                field,
                                signal,
                                reading,
                            ),
                        )
                    )

                controller.run_sweep(
                    maximum_current_A=sweep.maximum_current_A,
                    starting_current_A=sweep.effective_starting_current_A,
                    minimum_current_A=sweep.effective_minimum_current_A,
                    loops=sweep.loops,
                    points_per_loop=sweep.points_per_loop,
                    dwell_s=sweep.dwell_s,
                    on_point=on_point,
                    should_abort=self._abort.is_set,
                    wait_until_ready=self._wait_if_paused,
                )
                plotted_signals = (
                    correct_drift_from_repeated_loops(
                        fields,
                        signals,
                        loops,
                        sweep.points_per_loop,
                        self._angular_smoothing_percent,
                    )
                    if self._angular_correct_drift
                    else signals
                )
                result = calculate_coercivity(
                    fields, plotted_signals, branches, loops
                )
                self._angular_events.put(
                    (
                        "hardware_angle_complete",
                        (angle_index, target_phi_deg, phi_reading, result),
                    )
                )
        except (SweepAborted, AngularMoveAborted):
            try:
                controller.safe_stop()
            except Exception:
                pass
            self._angular_events.put(("hardware_aborted", None))
        except Exception as exc:
            try:
                controller.safe_stop()
            except Exception:
                pass
            self._angular_events.put(("hardware_error", str(exc)))
        else:
            self._angular_events.put(("hardware_complete", None))

    def _poll_angular_events(self) -> None:
        if not self._hardware_angular_active:
            super()._poll_angular_events()
            return
        try:
            while True:
                event, payload = self._angular_events.get_nowait()
                if event == "hardware_preflight_quick_calibration":
                    self._show_phi(payload)
                    self.rotation_stage_feedback.set(
                        f"Preflight quick calibration · sample zero 0.000° · "
                        f"raw {payload.raw_angle_deg:.3f}° · mag {payload.magnitude}"
                    )
                    self.current_angle_status.set(
                        "Preflight · quick angle+magnitude calibration complete"
                    )
                elif event == "hardware_preflight_motion":
                    self._show_angular_preflight_motion(payload)
                elif event == "hardware_preflight_sample":
                    sample: AngularSignalCheckPoint = payload
                    values = sample.lockin
                    percent = sample.index / max(sample.total, 1) * 90.0
                    self.progress.configure(value=percent)
                    self.progress_text.set(
                        f"Preflight {sample.index}/{sample.total} angles · "
                        f"target {sample.target_phi_deg:+.2f}° · "
                        f"R {float(values['R_V']):.4g} V · "
                        f"X {float(values['X_V']):+.4g} V"
                    )
                    self.latest_signal.set(self._format_lockin_live(values))
                    self._show_phi(sample.reading)
                elif event == "hardware_preflight_complete":
                    zero, samples, summary, path = payload
                    self._set_controls("running")
                    self._show_phi(zero)
                    self.progress.configure(value=0)
                    self.progress_text.set(
                        f"Preflight passed at {summary['samples']} angles · "
                        "starting MOKE acquisition…"
                    )
                    self.rotation_stage_feedback.set(
                        f"Preflight passed · R min {summary['minimum_r_V']:.4g} V · "
                        f"R max {summary['maximum_r_V']:.4g} V"
                    )
                    self._log(
                        f"Automatic angular preflight passed at {len(samples)} "
                        f"angles; diagnostic saved to {path}."
                    )
                elif event == "hardware_preflight_reused":
                    self.progress.configure(value=0)
                    self.progress_text.set(
                        "Immediately preceding preflight reused · starting acquisition…"
                    )
                    self._log(
                        "Reused the immediately preceding angular preflight; "
                        "motor/calibration/signal checks were not repeated."
                    )
                elif event == "hardware_rotation_start":
                    angle_index, angle_count, target_phi = payload
                    self.current_angle_status.set(
                        f"Angle {angle_index}/{angle_count} · rotating to "
                        f"{target_phi:+.3f}°…"
                    )
                    self._log(
                        f"Angle {angle_index}/{angle_count}: rotation started "
                        f"toward {target_phi:+.3f}°."
                    )
                elif event == "hardware_rotation_progress":
                    angle_index, angle_count, progress = payload
                    reading = progress.reading
                    self._show_phi(reading)
                    measured = reading.calibrated_phi_deg
                    measured_text = (
                        "unavailable"
                        if measured is None
                        else f"{measured:+.3f}°"
                    )
                    error_text = (
                        ""
                        if progress.error_deg is None
                        else f" · error {progress.error_deg:+.3f}°"
                    )
                    if progress.phase == "positioned":
                        self.rotation_stage_feedback.set(
                            f"Positioned · target {progress.target_phi_deg:+.3f}° · "
                            f"phi {measured_text}{error_text} · mag "
                            f"{reading.magnitude}"
                        )
                        self.current_angle_status.set(
                            f"Angle {angle_index}/{angle_count} · positioned "
                            f"{measured_text}{error_text}"
                        )
                    else:
                        action = (
                            "correcting"
                            if progress.phase == "correcting"
                            else "rotating"
                        )
                        self.current_angle_status.set(
                            f"Angle {angle_index}/{angle_count} · {action} · "
                            f"phi {measured_text}{error_text} · "
                            f"{abs(progress.remaining_steps)} steps remaining"
                        )
                        self.rotation_stage_feedback.set(
                            f"{action.title()} · target {progress.target_phi_deg:+.3f}° · "
                            f"phi {measured_text}{error_text} · mag {reading.magnitude} · "
                            f"{abs(progress.remaining_steps)} steps remaining"
                        )
                elif event == "hardware_angle_start":
                    angle_index, target_phi, phi_reading = payload
                    self.plot.clear()
                    self._show_phi(phi_reading)
                    self.current_angle_status.set(
                        f"Angle {angle_index} · positioned · target "
                        f"{target_phi:+.3f}° · measured "
                        f"{phi_reading.calibrated_phi_deg:+.3f}°"
                    )
                elif event == "hardware_point":
                    (
                        index,
                        total,
                        angle_index,
                        target_phi,
                        phi_reading,
                        field,
                        signal,
                        reading,
                    ) = payload
                    point = reading.point
                    self.plot.add_point(field, signal, point.branch, point.loop)
                    self.latest_current.set(
                        f"{reading.commanded_current_A:+.4f} A cmd · "
                        f"{reading.measured_current_A:+.4f} A read"
                    )
                    if reading.lockin_x_V is not None:
                        self.latest_signal.set(
                            self._format_lockin_live(
                                {
                                    "X_V": reading.lockin_x_V,
                                    "Y_V": reading.lockin_y_V,
                                    "R_V": reading.lockin_r_V,
                                    "theta_deg": reading.lockin_theta_deg,
                                    "overload": reading.lockin_overload,
                                }
                            )
                        )
                    else:
                        self.latest_signal.set(
                            f"{reading.measured_voltage_V:.6f} V supply"
                        )
                    self.current_angle_status.set(
                        f"Angle {angle_index} · phi: "
                        f"{phi_reading.calibrated_phi_deg:+.3f}°"
                    )
                    self.progress.configure(value=index / total * 100)
                    self.progress_text.set(f"{index} / {total} points")
                    if self._measurement_writer is not None:
                        try:
                            self._measurement_writer.append(
                                {
                                    "time": reading.measured_at.isoformat(
                                        timespec="milliseconds"
                                    ),
                                    "data_point": index,
                                    "angle_index": angle_index,
                                    "target_phi_deg": target_phi,
                                    "calibrated_phi_deg": phi_reading.calibrated_phi_deg,
                                    "raw_sensor_angle_deg": phi_reading.raw_angle_deg,
                                    "sensor_magnitude": phi_reading.magnitude,
                                    "calibration_distance": _nan_if_none(
                                        phi_reading.calibration_distance
                                    ),
                                    "loop": point.loop,
                                    "point_in_loop": point.point_in_loop,
                                    "branch": point.branch,
                                    "relay_polarity": reading.polarity,
                                    "commanded_current_A": reading.commanded_current_A,
                                    "measured_current_A": reading.measured_current_A,
                                    "measured_supply_voltage_V": reading.measured_voltage_V,
                                    "lockin_x_V": _nan_if_none(reading.lockin_x_V),
                                    "lockin_y_V": _nan_if_none(reading.lockin_y_V),
                                    "lockin_r_V": _nan_if_none(reading.lockin_r_V),
                                    "lockin_theta_deg": _nan_if_none(
                                        reading.lockin_theta_deg
                                    ),
                                    "lockin_status": -1
                                    if reading.lockin_status is None
                                    else reading.lockin_status,
                                    "lockin_overload": 0
                                    if reading.lockin_overload is None
                                    else int(reading.lockin_overload),
                                }
                            )
                        except (OSError, RuntimeError, ValueError) as exc:
                            self._save_failed = True
                            self._abort.set()
                            self._log(f"Angular data save failed: {exc}")
                elif event == "hardware_angle_complete":
                    angle_index, target_phi, phi_reading, result = payload
                    self.plot.redraw()
                    if result is not None:
                        self.angular_plot.add_result(
                            phi_reading.calibrated_phi_deg,
                            result.coercive_field,
                        )
                        unit = self.calibration.field_unit if self.calibration else "A"
                        self._log(
                            f"Angle {angle_index}: target={target_phi:+.3f}°, "
                            f"measured={phi_reading.calibrated_phi_deg:+.3f}°, "
                            f"Hc={result.coercive_field:.5g} {unit}."
                        )
                    else:
                        self._log(
                            f"Angle {angle_index}: coercive field could not be extracted."
                        )
                elif event in {
                    "hardware_complete",
                    "hardware_aborted",
                    "hardware_error",
                }:
                    completed_path = self._measurement_path
                    status = (
                        "completed"
                        if event == "hardware_complete" and not self._save_failed
                        else "aborted"
                        if event == "hardware_aborted"
                        else "failed"
                    )
                    try:
                        self._close_measurement(status)
                    except (OSError, RuntimeError, ValueError) as exc:
                        self._save_failed = True
                        self._log(f"Could not finalize angular data: {exc}")
                    self._hardware_angular_active = False
                    self._hardware_run_active = False
                    self._set_controls("ready")
                    if event == "hardware_complete":
                        self.current_angle_status.set("Hardware angular scan complete")
                        self._log(
                            "Hardware angular scan completed in the safe "
                            "zero/output-off state."
                        )
                        if not self._save_failed:
                            self._start_processing_script(completed_path)
                    elif event == "hardware_aborted":
                        self.current_angle_status.set("Hardware angular scan aborted")
                        self._log(
                            "Hardware angular scan aborted; collected data were retained."
                        )
                    else:
                        self.current_angle_status.set("Hardware angular scan failed")
                        self._log(f"Hardware angular scan failed: {payload}")
                        messagebox.showerror(
                            "Hardware angular scan failed", str(payload)
                        )
        except Empty:
            pass
        self.after(self.POLL_MS, self._poll_angular_events)


def run() -> None:
    root = tk.Tk()
    MokeFrontendV5(root)
    root.mainloop()


if __name__ == "__main__":
    run()
