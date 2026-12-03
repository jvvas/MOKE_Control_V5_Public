"""Second-generation MOKE frontend with normal and angular scan modes.

This module deliberately leaves :mod:`moke_control.frontend` unchanged.  It
reuses the proven normal-scan components and adds an angular-scan simulation
that repeats complete hysteresis measurements at a sequence of sample angles.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import json
import math
from pathlib import Path
from queue import Empty, Queue
import random
import threading
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Any

from .frontend import (
    Hdf5DependencyError,
    LivePlot,
    MokeFrontend,
    SampleMetadata,
    SweepConfig,
    USER_CONFIG_DIRECTORY,
    calculate_coercivity,
    correct_drift_from_repeated_loops,
    load_field_calibration,
    load_frontend_state,
    safe_filename,
    write_json_atomic,
)
from .storage_v2 import CsvAngularMeasurementWriter, Hdf5AngularMeasurementWriter


FRONTEND_V2_STATE_PATH = USER_CONFIG_DIRECTORY / "frontend_v2_state.json"


@dataclass(frozen=True)
class AngularScanConfig:
    start_deg: float
    stop_deg: float
    angle_count: int
    settle_s: float
    zero_reference: str

    def validate(self) -> None:
        if not all(math.isfinite(value) for value in (self.start_deg, self.stop_deg, self.settle_s)):
            raise ValueError("Angular settings must be finite numbers.")
        if not 1 <= self.angle_count <= 721:
            raise ValueError("Number of angles must be between 1 and 721.")
        if self.angle_count > 1 and math.isclose(self.start_deg, self.stop_deg):
            raise ValueError("Start and stop angles must differ when using multiple angles.")
        if self.settle_s < 0:
            raise ValueError("Rotation settling time cannot be negative.")
        if not self.zero_reference.strip():
            raise ValueError("Enter a reference for phi = 0 degrees.")

    @property
    def angles(self) -> tuple[float, ...]:
        if self.angle_count == 1:
            return (self.start_deg,)
        step = (self.stop_deg - self.start_deg) / (self.angle_count - 1)
        return tuple(self.start_deg + index * step for index in range(self.angle_count))

    @property
    def step_deg(self) -> float:
        return 0.0 if self.angle_count == 1 else (
            self.stop_deg - self.start_deg
        ) / (self.angle_count - 1)


class AngularCoercivityPlot(tk.Canvas):
    BG = "#ffffff"
    GRID = "#cfd9e6"
    TEXT = "#203552"
    CURVE = "#153d78"
    POINT = "#e9a400"

    def __init__(self, master: tk.Misc, **kwargs: Any) -> None:
        self._left_aligned = bool(kwargs.pop("left_aligned", False))
        super().__init__(master, background=self.BG, highlightthickness=0, **kwargs)
        self._angles: list[float] = []
        self._coercivities: list[float] = []
        self._unit = "A"
        self.bind("<Configure>", lambda _event: self.redraw())

    def clear(self) -> None:
        self._angles.clear()
        self._coercivities.clear()
        self.redraw()

    def set_unit(self, unit: str) -> None:
        self._unit = unit
        self.redraw()

    def add_result(self, angle_deg: float, coercive_field: float) -> None:
        self._angles.append(float(angle_deg))
        self._coercivities.append(float(coercive_field))
        self.redraw()

    def redraw(self) -> None:
        self.delete("all")
        width = max(self.winfo_width(), 420)
        height = max(self.winfo_height(), 300)
        radius = max(min(width, height) / 2 - 58, 80)
        # V4/V5 reserve a distinct settings column.  Anchor the polar axes to
        # the left edge of their canvas instead of centring them in unused
        # horizontal space where labels can visually crowd the settings.
        centre_x = min(width / 2, radius + 34) if self._left_aligned else width / 2
        centre_y = height / 2 + 8
        for fraction in (0.25, 0.50, 0.75, 1.0):
            ring = radius * fraction
            self.create_oval(
                centre_x - ring,
                centre_y - ring,
                centre_x + ring,
                centre_y + ring,
                outline=self.GRID,
            )
        for angle_deg in range(0, 360, 45):
            angle = math.radians(angle_deg)
            end_x = centre_x + radius * math.cos(angle)
            end_y = centre_y - radius * math.sin(angle)
            self.create_line(centre_x, centre_y, end_x, end_y, fill=self.GRID)
            label_radius = radius + 20
            self.create_text(
                centre_x + label_radius * math.cos(angle),
                centre_y - label_radius * math.sin(angle),
                text=f"{angle_deg}°",
                fill=self.TEXT,
                font=("Arial", 10),
            )
        self.create_text(
            centre_x,
            18,
            text=f"Coercive field Hc(phi) ({self._unit})",
            fill=self.TEXT,
            font=("Arial", 13, "bold"),
        )
        if not self._angles:
            self.create_text(
                centre_x,
                centre_y,
                text="Coercive field will be added after each angular MOKE loop",
                fill="#8a98aa",
                font=("Arial", 14),
                width=(
                    max(2 * radius - 40, 160)
                    if self._left_aligned
                    else max(width - 180, 240)
                ),
            )
            return

        radial_max = max(self._coercivities)
        if radial_max <= 0:
            radial_max = 1.0
        radial_max *= 1.10
        self.create_text(
            centre_x + 5,
            centre_y - radius + 12,
            text=f"{radial_max:.4g}",
            fill=self.TEXT,
            anchor="w",
            font=("Arial", 10),
        )
        coordinates: list[float] = []
        for angle, coercivity in zip(self._angles, self._coercivities):
            theta = math.radians(angle)
            point_radius = radius * coercivity / radial_max
            coordinates.extend(
                (
                    centre_x + point_radius * math.cos(theta),
                    centre_y - point_radius * math.sin(theta),
                )
            )
        if len(coordinates) >= 4:
            self.create_line(*coordinates, fill=self.CURVE, width=2)
        for index in range(0, len(coordinates), 2):
            x, y = coordinates[index], coordinates[index + 1]
            self.create_oval(
                x - 4,
                y - 4,
                x + 4,
                y + 4,
                fill=self.POINT,
                outline=self.CURVE,
                width=1,
            )


class MokeFrontendV2(MokeFrontend):
    """MOKE Control V2 with a separate angular-scan workflow."""

    def __init__(self, master: tk.Tk) -> None:
        self._angular_events: Queue[tuple[str, Any]] = Queue()
        self._active_angle_deg = 0.0
        self._angular_correct_drift = False
        self._angular_smoothing_percent = 10.0
        self._emergency_latched = False
        self._pause_requested = threading.Event()
        super().__init__(master)
        self._log("MOKE Control V2 loaded; angular scan mode is available.")
        self.after(self.POLL_MS, self._poll_angular_events)

    def _configure_window(self) -> None:
        super()._configure_window()
        self.master.title("MOKE Control V2 · Amity")
        self._apply_responsive_geometry(1650, 950, 1380, 820)

    def _configure_styles(self) -> None:
        super()._configure_styles()
        style = ttk.Style(self.master)
        style.configure(
            "ModeSelected.TButton",
            background="#103c78",
            foreground="#ffffff",
            font=("Arial", 11, "bold"),
            padding=(10, 7),
        )
        style.map(
            "ModeSelected.TButton",
            background=[("active", "#0a2e61"), ("disabled", "#a8bce9")],
            foreground=[("disabled", "#edf3ff")],
        )
        style.configure(
            "Emergency.TButton",
            background="#b4232f",
            foreground="#ffffff",
            font=("Arial", 12, "bold"),
            padding=(14, 8),
        )
        style.map(
            "Emergency.TButton",
            background=[("active", "#8f1722"), ("disabled", "#d7a5aa")],
            foreground=[("disabled", "#f8eeee")],
        )
        style.configure(
            "StateEmergency.TLabel",
            background="#b4232f",
            foreground="#ffffff",
            bordercolor="#7f111b",
            borderwidth=1,
            relief="solid",
            padding=(14, 7),
            font=("Arial", 12, "bold"),
        )
        style.configure(
            "StatePaused.TLabel",
            background="#fff5d8",
            foreground="#7a5200",
            bordercolor="#efb300",
            borderwidth=1,
            relief="solid",
            padding=(14, 7),
            font=("Arial", 12, "bold"),
        )

    def _create_variables(self) -> None:
        super()._create_variables()
        state = load_frontend_state(FRONTEND_V2_STATE_PATH)
        if state:
            self.save_directory.set(state.get("save_directory", self.save_directory.get()))
            self.last_saved_file.set(state.get("last_saved_file", self.last_saved_file.get()))
            self.storage_format.set(state.get("storage_format", self.storage_format.get()))
            self.processing_script_path.set(
                state.get("processing_script_path", self.processing_script_path.get())
            )
            self.advanced_sweep_enabled.set(
                state.get("advanced_sweep_enabled", "false").lower() == "true"
            )
            self.starting_current.set(
                state.get("starting_current_A", self.starting_current.get())
            )
            self.minimum_current.set(
                state.get("minimum_current_A", self.minimum_current.get())
            )
            calibration_path = state.get("calibration_path", "")
            if calibration_path:
                try:
                    self.calibration = load_field_calibration(Path(calibration_path))
                except (OSError, ValueError):
                    self.calibration = None
                self.calibration_status.set(self._calibration_status_text())
        self.measurement_mode = tk.StringVar(value="normal")
        self.mode_display = tk.StringVar(value="Normal MOKE")
        saved_angle_start = state.get("angle_start", "0")
        saved_angle_stop = state.get("angle_stop", "360")
        saved_angle_count = state.get("angle_count", "73")
        # Migrate the former 0..180 degree, 5-degree-step default to the full
        # physical rotation. Deliberately customized ranges remain unchanged.
        if (
            saved_angle_start == "0"
            and saved_angle_stop == "180"
            and saved_angle_count == "37"
        ):
            saved_angle_stop = "360"
            saved_angle_count = "73"
        self.angle_start = tk.StringVar(value=saved_angle_start)
        self.angle_stop = tk.StringVar(value=saved_angle_stop)
        self.angle_count = tk.StringVar(value=saved_angle_count)
        self.angle_settle = tk.StringVar(value=state.get("angle_settle", "0.50"))
        self.angle_zero_reference = tk.StringVar(
            value=state.get("angle_zero_reference", "Sample edge")
        )
        self.angular_summary = tk.StringVar(value="73 angles · 5° step")
        self.current_angle_status = tk.StringVar(value="phi: —")
        self.angular_scan_enabled = tk.BooleanVar(value=False)
        for variable in (self.angle_start, self.angle_stop, self.angle_count):
            variable.trace_add("write", self._update_angular_summary)
        self._update_angular_summary()

    def _save_frontend_state(self) -> None:
        state = {
            "save_directory": self.save_directory.get(),
            "last_saved_file": self.last_saved_file.get(),
            "storage_format": self.storage_format.get(),
            "processing_script_path": self.processing_script_path.get(),
            "advanced_sweep_enabled": str(
                self.advanced_sweep_enabled.get()
            ).lower(),
            "starting_current_A": self.starting_current.get(),
            "minimum_current_A": self.minimum_current.get(),
            "calibration_path": (
                str(self.calibration.source_path) if self.calibration else ""
            ),
            "angle_start": self.angle_start.get(),
            "angle_stop": self.angle_stop.get(),
            "angle_count": self.angle_count.get(),
            "angle_settle": self.angle_settle.get(),
            "angle_zero_reference": self.angle_zero_reference.get(),
        }
        try:
            write_json_atomic(FRONTEND_V2_STATE_PATH, state)
        except OSError as exc:
            if hasattr(self, "log_text"):
                self._log(f"Could not remember V2 settings: {exc}")

    def _build_metrics(self, parent: ttk.Frame) -> None:
        metrics = ttk.Frame(parent, style="App.TFrame")
        metrics.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        metrics.columnconfigure((0, 1, 2), weight=1)
        self._metric(metrics, 0, "◎", "CURRENT SETPOINT", self.latest_current)
        self._metric(metrics, 1, "∿", "LOCK-IN X", self.latest_signal)

        card = ttk.Frame(metrics, style="Card.TFrame", padding=(14, 11))
        card.grid(row=0, column=2, sticky="ew", padx=(6, 0))
        tk.Frame(card, width=4, height=70, background="#efb300").pack(
            side="left", padx=(0, 12)
        )
        content = ttk.Frame(card, style="Card.TFrame")
        content.pack(side="left", fill="both", expand=True)
        ttk.Label(content, text="MEASUREMENT MODE", style="Muted.TLabel").pack(anchor="w")
        buttons = ttk.Frame(content, style="Card.TFrame")
        buttons.pack(anchor="w", pady=(5, 0))
        self.normal_mode_button = ttk.Button(
            buttons,
            text="Normal MOKE",
            style="ModeSelected.TButton",
            command=lambda: self._switch_mode("normal"),
        )
        self.normal_mode_button.pack(side="left", padx=(0, 7))
        self.angular_mode_button = ttk.Button(
            buttons,
            text="Angular scan",
            command=lambda: self._switch_mode("angular"),
        )
        self.angular_mode_button.pack(side="left")

    def _build_plot(self, parent: ttk.Frame) -> None:
        self.plot_host = ttk.Frame(parent, style="App.TFrame")
        self.plot_host.grid(row=1, column=0, sticky="nsew")
        self.plot_host.columnconfigure(0, weight=1)
        self.plot_host.rowconfigure(0, weight=1)
        self._build_normal_plot(self.plot_host)
        self._build_angular_plot(self.plot_host)
        self.angular_card.grid_remove()

    def _build_normal_plot(self, parent: ttk.Frame) -> None:
        self.normal_card = ttk.Frame(parent, style="Card.TFrame", padding=12)
        self.normal_card.grid(row=0, column=0, sticky="nsew")
        self.normal_card.columnconfigure(0, weight=1)
        self.normal_card.rowconfigure(1, weight=1)
        header = ttk.Frame(self.normal_card, style="Card.TFrame")
        header.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        tk.Frame(header, width=4, height=40, background="#efb300").pack(
            side="left", padx=(0, 10)
        )
        ttk.Label(header, text="Live hysteresis loop", style="CardTitle.TLabel").pack(
            side="left"
        )
        self.angular_enable_checkboxes: list[ttk.Checkbutton] = []
        normal_angular_toggle = ttk.Checkbutton(
            header,
            text="Enable angular scan",
            variable=self.angular_scan_enabled,
            command=self._on_angular_scan_enabled_changed,
        )
        normal_angular_toggle.pack(side="right", padx=(12, 0))
        self.angular_enable_checkboxes.append(normal_angular_toggle)
        controls = ttk.Frame(header, style="Card.TFrame")
        controls.pack(side="right")
        ttk.Checkbutton(
            controls,
            text="Drift correction",
            variable=self.drift_correction_enabled,
            command=self._on_drift_correction_changed,
        ).grid(row=0, column=0, sticky="w", padx=(0, 10))
        ttk.Scale(
            controls,
            from_=5,
            to=30,
            variable=self.drift_smoothing_percent,
            command=self._on_drift_smoothing_changed,
            length=150,
        ).grid(row=0, column=1, sticky="ew", padx=(0, 8))
        ttk.Label(
            controls,
            textvariable=self.drift_smoothing_label,
            style="Muted.TLabel",
            width=12,
        ).grid(row=0, column=2, sticky="w")
        ttk.Checkbutton(
            controls,
            text="Coercive field",
            variable=self.coercive_field_enabled,
            command=self._on_coercive_field_changed,
        ).grid(row=1, column=0, sticky="w", pady=(5, 0))
        ttk.Entry(
            controls,
            textvariable=self.coercive_field_text,
            state="readonly",
            width=29,
        ).grid(row=1, column=1, columnspan=2, sticky="ew", pady=(5, 0))
        self.plot = LivePlot(
            self.normal_card,
            coercivity_callback=self._update_coercivity_display,
        )
        self.plot.grid(row=1, column=0, sticky="nsew")
        if self.calibration is not None:
            self.plot.set_x_axis_label(f"Magnetic field ({self.calibration.field_unit})")

    def _build_angular_plot(self, parent: ttk.Frame) -> None:
        self.angular_card = ttk.Frame(parent, style="Card.TFrame", padding=12)
        self.angular_card.grid(row=0, column=0, sticky="nsew")
        self.angular_card.columnconfigure(0, weight=1)
        self.angular_card.columnconfigure(1, minsize=300)
        self.angular_card.rowconfigure(1, weight=1)
        header = ttk.Frame(self.angular_card, style="Card.TFrame")
        header.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        tk.Frame(header, width=4, height=40, background="#efb300").pack(
            side="left", padx=(0, 10)
        )
        ttk.Label(
            header,
            text="Angular MOKE scan",
            style="CardTitle.TLabel",
        ).pack(side="left")
        angular_toggle = ttk.Checkbutton(
            header,
            text="Enable angular scan",
            variable=self.angular_scan_enabled,
            command=self._on_angular_scan_enabled_changed,
        )
        angular_toggle.pack(side="right", padx=(12, 0))
        self.angular_enable_checkboxes.append(angular_toggle)
        ttk.Label(
            header,
            textvariable=self.current_angle_status,
            style="Muted.TLabel",
        ).pack(side="right")

        self.angular_plot = AngularCoercivityPlot(self.angular_card)
        self.angular_plot.grid(row=1, column=0, sticky="nsew", padx=(0, 14))
        self.angular_plot.set_unit(
            self.calibration.field_unit if self.calibration else "A"
        )

        settings = ttk.Frame(self.angular_card, style="Card.TFrame", padding=(14, 10))
        settings.grid(row=1, column=1, sticky="nsew")
        settings.columnconfigure(1, weight=1)
        ttk.Label(settings, text="Angular settings", style="CardTitle.TLabel").grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 9)
        )
        self._angle_inputs: list[tuple[ttk.Widget, str]] = []
        row = 1
        for label, variable in (
            ("Start phi (deg)", self.angle_start),
            ("Stop phi (deg)", self.angle_stop),
            ("Number of angles", self.angle_count),
            ("Rotation settle (s)", self.angle_settle),
        ):
            ttk.Label(settings, text=label, style="Muted.TLabel").grid(
                row=row, column=0, sticky="w", pady=3, padx=(0, 10)
            )
            entry = ttk.Entry(settings, textvariable=variable, width=15)
            entry.grid(row=row, column=1, sticky="ew", pady=3)
            self._angle_inputs.append((entry, "normal"))
            row += 1
        ttk.Label(settings, text="phi = 0 reference", style="Muted.TLabel").grid(
            row=row, column=0, sticky="w", pady=3, padx=(0, 10)
        )
        reference = ttk.Combobox(
            settings,
            textvariable=self.angle_zero_reference,
            values=("Sample edge", "Crystal axis", "Growth-field direction", "User-defined zero"),
            state="readonly",
            width=19,
        )
        reference.grid(row=row, column=1, sticky="ew", pady=3)
        self._angle_inputs.append((reference, "readonly"))
        row += 1
        ttk.Separator(settings).grid(
            row=row, column=0, columnspan=2, sticky="ew", pady=(10, 8)
        )
        row += 1
        ttk.Label(
            settings,
            textvariable=self.angular_summary,
            style="CardTitle.TLabel",
            wraplength=245,
        ).grid(row=row, column=0, columnspan=2, sticky="w")
        row += 1
        ttk.Label(
            settings,
            text="Each angle repeats the complete normal MOKE sweep using the left-side settings.",
            style="Muted.TLabel",
            wraplength=245,
            justify="left",
        ).grid(row=row, column=0, columnspan=2, sticky="w", pady=(7, 12))

    def _build_run_panel(self, parent: ttk.Frame) -> None:
        super()._build_run_panel(parent)
        buttons = self.abort_button.master
        for column in range(3):
            buttons.columnconfigure(column, weight=1, uniform="run_controls")
        self.connect_button.grid_configure(
            row=0, column=0, sticky="ew", padx=(0, 6), pady=(0, 6)
        )
        self.start_button.grid_configure(
            row=0, column=1, sticky="ew", padx=6, pady=(0, 6)
        )
        self.abort_button.grid_configure(
            row=1, column=0, sticky="ew", padx=(0, 6)
        )
        self.pause_button = ttk.Button(
            buttons,
            text="Pause",
            command=self._toggle_pause,
            state="disabled",
        )
        self.pause_button.grid(
            row=0, column=2, sticky="ew", padx=(6, 0), pady=(0, 6)
        )
        self.emergency_button = ttk.Button(
            buttons,
            text="EMERGENCY STOP",
            style="Emergency.TButton",
            command=self._emergency_stop,
        )
        self.emergency_button.grid(row=1, column=1, sticky="ew", padx=6)
        self.reset_emergency_button = ttk.Button(
            buttons,
            text="Reset E-stop",
            command=self._reset_emergency_stop,
            state="disabled",
        )
        self.reset_emergency_button.grid(
            row=1, column=2, sticky="ew", padx=(6, 0)
        )

    def _toggle_pause(self) -> None:
        if self._emergency_latched or not (
            self._worker and self._worker.is_alive()
        ):
            return
        if self._pause_requested.is_set():
            self._pause_requested.clear()
            self.pause_button.configure(text="Pause")
            self.run_state.set("RUNNING")
            self.run_state_label.configure(style="StateRunning.TLabel")
            self._log("Measurement resumed.")
        else:
            self._pause_requested.set()
            self.pause_button.configure(text="Resume")
            self.run_state.set("PAUSED")
            self.run_state_label.configure(style="StatePaused.TLabel")
            self._log(
                "Measurement pause requested; acquisition will hold between points."
            )

    def _wait_if_paused(self) -> bool:
        while self._pause_requested.is_set():
            if self._abort.wait(0.05):
                return False
        return not self._abort.is_set()

    def _emergency_stop(self) -> None:
        if self._emergency_latched:
            return
        self._emergency_latched = True
        self._abort.set()
        self._pause_requested.clear()
        self._request_hardware_emergency_stop()
        self._set_controls("emergency")
        self._log(
            "EMERGENCY STOP latched. Acquisition abort requested; reset is required."
        )

    def _request_hardware_emergency_stop(self) -> None:
        """Backend hook for supply-off, motor-stop and relay lockout."""

        controller = getattr(self, "hardware_controller", None)
        if controller is None:
            self._log("Simulation E-stop active; no hardware backend is connected.")
            return
        try:
            controller.emergency_stop()
        except Exception as exc:
            self._log(f"Hardware emergency-stop command reported an error: {exc}")

    def _reset_emergency_stop(self) -> None:
        if self._worker and self._worker.is_alive():
            messagebox.showinfo(
                "Emergency stop still active",
                "Wait for the acquisition worker to stop before resetting.",
            )
            return
        self._emergency_latched = False
        self._abort.clear()
        self._pause_requested.clear()
        self._set_controls("ready" if self._connected else "offline")
        self._log("Emergency-stop latch reset.")

    def _toggle_connection(self) -> None:
        if self._emergency_latched:
            messagebox.showerror(
                "Emergency stop active",
                "Reset the emergency stop before connecting.",
            )
            return
        super()._toggle_connection()

    def _on_angular_scan_enabled_changed(self) -> None:
        if self.angular_scan_enabled.get():
            self.coercive_field_enabled.set(True)
            self.plot.set_coercivity(True)
            self._log("Angular scan enabled; each angle will repeat the normal MOKE sweep.")
        else:
            self._log("Angular scan disabled.")
        self._update_start_button_text()

    def _on_drift_correction_changed(self) -> None:
        super()._on_drift_correction_changed()
        self._angular_correct_drift = self.drift_correction_enabled.get()

    def _on_drift_smoothing_changed(self, value: str) -> None:
        super()._on_drift_smoothing_changed(value)
        self._angular_smoothing_percent = float(value)

    def _switch_mode(self, mode: str) -> None:
        self.measurement_mode.set(mode)
        angular = mode == "angular"
        if angular:
            self.normal_card.grid_remove()
            self.angular_card.grid()
            self.mode_display.set("Angular scan")
        else:
            self.angular_card.grid_remove()
            self.normal_card.grid()
            self.mode_display.set("Normal MOKE")
        self.normal_mode_button.configure(
            style="TButton" if angular else "ModeSelected.TButton"
        )
        self.angular_mode_button.configure(
            style="ModeSelected.TButton" if angular else "TButton"
        )
        self._update_start_button_text()
        self._log(f"Measurement mode changed to {self.mode_display.get()}.")

    def _update_start_button_text(self) -> None:
        if not hasattr(self, "start_button"):
            return
        self.start_button.configure(
            text=(
                "Start angular sweep"
                if self.angular_scan_enabled.get()
                else "Start sweep"
            )
        )

    def _read_angular_config(self) -> AngularScanConfig:
        try:
            config = AngularScanConfig(
                start_deg=float(self.angle_start.get()),
                stop_deg=float(self.angle_stop.get()),
                angle_count=int(self.angle_count.get()),
                settle_s=float(self.angle_settle.get()),
                zero_reference=self.angle_zero_reference.get(),
            )
        except ValueError as exc:
            raise ValueError("Angular settings must contain valid numbers.") from exc
        config.validate()
        return config

    def _update_angular_summary(self, *_args: Any) -> None:
        try:
            angular = self._read_angular_config()
            sweep = self._read_config()
            total_points = angular.angle_count * sweep.total_points
            estimated_s = total_points * sweep.dwell_s + max(
                angular.angle_count - 1, 0
            ) * angular.settle_s
            self.angular_summary.set(
                f"{angular.angle_count} angle{'s' if angular.angle_count != 1 else ''} "
                f"· {angular.step_deg:+.4g}° step\n"
                f"{total_points:,} points · approx. {estimated_s / 3600:.2f} h"
            )
        except (ValueError, AttributeError):
            self.angular_summary.set("Check angular settings")

    def _start_sweep(self) -> None:
        if self._emergency_latched:
            messagebox.showerror(
                "Emergency stop active",
                "Reset the emergency stop before starting a measurement.",
            )
            return
        self._pause_requested.clear()
        if not self.angular_scan_enabled.get():
            super()._start_sweep()
            return
        self._start_angular_scan()

    def _simulate_sweep(self, config: SweepConfig) -> None:
        """Normal-scan simulation with pause points between acquisitions."""

        sequence = config.sequence
        random_source = random.Random(420)
        random_walk_V = 0.0
        for index, sweep_point in enumerate(sequence, start=1):
            if not self._wait_if_paused():
                self._events.put(("aborted", None))
                return
            current_A = sweep_point.current_A
            scaled = current_A / config.maximum_current_A
            coercive_offset = 0.18 if sweep_point.branch == "ascending" else -0.18
            signal_V = 0.0018 * math.tanh((scaled - coercive_offset) * 7.0)
            elapsed_s = (index - 1) * config.dwell_s
            signal_V += self.SIMULATION_DRIFT_RATE_V_PER_S * elapsed_s
            signal_V += self.SIMULATION_DRIFT_AMPLITUDE_V * math.sin(
                2.0 * math.pi * elapsed_s / self.SIMULATION_DRIFT_PERIOD_S
            )
            random_walk_V += random_source.gauss(
                0.0, self.SIMULATION_RANDOM_WALK_STEP_V
            )
            signal_V += random_walk_V + random_source.gauss(0.0, 0.000035)
            self._events.put(
                (
                    "point",
                    (
                        index,
                        len(sequence),
                        sweep_point,
                        signal_V,
                        datetime.now().astimezone(),
                    ),
                )
            )
            if index < len(sequence) and self._abort.wait(config.dwell_s):
                self._events.put(("aborted", None))
                return
        self._events.put(("complete", None))

    def _prepare_angular_measurement_file(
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
        filename = f"{safe_filename(metadata.name)}_angular_{timestamp:%Y%m%d_%H%M%S}{extension}"
        self._measurement_path = save_directory / filename
        suffix = 2
        while self._measurement_path.exists():
            filename = (
                f"{safe_filename(metadata.name)}_angular_"
                f"{timestamp:%Y%m%d_%H%M%S}_{suffix}{extension}"
            )
            self._measurement_path = save_directory / filename
            suffix += 1
        writer_class = (
            CsvAngularMeasurementWriter if use_csv else Hdf5AngularMeasurementWriter
        )
        measurement_metadata: dict[str, Any] = {
            "sample_name": metadata.name,
            "operator": metadata.operator,
            "project": metadata.project,
            "started_at": timestamp.isoformat(timespec="seconds"),
            "mode": "angular simulation",
            "phi_zero_reference": angular.zero_reference,
        }
        processing_script = self.processing_script_path.get().strip()
        if processing_script:
            measurement_metadata["processing_script"] = processing_script
        if self.calibration is not None:
            measurement_metadata.update(
                {
                    "calibration_source": str(self.calibration.source_path),
                    "calibration_field_unit": self.calibration.field_unit,
                    "calibration_current_A_json": json.dumps(self.calibration.current_A),
                    "calibration_field_json": json.dumps(self.calibration.field),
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
                "angle_start_deg": angular.start_deg,
                "angle_stop_deg": angular.stop_deg,
                "angle_count": angular.angle_count,
                "angle_step_deg": angular.step_deg,
                "angle_settle_s": angular.settle_s,
                "angles_deg_json": json.dumps(angular.angles),
                "total_points": angular.angle_count * sweep.total_points,
            },
        )
        self.last_saved_file.set(str(self._measurement_path))
        self.save_directory.set(str(self._measurement_path.parent))
        self._save_frontend_state()

    def _start_angular_scan(self) -> None:
        if not self._connected:
            messagebox.showinfo("Connect first", "Connect the simulation before starting a scan.")
            return
        try:
            sweep = self._read_config()
            angular = self._read_angular_config()
        except ValueError as exc:
            messagebox.showerror("Invalid scan", str(exc))
            return
        metadata = SampleMetadata(
            self.sample_name.get().strip(),
            self.operator.get().strip(),
            self.project.get().strip(),
        )
        if not metadata.name:
            messagebox.showerror("Missing sample", "Enter a sample name before starting.")
            return
        if self.calibration is not None and any(
            self.calibration.convert(current_A) is None
            for current_A in (
                sweep.effective_minimum_current_A,
                sweep.maximum_current_A,
            )
        ):
            messagebox.showerror(
                "Calibration range too small",
                "The linked calibration does not cover the selected minimum "
                "and maximum current range.",
            )
            return
        try:
            self._prepare_angular_measurement_file(metadata, sweep, angular)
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
            else "Current setpoint (A)"
        )
        self.plot.set_drift_correction(
            self.drift_correction_enabled.get(),
            self.drift_smoothing_percent.get(),
        )
        self.plot.set_coercivity(self.coercive_field_enabled.get())
        self._angular_correct_drift = self.drift_correction_enabled.get()
        self._angular_smoothing_percent = self.drift_smoothing_percent.get()
        self.progress.configure(value=0)
        self.progress_text.set(
            f"0 / {angular.angle_count * sweep.total_points} points"
        )
        self.latest_current.set("—")
        self.latest_signal.set("—")
        self.current_angle_status.set("phi: preparing…")
        self._abort.clear()
        self._set_controls("running")
        self._log(
            f"Starting angular scan at {angular.angle_count} angles from "
            f"{angular.start_deg:g}° to {angular.stop_deg:g}°."
        )
        self._worker = threading.Thread(
            target=self._simulate_angular_scan,
            args=(sweep, angular),
            daemon=True,
        )
        self._worker.start()

    def _simulate_angular_scan(
        self,
        sweep: SweepConfig,
        angular: AngularScanConfig,
    ) -> None:
        total = angular.angle_count * sweep.total_points
        global_index = 0
        random_source = random.Random(8420)
        random_walk_V = 0.0
        for angle_index, angle_deg in enumerate(angular.angles, start=1):
            if not self._wait_if_paused():
                self._angular_events.put(("aborted", None))
                return
            if angle_index > 1 and self._abort.wait(angular.settle_s):
                self._angular_events.put(("aborted", None))
                return

            self._angular_events.put(
                ("angle_start", (angle_index, angle_deg))
            )

            fields: list[float] = []
            signals: list[float] = []
            branches: list[str] = []
            loops: list[int] = []
            anisotropy = math.cos(math.radians(2.0 * angle_deg)) ** 2
            coercive_fraction = 0.10 + 0.08 * anisotropy
            for sweep_point in sweep.sequence:
                if not self._wait_if_paused():
                    self._angular_events.put(("aborted", None))
                    return
                global_index += 1
                signed_current_A = sweep_point.current_A
                scaled = signed_current_A / sweep.maximum_current_A
                branch_offset = (
                    coercive_fraction
                    if sweep_point.branch == "ascending"
                    else -coercive_fraction
                )
                signal_V = 0.0018 * math.tanh((scaled - branch_offset) * 7.0)
                elapsed_s = (global_index - 1) * sweep.dwell_s
                signal_V += self.SIMULATION_DRIFT_RATE_V_PER_S * elapsed_s
                signal_V += self.SIMULATION_DRIFT_AMPLITUDE_V * math.sin(
                    2.0 * math.pi * elapsed_s / self.SIMULATION_DRIFT_PERIOD_S
                )
                random_walk_V += random_source.gauss(
                    0.0, self.SIMULATION_RANDOM_WALK_STEP_V
                )
                signal_V += random_walk_V + random_source.gauss(0.0, 0.000035)
                field_value = signed_current_A
                if self.calibration is not None:
                    calibrated = self.calibration.convert(signed_current_A)
                    if calibrated is not None:
                        field_value = calibrated
                fields.append(field_value)
                signals.append(signal_V)
                branches.append(sweep_point.branch)
                loops.append(sweep_point.loop)
                self._angular_events.put(
                    (
                        "point",
                        (
                            global_index,
                            total,
                            angle_deg,
                            sweep_point,
                            signal_V,
                            datetime.now().astimezone(),
                        ),
                    )
                )
                if global_index < total and self._abort.wait(sweep.dwell_s):
                    self._angular_events.put(("aborted", None))
                    return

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
                fields,
                plotted_signals,
                branches,
                loops,
            )
            self._angular_events.put(
                ("angle_complete", (angle_index, angle_deg, result))
            )
        self._angular_events.put(("complete", None))

    def _poll_angular_events(self) -> None:
        try:
            while True:
                event, payload = self._angular_events.get_nowait()
                if event == "angle_start":
                    angle_index, angle_deg = payload
                    self.plot.clear()
                    self.current_angle_status.set(
                        f"Angle {angle_index} · phi: {angle_deg:+.3f}°"
                    )
                elif event == "point":
                    index, total, angle_deg, sweep_point, signal_V, measured_at = payload
                    self.current_angle_status.set(f"phi: {angle_deg:+.3f}°")
                    self.latest_current.set(f"{sweep_point.current_A:+.4f} A")
                    self.latest_signal.set(f"{signal_V:.6f} V")
                    self.progress.configure(value=index / total * 100)
                    self.progress_text.set(f"{index} / {total} points")
                    plot_x = sweep_point.current_A
                    if self.calibration is not None:
                        calibrated = self.calibration.convert(
                            sweep_point.current_A
                        )
                        if calibrated is not None:
                            plot_x = calibrated
                    self.plot.add_point(
                        plot_x,
                        signal_V,
                        sweep_point.branch,
                        sweep_point.loop,
                    )
                    if self._measurement_writer is not None:
                        try:
                            self._measurement_writer.append(
                                {
                                    "time": measured_at.isoformat(timespec="milliseconds"),
                                    "data_point": index,
                                    "loop": sweep_point.loop,
                                    "point_in_loop": sweep_point.point_in_loop,
                                    "branch": sweep_point.branch,
                                    "current_with_polarity_A": sweep_point.current_A,
                                    "voltage_measured_V": signal_V,
                                    "angle_deg": angle_deg,
                                }
                            )
                        except (OSError, RuntimeError, ValueError) as exc:
                            try:
                                self._close_measurement("failed")
                            except OSError:
                                pass
                            self._save_failed = True
                            self._abort.set()
                            self._log(f"Angular data save failed: {exc}")
                            messagebox.showerror("Data save failed", str(exc))
                elif event == "angle_complete":
                    angle_index, angle_deg, result = payload
                    self.plot.redraw()
                    if result is not None:
                        self.angular_plot.add_result(angle_deg, result.coercive_field)
                        unit = self.calibration.field_unit if self.calibration else "A"
                        self._log(
                            f"Angle {angle_index}: phi={angle_deg:+.3f}°, "
                            f"Hc={result.coercive_field:.5g} {unit}."
                        )
                    else:
                        self._log(
                            f"Angle {angle_index}: coercive field could not be extracted."
                        )
                elif event == "complete":
                    completed_path = self._measurement_path
                    if not self._save_failed:
                        try:
                            self._close_measurement("completed")
                        except (OSError, RuntimeError, ValueError) as exc:
                            self._save_failed = True
                            messagebox.showerror("Data save failed", str(exc))
                    self._set_controls("ready")
                    self.current_angle_status.set("Angular scan complete")
                    self._log(
                        "Angular scan ended, but its data file is incomplete."
                        if self._save_failed
                        else f"Angular scan saved to {self.last_saved_file.get()}."
                    )
                    if not self._save_failed:
                        self._start_processing_script(completed_path)
                elif event == "aborted":
                    try:
                        self._close_measurement("aborted")
                    except (OSError, RuntimeError, ValueError) as exc:
                        self._log(f"Could not finalize aborted angular file: {exc}")
                    self._set_controls("ready")
                    self.current_angle_status.set("Angular scan aborted")
                    self._log("Angular scan aborted; collected measurements were retained.")
        except Empty:
            pass
        self.after(self.POLL_MS, self._poll_angular_events)

    def _set_controls(self, state: str) -> None:
        emergency = state == "emergency" or self._emergency_latched
        effective_state = "offline" if emergency else state
        super()._set_controls(effective_state)
        running = effective_state == "running"
        if not running:
            self._pause_requested.clear()
        if hasattr(self, "normal_mode_button"):
            mode_state = "disabled" if emergency else "normal"
            self.normal_mode_button.configure(state=mode_state)
            self.angular_mode_button.configure(state=mode_state)
        if hasattr(self, "_angle_inputs"):
            for widget, ready_state in self._angle_inputs:
                widget.configure(
                    state="disabled" if running or emergency else ready_state
                )
        if hasattr(self, "angular_enable_checkboxes"):
            for checkbox in self.angular_enable_checkboxes:
                checkbox.configure(
                    state="disabled" if running or emergency else "normal"
                )
        if hasattr(self, "pause_button"):
            self.pause_button.configure(
                state="normal" if running and not emergency else "disabled",
                text="Pause",
            )
        if hasattr(self, "emergency_button"):
            self.emergency_button.configure(
                state="disabled" if emergency else "normal"
            )
            self.reset_emergency_button.configure(
                state="normal" if emergency else "disabled"
            )
        if emergency:
            self.start_button.configure(state="disabled")
            self.abort_button.configure(state="disabled")
            self.connect_button.configure(state="disabled")
            self.calibration_button.configure(state="disabled")
            self.run_state.set("EMERGENCY STOP")
            self.run_state_label.configure(style="StateEmergency.TLabel")
        self._update_start_button_text()

    def _select_calibration_file(self) -> None:
        super()._select_calibration_file()
        if hasattr(self, "angular_plot"):
            self.angular_plot.set_unit(
                self.calibration.field_unit if self.calibration else "A"
            )


def run() -> None:
    root = tk.Tk()
    MokeFrontendV2(root)
    root.mainloop()


if __name__ == "__main__":
    run()
