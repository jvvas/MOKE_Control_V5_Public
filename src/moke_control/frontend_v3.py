"""MOKE Control V3 with an opt-in PWS4305/Pico hardware backend."""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
from queue import Empty
import threading
import tkinter as tk
from tkinter import messagebox, ttk

from .backend_v3 import (
    HardwareReading,
    MokeHardwareController,
    SweepAborted,
    load_hardware_limits,
)
from .frontend import (
    Hdf5DependencyError,
    PROJECT_ROOT,
    SampleMetadata,
    SweepConfig,
    safe_filename,
)
from .frontend_v2 import MokeFrontendV2
from .storage_v3 import CsvHardwareMeasurementWriter, Hdf5HardwareMeasurementWriter


DEFAULT_PWS4305_RESOURCE = "USB0::VENDOR::PRODUCT::SERIAL::0::INSTR"
INPUT_DIRECTORY = PROJECT_ROOT / "input"
BRANDING_DIRECTORY = PROJECT_ROOT / "assets" / "branding"
ACSM_LOGO_PATH = BRANDING_DIRECTORY / "acsm_header.png"
APP_ICON_PATH = BRANDING_DIRECTORY / "moke_app_icon.png"
LOCKIN_TIME_CONSTANTS = (
    "10 µs", "20 µs", "50 µs", "100 µs", "200 µs", "500 µs",
    "1 ms", "2 ms", "5 ms", "10 ms", "20 ms", "50 ms",
    "100 ms", "200 ms", "500 ms", "1 s", "2 s", "5 s",
)
LOCKIN_ROLL_OFFS = ("6 dB/oct", "12 dB/oct", "24 dB/oct")
LOCKIN_GAINS = ("×1", "×10", "×100")


class MokeFrontendV3(MokeFrontendV2):
    """V2 interface plus explicit simulation/hardware backend selection."""

    LOCKIN_LIVE_INTERVAL_MS = 250

    def _prepare_acsm_header_logo(
        self,
        source: tk.PhotoImage,
        available_height: int,
    ) -> tk.PhotoImage:
        """Trim transparent top padding and keep the logo inside the header."""

        width = source.width()
        height = source.height()
        transparent_top = 0
        try:
            while transparent_top < height - 1:
                if any(
                    not source.transparency_get(x, transparent_top)
                    for x in range(width)
                ):
                    break
                transparent_top += 1
        except (AttributeError, tk.TclError):
            transparent_top = 0

        if transparent_top:
            cropped = tk.PhotoImage(
                master=self.master,
                width=width,
                height=height - transparent_top,
            )
            cropped.tk.call(
                str(cropped),
                "copy",
                str(source),
                "-from",
                0,
                transparent_top,
                width,
                height,
                "-to",
                0,
                0,
            )
        else:
            cropped = source

        if cropped.height() > available_height:
            factor = max(
                2,
                (cropped.height() + available_height - 1) // available_height,
            )
            return cropped.subsample(factor, factor)
        return cropped

    def __init__(self, master: tk.Tk) -> None:
        self.hardware_controller: MokeHardwareController | None = None
        self._hardware_run_active = False
        self._lockin_live_error: str | None = None
        super().__init__(master)
        self._log(
            "MOKE Control V3 loaded. Simulation is the default; hardware output "
            "is enabled only after an explicit hardware Start."
        )
        self.after(self.LOCKIN_LIVE_INTERVAL_MS, self._poll_live_lockin)

    def _configure_window(self) -> None:
        super()._configure_window()
        self.master.title("MOKE Control V3 · Amity")
        self.window_icon: tk.PhotoImage | None = None
        if APP_ICON_PATH.is_file():
            try:
                self.window_icon = tk.PhotoImage(file=str(APP_ICON_PATH))
                self.master.iconphoto(True, self.window_icon)
            except tk.TclError:
                self.window_icon = None

    def _build(self) -> None:
        super()._build()
        self.acsm_logo: tk.PhotoImage | None = None
        self._acsm_logo_source: tk.PhotoImage | None = None
        if ACSM_LOGO_PATH.is_file():
            try:
                header_height = self._px(104)
                self.header.configure(height=header_height)
                self._acsm_logo_source = tk.PhotoImage(
                    file=str(ACSM_LOGO_PATH)
                )
                self.acsm_logo = self._prepare_acsm_header_logo(
                    self._acsm_logo_source,
                    max(1, header_height - self._px(4)),
                )
                logo_column = self.title_column + 1
                ttk.Label(
                    self.header,
                    image=self.acsm_logo,
                    style="HeaderLogo.TLabel",
                ).grid(
                    row=0,
                    column=logo_column,
                    rowspan=2,
                    sticky="e",
                    padx=(self._px(18), self._px(14)),
                )
                self.run_state_label.grid_configure(
                    column=logo_column + 1,
                    padx=(self._px(8), 0),
                )
                self.header.columnconfigure(
                    logo_column + 1,
                    minsize=self._px(125),
                )
            except tk.TclError:
                self.acsm_logo = None

    def _create_variables(self) -> None:
        super()._create_variables()
        self._hardware_limits = load_hardware_limits()
        self.maximum_current.set(
            f"{self._hardware_limits.default_maximum_current_A:g}"
        )
        self.starting_current.set(
            f"{self._hardware_limits.default_starting_current_A:g}"
        )
        self.minimum_current.set(
            f"{self._hardware_limits.default_minimum_current_A:g}"
        )
        self.loop_count.set(str(self._hardware_limits.default_loops))
        self.points_per_loop.set(
            str(self._hardware_limits.default_points_per_loop)
        )
        self.dwell_time.set(f"{self._hardware_limits.default_dwell_s:g}")
        self.backend_mode = tk.StringVar(value="Hardware")
        self.pws4305_resource = tk.StringVar(value=DEFAULT_PWS4305_RESOURCE)
        self.pico_port = tk.StringVar(value="AUTO")
        self.use_anafatec = tk.BooleanVar(value=True)
        self.lockin_time_constant = tk.StringVar(value="100 ms")
        self.lockin_roll_off = tk.StringVar(value="24 dB/oct")
        self.lockin_dynamic_gain = tk.StringVar(value="×1")

    def _metric(
        self,
        parent: ttk.Frame,
        column: int,
        icon: str,
        label: str,
        variable: tk.StringVar,
    ) -> None:
        if label == "LOCK-IN X":
            label = "LOCK-IN LIVE · X / Y / R / θ"
        super()._metric(parent, column, icon, label, variable)

    def _build_status_card(self, parent: ttk.Frame) -> None:
        card = self._card(parent, 2, "Instrument connections")
        card.columnconfigure(0, weight=0)
        card.columnconfigure(1, weight=1)
        self.backend_toggle_button = ttk.Button(
            card,
            text="Switch to hardware",
            command=self._toggle_backend_mode,
        )
        self.backend_toggle_button.grid(
            row=1, column=0, columnspan=2, sticky="ew", pady=(0, 7)
        )
        self.status_labels: dict[str, ttk.Label] = {}
        names = (
            "Power supply",
            "Lock-in",
            "Pico / relay",
            "Angle encoder",
        )
        for row, name in enumerate(names, start=2):
            indicator = ttk.Label(
                card,
                text=f"○  {name}",
                style="Offline.TLabel",
            )
            indicator.grid(row=row, column=0, sticky="w", pady=3, padx=(0, 8))
            self.status_labels[name] = indicator

        self.pws_resource_entry = ttk.Entry(
            card, textvariable=self.pws4305_resource, width=31
        )
        self.pws_resource_entry.grid(row=2, column=1, sticky="ew", pady=3)
        lockin_cell = ttk.Frame(card, style="Card.TFrame")
        lockin_cell.grid(row=3, column=1, sticky="ew", pady=3)
        lockin_cell.columnconfigure(1, weight=1)
        self.lockin_checkbox = ttk.Checkbutton(
            lockin_cell,
            text="Use",
            variable=self.use_anafatec,
            command=self._lockin_usage_changed,
        )
        self.lockin_checkbox.grid(row=0, column=0, sticky="w")
        ttk.Label(
            lockin_cell,
            text=r"USB · \\.\LockIn · serial configured locally",
            style="Muted.TLabel",
            anchor="e",
        ).grid(row=0, column=1, sticky="e")
        self.pico_port_entry = ttk.Entry(
            card, textvariable=self.pico_port, width=31
        )
        self.pico_port_entry.grid(row=4, column=1, sticky="ew", pady=3)
        ttk.Label(
            card,
            text="Pico I²C0 · GP8/GP9",
            style="Muted.TLabel",
            anchor="e",
        ).grid(row=5, column=1, sticky="e", pady=3)

        self.lockin_settings_open = False
        self.lockin_settings_button = ttk.Button(
            card,
            text="▸  Lock-in settings",
            command=self._toggle_lockin_settings,
        )
        self.lockin_settings_button.grid(
            row=7, column=0, columnspan=2, sticky="ew", pady=(8, 3)
        )
        self.lockin_settings_panel = ttk.Frame(card, style="Card.TFrame")
        self.lockin_settings_panel.grid(
            row=8, column=0, columnspan=2, sticky="ew", pady=(2, 0)
        )
        self.lockin_settings_panel.columnconfigure(1, weight=1)
        ttk.Label(
            self.lockin_settings_panel,
            text="Time constant",
            style="Muted.TLabel",
        ).grid(row=0, column=0, sticky="w", pady=3, padx=(10, 8))
        self.lockin_time_constant_box = ttk.Combobox(
            self.lockin_settings_panel,
            textvariable=self.lockin_time_constant,
            values=LOCKIN_TIME_CONSTANTS,
            state="readonly",
            width=15,
        )
        self.lockin_time_constant_box.grid(row=0, column=1, sticky="ew", pady=3)
        ttk.Label(self.lockin_settings_panel, text="Roll-off", style="Muted.TLabel").grid(
            row=1, column=0, sticky="w", pady=3, padx=(10, 8)
        )
        self.lockin_roll_off_box = ttk.Combobox(
            self.lockin_settings_panel,
            textvariable=self.lockin_roll_off,
            values=LOCKIN_ROLL_OFFS,
            state="readonly",
            width=15,
        )
        self.lockin_roll_off_box.grid(row=1, column=1, sticky="ew", pady=3)
        ttk.Label(self.lockin_settings_panel, text="Dynamic gain", style="Muted.TLabel").grid(
            row=2, column=0, sticky="w", pady=3, padx=(10, 8)
        )
        self.lockin_dynamic_gain_box = ttk.Combobox(
            self.lockin_settings_panel,
            textvariable=self.lockin_dynamic_gain,
            values=LOCKIN_GAINS,
            state="readonly",
            width=15,
        )
        self.lockin_dynamic_gain_box.grid(row=2, column=1, sticky="ew", pady=3)
        ttk.Label(self.lockin_settings_panel, text="Reference", style="Muted.TLabel").grid(
            row=3, column=0, sticky="w", pady=3, padx=(10, 8)
        )
        ttk.Label(
            self.lockin_settings_panel,
            text="ExtTTL (fixed)",
            style="Muted.TLabel",
            anchor="e",
        ).grid(
            row=3, column=1, sticky="e", pady=3
        )
        self.lockin_settings_panel.grid_remove()
        self._backend_widgets = (
            self.backend_toggle_button,
            self.pws_resource_entry,
            self.pico_port_entry,
            self.lockin_checkbox,
            self.lockin_time_constant_box,
            self.lockin_roll_off_box,
            self.lockin_dynamic_gain_box,
        )

    def _toggle_lockin_settings(self) -> None:
        self.lockin_settings_open = not self.lockin_settings_open
        if self.lockin_settings_open:
            self.lockin_settings_panel.grid()
            self.lockin_settings_button.configure(text="▾  Lock-in settings")
        else:
            self.lockin_settings_panel.grid_remove()
            self.lockin_settings_button.configure(text="▸  Lock-in settings")

    def _lockin_usage_changed(self) -> None:
        self._set_controls("ready" if self._connected else "offline")

    def _toggle_backend_mode(self) -> None:
        if self._connected:
            return
        self.backend_mode.set(
            "Simulation" if self._using_hardware() else "Hardware (PWS4305 + Pico)"
        )
        self._backend_mode_changed()

    def _backend_mode_changed(self) -> None:
        if self._connected:
            return
        self._set_controls("offline")
        if self.backend_mode.get().startswith("Hardware"):
            self._log(
                "Hardware backend selected. Connect opens communication only; "
                "it does not enable the PWS4305 output."
            )
        else:
            self._log("Simulation backend selected.")

    def _using_hardware(self) -> bool:
        return self.backend_mode.get().startswith("Hardware")

    def _toggle_connection(self) -> None:
        if not self._using_hardware():
            super()._toggle_connection()
            return
        if self._emergency_latched:
            messagebox.showerror(
                "Emergency stop active",
                "Reset the emergency stop before connecting.",
            )
            return
        if self._connected:
            controller = self.hardware_controller
            self.hardware_controller = None
            try:
                if controller is not None:
                    controller.disconnect()
            except Exception as exc:
                messagebox.showerror("Hardware disconnect warning", str(exc))
                self._log(f"Hardware disconnect reported: {exc}")
            self._connected = False
            self._set_controls("offline")
            self.latest_signal.set("—")
            self._log("Hardware disconnected in the verified zero/output-off state.")
            return

        try:
            pico_address = self.pico_port.get().strip()
            controller = MokeHardwareController.from_resources(
                self.pws4305_resource.get(),
                pico_port=(
                    None
                    if pico_address.lower() in {"", "auto", "auto-discover"}
                    else pico_address
                ),
                use_lockin=self.use_anafatec.get(),
                lockin_time_constant_index=LOCKIN_TIME_CONSTANTS.index(
                    self.lockin_time_constant.get()
                ),
                lockin_roll_off_index=LOCKIN_ROLL_OFFS.index(
                    self.lockin_roll_off.get()
                ),
                lockin_hard_gain=int(
                    self.lockin_dynamic_gain.get().removeprefix("×")
                ),
            )
            status = controller.connect()
        except Exception as exc:
            messagebox.showerror("Hardware connection failed", str(exc))
            self._log(f"Hardware connection failed: {exc}")
            return
        self.hardware_controller = controller
        self._connected = True
        self._set_controls("ready")
        self._log(
            f"Hardware connected passively: {status['power_supply']}. "
            + (
                f"{status['lockin']} configured as in the old UI. "
                if self.use_anafatec.get()
                else "Lock-in disabled. "
            )
            + "No PWS4305 output/current command was sent."
        )

    @staticmethod
    def _format_lockin_live(values: dict[str, object]) -> str:
        return (
            f"X {float(values['X_V']):+.4g} V\n"
            f"Y {float(values['Y_V']):+.4g} V\n"
            f"R {float(values['R_V']):.4g} V\n"
            f"θ {float(values['theta_deg']):+.3f}°"
            + (" · OVERLOAD" if bool(values.get("overload", False)) else "")
        )

    def _poll_live_lockin(self) -> None:
        controller = self.hardware_controller
        if (
            self._connected
            and self._using_hardware()
            and not self._hardware_run_active
            # Never perform a potentially blocking USB lock-in read on the Tk
            # thread while the motor/calibration worker is active.
            and not getattr(self, "_stage_busy", False)
            and controller is not None
            and controller.lockin is not None
        ):
            try:
                values = controller.read_lockin()
                self.latest_signal.set(self._format_lockin_live(values))
                self._lockin_live_error = None
            except Exception as exc:
                error = str(exc)
                self.latest_signal.set("Lock-in read unavailable")
                if error != self._lockin_live_error:
                    self._log(f"Live Anfatec read failed: {error}")
                    self._lockin_live_error = error
        self.after(self.LOCKIN_LIVE_INTERVAL_MS, self._poll_live_lockin)

    def _set_controls(self, state: str) -> None:
        super()._set_controls(state)
        if not hasattr(self, "backend_mode"):
            return
        hardware = self._using_hardware()
        running = state == "running"
        connected = self._connected and state != "emergency"
        if hasattr(self, "_backend_widgets"):
            self.backend_toggle_button.configure(
                state="disabled" if connected or running else "normal",
                text=(
                    "Switch to simulation"
                    if hardware
                    else "Switch to hardware"
                ),
            )
            entry_state = "disabled" if connected or running or not hardware else "normal"
            self.pws_resource_entry.configure(state=entry_state)
            self.pico_port_entry.configure(state=entry_state)
            self.lockin_checkbox.configure(state=entry_state)
            lockin_state = (
                "readonly"
                if entry_state == "normal" and self.use_anafatec.get()
                else "disabled"
            )
            self.lockin_time_constant_box.configure(state=lockin_state)
            self.lockin_roll_off_box.configure(state=lockin_state)
            self.lockin_dynamic_gain_box.configure(state=lockin_state)
        names = (
            "Power supply",
            "Lock-in",
            "Pico / relay",
            "Angle encoder",
        )
        for name in names:
            online = connected and (
                not hardware
                or name in {"Power supply", "Pico / relay"}
                or (name == "Lock-in" and self.use_anafatec.get())
            )
            display_name = name
            self.status_labels[name].configure(
                text=f"{'●' if online else '○'}  {display_name}",
                style="Online.TLabel" if online else "Offline.TLabel",
            )
        if hardware:
            self.connect_button.configure(
                text="Disconnect hardware" if connected else "Connect hardware"
            )

    def _prepare_hardware_measurement_file(
        self,
        metadata: SampleMetadata,
        config: SweepConfig,
    ) -> None:
        save_directory = Path(self.save_directory.get()).expanduser()
        if save_directory.exists() and not save_directory.is_dir():
            raise OSError(f"Save location is not a folder: {save_directory}")
        timestamp = datetime.now().astimezone()
        use_csv = self.storage_format.get() == "CSV for Excel (.csv)"
        extension = ".csv" if use_csv else ".h5"
        filename = f"{safe_filename(metadata.name)}_v3_{timestamp:%Y%m%d_%H%M%S}{extension}"
        self._measurement_path = save_directory / filename
        suffix = 2
        while self._measurement_path.exists():
            filename = (
                f"{safe_filename(metadata.name)}_v3_"
                f"{timestamp:%Y%m%d_%H%M%S}_{suffix}{extension}"
            )
            self._measurement_path = save_directory / filename
            suffix += 1
        writer_class = (
            CsvHardwareMeasurementWriter if use_csv else Hdf5HardwareMeasurementWriter
        )
        controller = self.hardware_controller
        measurement_metadata = {
            "sample_name": metadata.name,
            "operator": metadata.operator,
            "project": metadata.project,
            "started_at": timestamp.isoformat(timespec="seconds"),
            "mode": "hardware_with_anafatec" if self.use_anafatec.get() else "hardware_control_only",
            "signal_source": "Anfatec X" if self.use_anafatec.get() else "PWS4305 voltage readback",
            "power_supply_identity": (
                controller.power_supply_identity if controller is not None else ""
            ),
            "pws4305_resource": self.pws4305_resource.get(),
            "pico_port": self.pico_port.get().strip() or "AUTO",
            "lockin_identity": controller.lockin_identity if controller is not None else "",
            "lockin_configuration": (
                f"reference=ExtTTL; time_constant={self.lockin_time_constant.get()}; "
                f"roll_off={self.lockin_roll_off.get()}; "
                f"dynamic_gain={self.lockin_dynamic_gain.get()}; "
                "coupling=AC; phase_deg=0; harmonic=1"
                if self.use_anafatec.get()
                else "disabled"
            ),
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
                "maximum_current_A": config.maximum_current_A,
                "starting_current_A": config.effective_starting_current_A,
                "minimum_current_A": config.effective_minimum_current_A,
                "loops": config.loops,
                "points_per_loop": config.points_per_loop,
                "dwell_s": config.dwell_s,
                "total_points": config.total_points,
                "path": "starting current to maximum to minimum to maximum",
                "relay_switching": "only at verified zero current with output off",
            },
        )
        self.last_saved_file.set(str(self._measurement_path))
        self.save_directory.set(str(self._measurement_path.parent))
        self._save_frontend_state()

    def _start_sweep(self) -> None:
        if not self._using_hardware():
            super()._start_sweep()
            return
        if self._emergency_latched:
            messagebox.showerror(
                "Emergency stop active",
                "Reset the emergency stop before starting a measurement.",
            )
            return
        if not self._connected or self.hardware_controller is None:
            messagebox.showinfo("Connect first", "Connect the hardware before starting.")
            return
        if self.angular_scan_enabled.get():
            messagebox.showinfo(
                "Angular hardware scan not enabled",
                "V3 currently enables the verified normal current sweep only. "
                "Motor/encoder calibration is still required for angular hardware scans.",
            )
            return
        try:
            config = self._read_config()
            limits = self.hardware_controller.limits
            if config.points_per_loop < limits.minimum_points_per_loop:
                raise ValueError(
                    "Points per loop must be at least "
                    f"{limits.minimum_points_per_loop}."
                )
            if max(
                abs(config.maximum_current_A),
                abs(config.effective_minimum_current_A),
                abs(config.effective_starting_current_A),
            ) > limits.maximum_current_A:
                raise ValueError(
                    "Selected current range exceeds the configured hardware limit of "
                    f"{limits.maximum_current_A:g} A."
                )
        except ValueError as exc:
            messagebox.showerror("Invalid sweep", str(exc))
            return
        metadata = SampleMetadata(
            self.sample_name.get().strip(),
            self.operator.get().strip(),
            self.project.get().strip(),
        )
        if not metadata.name:
            messagebox.showerror("Missing sample", "Enter a sample name before starting.")
            return
        try:
            self._prepare_hardware_measurement_file(metadata, config)
        except (OSError, Hdf5DependencyError) as exc:
            messagebox.showerror("Cannot save data", str(exc))
            return

        self._save_failed = False
        self.plot.clear()
        self.plot.set_measurement_shape(config.points_per_loop)
        self.plot.set_x_axis_label("PWS4305 measured current (signed A)")
        self.plot.set_y_axis_label(
            "Anfatec lock-in X (V)"
            if self.use_anafatec.get()
            else "PWS4305 output voltage (V)"
        )
        self.plot.set_drift_correction(False, self.drift_smoothing_percent.get())
        self.plot.set_coercivity(False)
        self.progress.configure(value=0)
        self.progress_text.set(f"0 / {config.total_points} points")
        self.latest_current.set("—")
        self.latest_signal.set(
            "Waiting for Anfatec X" if self.use_anafatec.get()
            else "No lock-in · supply readback"
        )
        self._abort.clear()
        self._pause_requested.clear()
        self._hardware_run_active = True
        self._set_controls("running")
        self._log(
            f"Starting {'Anfatec' if self.use_anafatec.get() else 'control-only'} "
            f"hardware sweep: {config.effective_starting_current_A:+g} A → "
            f"{config.maximum_current_A:+g} A → "
            f"{config.effective_minimum_current_A:+g} A → "
            f"{config.maximum_current_A:+g} A."
        )
        self._worker = threading.Thread(
            target=self._run_hardware_sweep, args=(config,), daemon=True
        )
        self._worker.start()

    def _run_hardware_sweep(self, config: SweepConfig) -> None:
        controller = self.hardware_controller
        if controller is None:
            self._events.put(("hardware_error", "Hardware controller disappeared"))
            return

        def on_point(index: int, total: int, reading: HardwareReading) -> None:
            self._events.put(("hardware_point", (index, total, reading)))

        try:
            controller.run_sweep(
                maximum_current_A=config.maximum_current_A,
                starting_current_A=config.effective_starting_current_A,
                minimum_current_A=config.effective_minimum_current_A,
                loops=config.loops,
                points_per_loop=config.points_per_loop,
                dwell_s=config.dwell_s,
                on_point=on_point,
                should_abort=self._abort.is_set,
                wait_until_ready=self._wait_if_paused,
            )
        except SweepAborted:
            self._events.put(("hardware_aborted", None))
        except Exception as exc:
            self._events.put(("hardware_error", str(exc)))
        else:
            self._events.put(("hardware_complete", None))

    def _poll_events(self) -> None:
        if not self._hardware_run_active:
            super()._poll_events()
            return
        try:
            while True:
                event, payload = self._events.get_nowait()
                if event == "hardware_point":
                    index, total, reading = payload
                    point = reading.point
                    signal_V = (
                        reading.lockin_x_V
                        if reading.lockin_x_V is not None
                        else reading.measured_voltage_V
                    )
                    self.plot.add_point(
                        reading.measured_current_A,
                        signal_V,
                        point.branch,
                        point.loop,
                    )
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
                        self.latest_signal.set(f"{reading.measured_voltage_V:.6f} V supply")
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
                                    "lockin_theta_deg": _nan_if_none(reading.lockin_theta_deg),
                                    "lockin_status": -1 if reading.lockin_status is None else reading.lockin_status,
                                    "lockin_overload": 0 if reading.lockin_overload is None else int(reading.lockin_overload),
                                }
                            )
                        except (OSError, RuntimeError, ValueError) as exc:
                            self._save_failed = True
                            self._abort.set()
                            self._log(f"Data save failed; abort requested: {exc}")
                    self._log(
                        f"Loop {point.loop}, point {point.point_in_loop}: "
                        f"command={reading.commanded_current_A:+.5g} A, "
                        f"readback={reading.measured_current_A:+.5g} A, "
                        f"polarity={reading.polarity}, signal={signal_V:+.6g} V."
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
                        else "aborted" if event == "hardware_aborted" else "failed"
                    )
                    finalize_failed = False
                    try:
                        self._close_measurement(status)
                    except (OSError, RuntimeError, ValueError) as exc:
                        finalize_failed = True
                        self._log(f"Could not finalize data file: {exc}")
                    self._hardware_run_active = False
                    self._set_controls("ready")
                    if event == "hardware_complete":
                        self._log(
                            f"Hardware sweep complete in zero/output-off/positive state. "
                            f"Data saved to {self.last_saved_file.get()}."
                        )
                        if not self._save_failed and not finalize_failed:
                            self._start_processing_script(completed_path)
                    elif event == "hardware_aborted":
                        self._log(
                            "Hardware sweep aborted and returned to the safe zero state."
                        )
                    else:
                        self._log(f"Hardware sweep failed: {payload}")
                        messagebox.showerror("Hardware sweep failed", str(payload))
        except Empty:
            pass
        self.after(self.POLL_MS, self._poll_events)

    def _on_close(self) -> None:
        if self._worker and self._worker.is_alive():
            if not messagebox.askyesno(
                "Sweep running",
                "Abort the hardware sweep, force output off, and close?",
            ):
                return
            self._abort.set()
            if self.hardware_controller is not None:
                try:
                    self.hardware_controller.emergency_stop()
                except Exception as exc:
                    messagebox.showerror("Emergency shutdown warning", str(exc))
            self._worker.join(timeout=5.0)
            if self._worker.is_alive():
                messagebox.showerror(
                    "Hardware worker still stopping",
                    "The output-off command was sent, but the acquisition thread "
                    "has not stopped yet. Wait and close the application again.",
                )
                return
        if self.hardware_controller is not None:
            try:
                self.hardware_controller.disconnect()
            except Exception as exc:
                messagebox.showerror("Hardware disconnect warning", str(exc))
        try:
            self._close_measurement("aborted")
        except (OSError, RuntimeError, ValueError):
            pass
        self._save_frontend_state()
        self.master.destroy()


def run() -> None:
    root = tk.Tk()
    MokeFrontendV3(root)
    root.mainloop()


def _nan_if_none(value: float | None) -> float:
    return float("nan") if value is None else value


if __name__ == "__main__":
    run()
