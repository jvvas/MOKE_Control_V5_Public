"""MOKE Control V4 with guarded motor control and live phi acquisition."""

from __future__ import annotations

from pathlib import Path
from queue import Empty, Queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from drivers.angular_stage import PhiReading
from drivers.phi_calibration_builder import (
    PhiCalibrationBuildError,
    build_phi_calibration,
)

from .backend_v4 import MokeHardwareControllerV4
from .frontend import (
    PROJECT_ROOT,
    USER_CONFIG_DIRECTORY,
    load_frontend_state,
    write_json_atomic,
)
from .frontend_v2 import AngularCoercivityPlot
from .frontend_v3 import (
    LOCKIN_ROLL_OFFS,
    LOCKIN_TIME_CONSTANTS,
    MokeFrontendV3,
)


class MokeFrontendV4(MokeFrontendV3):
    """V3 plus a Windows-facing angular-stage control and phi panel."""

    HARDWARE_CONTROLLER_CLASS = MokeHardwareControllerV4
    PHI_LIVE_INTERVAL_MS = 500
    MELQUANT_MARK_PATH = PROJECT_ROOT / "assets" / "branding" / "melquant_mark.png"
    DEFAULT_PHI_CALIBRATION_PATH = PROJECT_ROOT / "input" / "phi_calibration_auto.csv"
    V4_STATE_PATH = USER_CONFIG_DIRECTORY / "frontend_v4_state.json"

    def __init__(self, master: tk.Tk) -> None:
        self.hardware_controller: MokeHardwareControllerV4 | None = None
        self._stage_busy = False
        self._stage_events: Queue[tuple[str, object]] = Queue()
        self._phi_live_error: str | None = None
        super().__init__(master)
        self._log(
            "MOKE Control V4 loaded. Motor commands force the PWS4305 to "
            "verified zero/output-off before movement."
        )
        self.after(self.PHI_LIVE_INTERVAL_MS, self._poll_live_phi)
        self.after(self.POLL_MS, self._poll_stage_events)

    def _configure_window(self) -> None:
        super()._configure_window()
        self.master.title("MOKE Control V4 · Amity")

    def _build(self) -> None:
        super()._build()

        header_state_label = self.run_state_label
        header_state_label.grid_remove()
        self._build_side_status_and_view(self.v4_right_rail, row=0)

        if self.acsm_logo is not None:
            for widget in self.header.winfo_children():
                grid = widget.grid_info()
                if (
                    isinstance(widget, ttk.Label)
                    and widget.cget("image")
                    and grid.get("column") == self.title_column + 1
                ):
                    widget.grid_configure(
                        column=self.title_column + 2,
                        sticky="e",
                        padx=(self._px(8), self._px(14)),
                    )
                    break

    def _create_variables(self) -> None:
        super()._create_variables()
        v4_state = load_frontend_state(self.V4_STATE_PATH)
        saved_calibration = v4_state.get("phi_calibration_path", "")
        if saved_calibration and Path(saved_calibration).is_file():
            default_calibration = saved_calibration
        elif self.DEFAULT_PHI_CALIBRATION_PATH.is_file():
            default_calibration = str(self.DEFAULT_PHI_CALIBRATION_PATH)
        else:
            default_calibration = ""
        self.phi_live_text = tk.StringVar(value="phi: not connected")
        self.phi_calibration_path = tk.StringVar(value=default_calibration)
        self.stage_step_count = tk.StringVar(value="32")
        self.stage_step_delay_ms = tk.StringVar(value="75")
        self.stage_settle_s = tk.StringVar(value="0.20")
        self.rotation_stage_feedback = tk.StringVar(
            value="Stage idle · connect hardware to read angle and magnitude"
        )

    def _save_frontend_state(self) -> None:
        super()._save_frontend_state()
        if not hasattr(self, "phi_calibration_path"):
            return
        try:
            write_json_atomic(
                self.V4_STATE_PATH,
                {"phi_calibration_path": self.phi_calibration_path.get()},
            )
        except OSError as exc:
            if hasattr(self, "log_text"):
                self._log(f"Could not remember V4 calibration: {exc}")

    def _build_metrics(self, parent: ttk.Frame) -> None:
        """V4 places metrics in the right rail built beside the plot."""

        self._v4_visualization_parent = parent

    def _build_plot(self, parent: ttk.Frame) -> None:
        """Use a wide rectangular plot with a compact right-side data rail."""

        parent.rowconfigure(0, weight=1)
        parent.rowconfigure(1, weight=0)
        visualization = ttk.Frame(parent, style="App.TFrame")
        visualization.grid(
            row=0,
            column=0,
            rowspan=2,
            sticky="nsew",
            pady=(0, self._px(12)),
        )
        visualization.rowconfigure(0, weight=1)
        visualization.columnconfigure(0, weight=5, minsize=self._px(740))
        # Keep the data rail compact: the two live-reading cards share the
        # width that one full-size card previously occupied.
        visualization.columnconfigure(1, weight=0, minsize=self._px(300))

        self.plot_host = ttk.Frame(visualization, style="App.TFrame")
        self.plot_host.grid(
            row=0,
            column=0,
            sticky="nsew",
            padx=(0, self._px(12)),
        )
        self.plot_host.columnconfigure(0, weight=1)
        self.plot_host.rowconfigure(1, weight=1)
        self._build_measurement_view_header(self.plot_host)
        self._build_normal_plot(self.plot_host)
        self.normal_card.grid_configure(row=1)
        self._build_angular_plot(self.plot_host)
        self.angular_card.grid_remove()

        rail = ttk.Frame(visualization, style="App.TFrame")
        rail.grid(row=0, column=1, sticky="nsew")
        rail.columnconfigure((0, 1), weight=1, uniform="live_metrics")
        self.v4_right_rail = rail
        self._build_side_metric(
            rail,
            row=1,
            column=0,
            icon="◎",
            label="CURRENT SETPOINT",
            variable=self.latest_current,
        )
        self._build_side_metric(
            rail,
            row=1,
            column=1,
            icon="∿",
            label="LOCK-IN LIVE",
            variable=self.latest_signal,
        )
        self._build_rotation_feedback(rail, row=2)
        rail.rowconfigure(3, weight=1)

    def _build_measurement_view_header(self, parent: ttk.Frame) -> None:
        """Keep the Normal/Angular selector directly above the active plot."""

        header = ttk.Frame(
            parent,
            style="Card.TFrame",
            padding=(self._px(12), self._px(9)),
        )
        header.grid(
            row=0,
            column=0,
            sticky="ew",
            pady=(0, self._px(10)),
        )
        tk.Frame(
            header,
            width=self._px(4),
            height=self._px(38),
            background="#efb300",
        ).pack(side="left", fill="y", padx=(0, self._px(10)))
        ttk.Label(
            header,
            text="MEASUREMENT VIEW",
            style="Muted.TLabel",
        ).pack(side="left", padx=(0, self._px(14)))

        buttons = ttk.Frame(header, style="Card.TFrame")
        buttons.pack(side="left")
        self.normal_mode_button = ttk.Button(
            buttons,
            text="Normal MOKE",
            style="ModeSelected.TButton",
            command=lambda: self._switch_mode("normal"),
        )
        self.normal_mode_button.pack(side="left", padx=(0, self._px(6)))
        self.angular_mode_button = ttk.Button(
            buttons,
            text="Angular MOKE",
            command=lambda: self._switch_mode("angular"),
        )
        self.angular_mode_button.pack(side="left")

        ttk.Label(
            header,
            textvariable=self.mode_display,
            style="CardTitle.TLabel",
        ).pack(side="right", padx=(self._px(12), 0))

    def _build_side_status_and_view(self, parent: ttk.Frame, *, row: int) -> None:
        """Build the compact system-state tile in the right data rail."""

        card = ttk.Frame(
            parent,
            style="Card.TFrame",
            padding=(self._px(7), self._px(8)),
        )
        card.grid(
            row=row,
            column=0,
            columnspan=2,
            sticky="ew",
            pady=(0, self._px(10)),
        )
        card.columnconfigure(0, weight=1)
        ttk.Label(card, text="SYSTEM STATE", style="Muted.TLabel").grid(
            row=0, column=0, sticky="w", pady=(0, self._px(6))
        )
        self.run_state_label = ttk.Label(
            card,
            textvariable=self.run_state,
            style="StateIdle.TLabel",
            anchor="center",
        )
        self.run_state_label.grid(row=1, column=0, sticky="ew")

    def _build_side_metric(
        self,
        parent: ttk.Frame,
        *,
        row: int,
        column: int,
        icon: str,
        label: str,
        variable: tk.StringVar,
    ) -> None:
        card = ttk.Frame(
            parent,
            style="Card.TFrame",
            padding=(self._px(7), self._px(8)),
        )
        card.grid(
            row=row,
            column=column,
            sticky="nsew",
            padx=(0, self._px(5)) if column == 0 else (self._px(5), 0),
            pady=(0, self._px(10)),
        )
        stripe = tk.Frame(
            card,
            width=self._px(3),
            height=self._px(58),
            background="#efb300",
        )
        stripe.pack(side="left", fill="y", padx=(0, self._px(6)))
        ttk.Label(
            card,
            text=icon,
            style="CardTitle.TLabel",
            font=("Arial", 17, "bold"),
            anchor="center",
            width=1,
        ).pack(side="left", padx=(0, self._px(6)))
        content = ttk.Frame(card, style="Card.TFrame")
        content.pack(side="left", fill="both", expand=True)
        ttk.Label(content, text=label, style="Muted.TLabel").pack(anchor="w")
        value_label_options: dict[str, object] = {}
        if label == "LOCK-IN LIVE":
            value_label_options["font"] = ("Arial", 9, "bold")
        ttk.Label(
            content,
            textvariable=variable,
            style="CardTitle.TLabel",
            justify="left",
            wraplength=self._px(105 if label == "LOCK-IN LIVE" else 95),
            **value_label_options,
        ).pack(anchor="w", pady=(self._px(5), 0))

    def _build_rotation_feedback(self, parent: ttk.Frame, *, row: int) -> None:
        card = ttk.Frame(
            parent,
            style="Card.TFrame",
            padding=(self._px(11), self._px(9)),
        )
        card.grid(
            row=row,
            column=0,
            columnspan=2,
            sticky="ew",
            pady=(0, self._px(10)),
        )
        self.rotation_feedback_card = card
        tk.Frame(
            card,
            width=self._px(4),
            height=self._px(70),
            background="#efb300",
        ).pack(side="left", fill="y", padx=(0, self._px(10)))
        ttk.Label(
            card,
            text="↻",
            style="CardTitle.TLabel",
            font=("Arial", 25, "bold"),
            width=2,
            anchor="center",
        ).pack(side="left", padx=(0, self._px(9)))
        self.rotation_feedback_actions = ttk.Frame(card, style="Card.TFrame")
        self.rotation_feedback_actions.pack(side="right", padx=(self._px(6), 0))
        content = ttk.Frame(card, style="Card.TFrame")
        content.pack(side="left", fill="both", expand=True)
        self.rotation_feedback_content = content
        ttk.Label(
            content,
            text="ROTATION STAGE",
            style="Muted.TLabel",
        ).pack(anchor="w")
        self.rotation_feedback_label = ttk.Label(
            content,
            textvariable=self.rotation_stage_feedback,
            style="CardTitle.TLabel",
            justify="left",
            wraplength=self._px(235),
        )
        self.rotation_feedback_label.pack(anchor="w", pady=(self._px(5), 0))

    def _build_angular_plot(self, parent: ttk.Frame) -> None:
        """Build a compact polar plot with settings anchored at bottom-right."""

        self.angular_card = ttk.Frame(parent, style="Card.TFrame", padding=12)
        self.angular_card.grid(row=1, column=0, sticky="nsew")
        self.angular_card.columnconfigure(0, weight=3)
        self.angular_card.columnconfigure(1, weight=0, minsize=self._px(235))
        self.angular_card.rowconfigure(1, weight=1)

        header = ttk.Frame(self.angular_card, style="Card.TFrame")
        header.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        tk.Frame(
            header,
            width=self._px(4),
            height=self._px(40),
            background="#efb300",
        ).pack(side="left", padx=(0, self._px(10)))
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
        angular_toggle.pack(side="right", padx=(self._px(12), 0))
        self.angular_enable_checkboxes.append(angular_toggle)
        ttk.Label(
            header,
            textvariable=self.current_angle_status,
            style="Muted.TLabel",
        ).pack(side="right")

        plot_holder = ttk.Frame(self.angular_card, style="Card.TFrame")
        plot_holder.grid(row=1, column=0, sticky="nsew", padx=(0, self._px(10)))
        plot_holder.columnconfigure(0, weight=1)
        plot_holder.rowconfigure(0, weight=1)
        self.angular_plot = AngularCoercivityPlot(
            plot_holder,
            width=self._px(470),
            height=self._px(380),
            left_aligned=True,
        )
        self.angular_plot.grid(row=0, column=0, sticky="nsew")
        self.angular_plot.set_unit(
            self.calibration.field_unit if self.calibration else "A"
        )

        settings = ttk.Frame(
            self.angular_card,
            style="Card.TFrame",
            padding=(self._px(12), self._px(10)),
        )
        settings.grid(row=1, column=1, sticky="se")
        settings.columnconfigure(1, weight=1)
        ttk.Label(settings, text="Angular settings", style="CardTitle.TLabel").grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, self._px(6))
        )
        ttk.Label(
            settings,
            textvariable=self.angular_summary,
            style="CardTitle.TLabel",
            wraplength=self._px(215),
        ).grid(row=1, column=0, columnspan=2, sticky="w")
        ttk.Label(
            settings,
            text="Each angle repeats the complete normal MOKE sweep using the left-side settings.",
            style="Muted.TLabel",
            wraplength=self._px(215),
            justify="left",
        ).grid(
            row=2,
            column=0,
            columnspan=2,
            sticky="w",
            pady=(self._px(5), self._px(8)),
        )
        ttk.Separator(settings).grid(
            row=3,
            column=0,
            columnspan=2,
            sticky="ew",
            pady=(0, self._px(6)),
        )

        self._angle_inputs = []
        for row, (label, variable) in enumerate(
            (
                ("Start phi (deg)", self.angle_start),
                ("Stop phi (deg)", self.angle_stop),
                ("Number of angles", self.angle_count),
                ("Rotation settle (s)", self.angle_settle),
            ),
            start=4,
        ):
            ttk.Label(settings, text=label, style="Muted.TLabel").grid(
                row=row,
                column=0,
                sticky="w",
                padx=(0, self._px(8)),
                pady=self._px(2),
            )
            entry = ttk.Entry(settings, textvariable=variable, width=12)
            entry.grid(row=row, column=1, sticky="ew", pady=self._px(2))
            self._angle_inputs.append((entry, "normal"))

    def _build_run_panel(self, parent: ttk.Frame) -> None:
        controls = ttk.Frame(
            self.v4_right_rail,
            style="Card.TFrame",
            padding=(self._px(10), self._px(10)),
        )
        controls.grid(row=3, column=0, columnspan=2, sticky="sew")
        controls.columnconfigure(
            (0, 1, 2),
            weight=1,
            uniform="run_tiles",
            minsize=self._px(88),
        )
        controls.rowconfigure((1, 2), weight=1, uniform="run_rows")
        ttk.Label(controls, text="RUN CONTROLS", style="Muted.TLabel").grid(
            row=0, column=0, columnspan=3, sticky="w", pady=(0, self._px(7))
        )

        tile_padding = (self._px(5), self._px(9))
        self.connect_button = ttk.Button(
            controls,
            text="Connect\nsimulation",
            command=self._toggle_connection,
            padding=tile_padding,
        )
        self.connect_button.grid(
            row=1, column=0, sticky="nsew", padx=(0, 3), pady=(0, 3)
        )
        self.start_button = ttk.Button(
            controls,
            text="Start\nsweep",
            style="Accent.TButton",
            command=self._start_sweep,
            padding=tile_padding,
        )
        self.start_button.grid(
            row=1, column=1, sticky="nsew", padx=3, pady=(0, 3)
        )
        self.pause_button = ttk.Button(
            controls,
            text="Pause",
            command=self._toggle_pause,
            state="disabled",
            padding=tile_padding,
        )
        self.pause_button.grid(
            row=1, column=2, sticky="nsew", padx=(3, 0), pady=(0, 3)
        )
        self.abort_button = ttk.Button(
            controls,
            text="Abort",
            style="Danger.TButton",
            command=self._abort_sweep,
            padding=tile_padding,
        )
        self.abort_button.grid(
            row=2, column=0, sticky="nsew", padx=(0, 3), pady=(3, 0)
        )
        self.emergency_button = ttk.Button(
            controls,
            text="EMERGENCY\nSTOP",
            style="Emergency.TButton",
            command=self._emergency_stop,
            padding=tile_padding,
        )
        self.emergency_button.grid(
            row=2, column=1, sticky="nsew", padx=3, pady=(3, 0)
        )
        self.reset_emergency_button = ttk.Button(
            controls,
            text="Reset\nE-stop",
            command=self._reset_emergency_stop,
            state="disabled",
            padding=tile_padding,
        )
        self.reset_emergency_button.grid(
            row=2, column=2, sticky="nsew", padx=(3, 0), pady=(3, 0)
        )

        progress_area = ttk.Frame(parent, style="App.TFrame")
        progress_area.grid(row=2, column=0, sticky="ew")
        progress_area.columnconfigure(0, weight=1)
        self.progress = ttk.Progressbar(progress_area, maximum=100)
        self.progress.grid(row=0, column=0, sticky="ew")
        ttk.Label(
            progress_area,
            textvariable=self.progress_text,
            style="Subtitle.TLabel",
        ).grid(row=1, column=0, sticky="w", pady=(self._px(4), 0))

        log_card = ttk.Frame(parent, style="Card.TFrame", padding=self._px(9))
        log_card.grid(
            row=3,
            column=0,
            sticky="ew",
            pady=(self._px(9), 0),
        )
        log_card.columnconfigure(0, weight=1)
        log_header = ttk.Frame(log_card, style="Card.TFrame")
        log_header.grid(row=0, column=0, sticky="ew", pady=(0, self._px(5)))
        tk.Frame(
            log_header,
            width=self._px(4),
            height=self._px(30),
            background="#efb300",
        ).pack(side="left", padx=(0, self._px(9)))
        ttk.Label(log_header, text="Activity log", style="CardTitle.TLabel").pack(
            side="left"
        )
        self.log_text = tk.Text(
            log_card,
            height=3,
            background="#f8fafc",
            foreground="#3d4b5f",
            insertbackground="#172033",
            relief="flat",
            padx=self._px(8),
            pady=self._px(6),
            font=("Arial", 11),
            state="disabled",
        )
        self.log_text.grid(row=1, column=0, sticky="ew")

        footer = ttk.Frame(parent, style="App.TFrame")
        footer.grid(
            row=4,
            column=0,
            sticky="ew",
            pady=(self._px(8), 0),
        )
        footer.columnconfigure(1, weight=1)
        ttk.Label(
            footer,
            text="Developed at Amity Center for Spintronic Materials",
            style="Subtitle.TLabel",
        ).grid(row=0, column=0, sticky="w")
        self.melquant_mark: tk.PhotoImage | None = None
        if self.MELQUANT_MARK_PATH.is_file():
            try:
                mark = tk.PhotoImage(file=str(self.MELQUANT_MARK_PATH))
                divisor = max(
                    1,
                    (max(mark.width(), mark.height()) + self._px(69)) // self._px(70),
                )
                self.melquant_mark = mark.subsample(divisor, divisor)
                ttk.Label(
                    footer,
                    image=self.melquant_mark,
                    style="HeaderLogo.TLabel",
                ).grid(row=0, column=2, sticky="e")
            except tk.TclError:
                self.melquant_mark = None
        if self.melquant_mark is None:
            ttk.Frame(
                footer,
                style="App.TFrame",
                width=self._px(80),
                height=self._px(45),
            ).grid(row=0, column=2, sticky="e")

    def _build_status_card(self, parent: ttk.Frame) -> None:
        super()._build_status_card(parent)
        card = self.pico_port_entry.master
        self.angular_stage_panel_open = False
        self.angular_stage_button = ttk.Button(
            card,
            text="▸  Angular stage",
            command=self._toggle_angular_stage_panel,
        )
        self.angular_stage_button.grid(
            row=9, column=0, columnspan=2, sticky="ew", pady=(8, 3)
        )
        self.angular_stage_panel = ttk.Frame(card, style="Card.TFrame")
        self.angular_stage_panel.grid(
            row=10, column=0, columnspan=2, sticky="ew", pady=(2, 0)
        )
        self.angular_stage_panel.columnconfigure(1, weight=1)
        ttk.Label(
            self.angular_stage_panel,
            textvariable=self.phi_live_text,
            style="Muted.TLabel",
            justify="left",
        ).grid(row=1, column=0, columnspan=3, sticky="ew", padx=10, pady=(4, 7))

        ttk.Label(
            self.angular_stage_panel, text="Calibration", style="Muted.TLabel"
        ).grid(row=2, column=0, sticky="w", padx=(10, 8), pady=3)
        self.phi_calibration_entry = ttk.Entry(
            self.angular_stage_panel,
            textvariable=self.phi_calibration_path,
            width=18,
        )
        self.phi_calibration_entry.grid(row=2, column=1, sticky="ew", pady=3)
        self.phi_calibration_button = ttk.Button(
            self.angular_stage_panel,
            text="Browse",
            command=self._choose_phi_calibration,
        )
        self.phi_calibration_button.grid(row=2, column=2, sticky="e", padx=(6, 0))

        self.phi_auto_calibration_button = ttk.Button(
            self.angular_stage_panel,
            text="Build from 360° scan…",
            command=self._build_auto_phi_calibration,
        )
        self.phi_auto_calibration_button.grid(
            row=3,
            column=0,
            columnspan=3,
            sticky="ew",
            padx=(10, 0),
            pady=(3, 5),
        )

        ttk.Label(
            self.angular_stage_panel, text="Move steps", style="Muted.TLabel"
        ).grid(row=4, column=0, sticky="w", padx=(10, 8), pady=3)
        self.stage_step_entry = ttk.Entry(
            self.angular_stage_panel, textvariable=self.stage_step_count, width=10
        )
        self.stage_step_entry.grid(row=4, column=1, sticky="ew", pady=3)
        ttk.Label(
            self.angular_stage_panel, text="Delay (ms)", style="Muted.TLabel"
        ).grid(row=5, column=0, sticky="w", padx=(10, 8), pady=3)
        self.stage_delay_entry = ttk.Entry(
            self.angular_stage_panel,
            textvariable=self.stage_step_delay_ms,
            width=10,
        )
        self.stage_delay_entry.grid(row=5, column=1, sticky="ew", pady=3)
        ttk.Label(
            self.angular_stage_panel, text="Settle (s)", style="Muted.TLabel"
        ).grid(row=6, column=0, sticky="w", padx=(10, 8), pady=3)
        self.stage_settle_entry = ttk.Entry(
            self.angular_stage_panel, textvariable=self.stage_settle_s, width=10
        )
        self.stage_settle_entry.grid(row=6, column=1, sticky="ew", pady=3)

        move_row = ttk.Frame(self.angular_stage_panel, style="Card.TFrame")
        move_row.grid(row=7, column=0, columnspan=3, sticky="ew", pady=(7, 3))
        move_row.columnconfigure((0, 1), weight=1)
        self.stage_reverse_button = ttk.Button(
            move_row, text="Move −", command=lambda: self._start_stage_action("reverse")
        )
        self.stage_reverse_button.grid(row=0, column=0, sticky="ew", padx=(0, 3))
        self.stage_forward_button = ttk.Button(
            move_row, text="Move +", command=lambda: self._start_stage_action("forward")
        )
        self.stage_forward_button.grid(row=0, column=1, sticky="ew", padx=(3, 0))

        action_row = ttk.Frame(self.angular_stage_panel, style="Card.TFrame")
        action_row.grid(row=8, column=0, columnspan=3, sticky="ew", pady=(3, 4))
        action_row.columnconfigure((0, 1, 2), weight=1)
        self.stage_read_button = ttk.Button(
            action_row, text="Read phi", command=lambda: self._start_stage_action("read")
        )
        self.stage_read_button.grid(row=0, column=0, sticky="ew", padx=(0, 2))
        self.stage_zero_button = ttk.Button(
            action_row, text="Set zero", command=lambda: self._start_stage_action("zero")
        )
        self.stage_zero_button.grid(row=0, column=1, sticky="ew", padx=2)
        self.stage_release_button = ttk.Button(
            action_row, text="Release", command=lambda: self._start_stage_action("release")
        )
        self.stage_release_button.grid(row=0, column=2, sticky="ew", padx=(2, 0))

        self._calibration_widgets = (
            self.phi_calibration_entry,
            self.phi_calibration_button,
            self.phi_auto_calibration_button,
        )
        self._stage_widgets = (
            self.stage_step_entry,
            self.stage_delay_entry,
            self.stage_settle_entry,
            self.stage_reverse_button,
            self.stage_forward_button,
            self.stage_read_button,
            self.stage_zero_button,
            self.stage_release_button,
        )
        self.angular_stage_panel.grid_remove()

    def _toggle_angular_stage_panel(self) -> None:
        self.angular_stage_panel_open = not self.angular_stage_panel_open
        if self.angular_stage_panel_open:
            self.angular_stage_panel.grid()
            self.angular_stage_button.configure(text="▾  Angular stage")
        else:
            self.angular_stage_panel.grid_remove()
            self.angular_stage_button.configure(text="▸  Angular stage")

    def _choose_phi_calibration(self) -> None:
        selected = filedialog.askopenfilename(
            title="Select phi calibration CSV",
            filetypes=(("CSV files", "*.csv"), ("All files", "*.*")),
        )
        if not selected:
            return
        self.phi_calibration_path.set(selected)
        self._save_frontend_state()
        if self.hardware_controller is not None and self._connected:
            try:
                details = self.hardware_controller.load_phi_calibration(selected)
            except Exception as exc:
                messagebox.showerror("Invalid phi calibration", str(exc))
                self._log(f"Phi calibration rejected: {exc}")
            else:
                self._log(
                    f"Phi calibration loaded: {details['points']} points from "
                    f"{details['phi_min_deg']:g}° to {details['phi_max_deg']:g}°."
                )

    def _build_auto_phi_calibration(self) -> None:
        selected = filedialog.askopenfilename(
            title="Select completed 360° AS5600 scan",
            filetypes=(("CSV files", "*.csv"), ("All files", "*.*")),
        )
        if not selected:
            return
        destination = USER_CONFIG_DIRECTORY / "phi_calibration_auto.csv"
        try:
            result = build_phi_calibration(selected, destination)
            if self.hardware_controller is not None and self._connected:
                self.hardware_controller.load_phi_calibration(result.calibration_path)
        except (PhiCalibrationBuildError, OSError, ValueError) as exc:
            messagebox.showerror("Automatic phi calibration failed", str(exc))
            self._log(f"Automatic phi calibration failed: {exc}")
            return
        except Exception as exc:
            messagebox.showerror("Phi calibration could not be loaded", str(exc))
            self._log(f"Automatic phi calibration load failed: {exc}")
            return

        self.phi_calibration_path.set(str(result.calibration_path))
        self._save_frontend_state()
        summary = (
            f"Created {result.calibration_rows}-point phi calibration with a "
            f"{result.harmonic_order}-harmonic field model.\n\n"
            f"Sensor-angle RMS error: {result.angle_rmse_deg:.3f}°\n"
            f"Magnitude RMS error: {result.magnitude_rmse:.3f}\n\n"
            "The live estimator uses the motor position and previous reading to "
            "avoid jumps where the magnetic path crosses itself. Set zero at a "
            "known mechanical reference before angular measurements."
        )
        self._log(
            f"Automatic phi calibration created: {result.calibration_path} "
            f"(order {result.harmonic_order}, angle RMSE "
            f"{result.angle_rmse_deg:.3f}°, magnitude RMSE "
            f"{result.magnitude_rmse:.3f})."
        )
        messagebox.showinfo("Automatic phi calibration complete", summary)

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
            self.phi_live_text.set("phi: not connected")
            self.rotation_stage_feedback.set("Stage offline · hardware disconnected")
            self._set_controls("offline")
            self.latest_signal.set("—")
            self._log("V4 hardware disconnected in the safe zero/output-off state.")
            return

        controller: MokeHardwareControllerV4 | None = None
        try:
            pico_address = self.pico_port.get().strip()
            controller = self.HARDWARE_CONTROLLER_CLASS.from_resources(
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
            calibration_path = self.phi_calibration_path.get().strip()
            if calibration_path:
                controller.load_phi_calibration(calibration_path)
            phi = controller.read_phi()
        except Exception as exc:
            if controller is not None:
                try:
                    controller.disconnect()
                except Exception:
                    pass
            messagebox.showerror("Hardware connection failed", str(exc))
            self._log(f"V4 hardware connection failed: {exc}")
            return
        self.hardware_controller = controller
        self._connected = True
        self._show_phi(phi)
        self.rotation_stage_feedback.set(
            f"Stage ready · phi "
            f"{(phi.calibrated_phi_deg if phi.calibrated_phi_deg is not None else phi.sensor_relative_phi_deg):+.3f}° "
            f"· mag {phi.magnitude}"
        )
        self._set_controls("ready")
        self._log(
            f"V4 hardware connected passively: {status['power_supply']}. "
            "AS5600 angle and magnitude are live; no motor or PWS4305 output "
            "command was sent."
        )

    @staticmethod
    def _format_phi(reading: PhiReading) -> str:
        calibrated = (
            f"cal phi {reading.calibrated_phi_deg:.3f}°"
            if reading.calibrated_phi_deg is not None
            else "cal phi: uncalibrated"
        )
        agc = "—" if reading.agc is None else str(reading.agc)
        return (
            f"raw {reading.raw_angle_deg:.3f}° · mag {reading.magnitude} · AGC {agc}\n"
            f"sensor Δphi {reading.sensor_relative_phi_deg:+.3f}° · "
            f"nominal {reading.nominal_commanded_phi_deg:+.3f}°\n{calibrated}"
        )

    def _show_phi(self, reading: PhiReading) -> None:
        self.phi_live_text.set(self._format_phi(reading))
        displayed = (
            reading.calibrated_phi_deg
            if reading.calibrated_phi_deg is not None
            else reading.sensor_relative_phi_deg
        )
        suffix = "calibrated" if reading.calibrated_phi_deg is not None else "sensor Δ"
        self.current_angle_status.set(f"phi: {displayed:.3f}° ({suffix})")

    def _poll_live_phi(self) -> None:
        controller = self.hardware_controller
        if (
            self._connected
            and self._using_hardware()
            and not self._hardware_run_active
            and not self._stage_busy
            and controller is not None
        ):
            try:
                self._show_phi(controller.read_phi())
                self._phi_live_error = None
            except Exception as exc:
                error = str(exc)
                self.phi_live_text.set("phi read unavailable")
                if error != self._phi_live_error:
                    self._log(f"Live phi read failed: {error}")
                    self._phi_live_error = error
        self.after(self.PHI_LIVE_INTERVAL_MS, self._poll_live_phi)

    def _start_stage_action(self, action: str) -> None:
        controller = self.hardware_controller
        if not self._connected or controller is None:
            messagebox.showinfo("Connect first", "Connect V4 hardware first.")
            return
        if self._stage_busy or self._hardware_run_active:
            return
        try:
            step_count = int(self.stage_step_count.get())
            step_delay_ms = float(self.stage_step_delay_ms.get())
            settle_s = float(self.stage_settle_s.get())
            if step_count <= 0:
                raise ValueError("Move steps must be a positive integer")
            if step_delay_ms <= 0 or settle_s < 0:
                raise ValueError("Delay must be positive and settle must be non-negative")
        except ValueError as exc:
            messagebox.showerror("Invalid angular-stage setting", str(exc))
            return
        self._stage_busy = True
        self._set_controls("running")
        if action == "quick_zero":
            self.rotation_stage_feedback.set(
                "Quick calibrating from current angle + magnitude…"
            )
        elif action in {"forward", "reverse"}:
            direction = "+" if action == "forward" else "−"
            self.rotation_stage_feedback.set(
                f"Moving {direction}{step_count} steps · output verified off…"
            )

        def worker() -> None:
            try:
                if action == "forward":
                    result = controller.move_stage_steps(
                        step_count,
                        step_delay_ms=step_delay_ms,
                        settle_s=settle_s,
                    )
                elif action == "reverse":
                    result = controller.move_stage_steps(
                        -step_count,
                        step_delay_ms=step_delay_ms,
                        settle_s=settle_s,
                    )
                elif action == "zero":
                    result = controller.set_phi_zero()
                elif action == "quick_zero":
                    result = controller.quick_calibrate_phi_zero()
                elif action == "release":
                    controller.release_stage()
                    result = controller.read_phi()
                else:
                    result = controller.read_phi()
            except Exception as exc:
                self._stage_events.put(("error", str(exc)))
            else:
                self._stage_events.put(("complete", (action, result)))

        threading.Thread(target=worker, daemon=True).start()

    def _poll_stage_events(self) -> None:
        try:
            while True:
                event, payload = self._stage_events.get_nowait()
                self._stage_busy = False
                self._set_controls("ready" if self._connected else "offline")
                if event == "error":
                    self.rotation_stage_feedback.set(f"Stage command failed · {payload}")
                    self._log(f"Angular-stage command failed: {payload}")
                    messagebox.showerror("Angular-stage command failed", str(payload))
                else:
                    action, reading = payload
                    self._show_phi(reading)
                    if action == "quick_zero":
                        self.rotation_stage_feedback.set(
                            f"Quick calibration complete · phi 0.000° · "
                            f"raw {reading.raw_angle_deg:.3f}° · mag {reading.magnitude}"
                        )
                    else:
                        displayed = (
                            reading.calibrated_phi_deg
                            if reading.calibrated_phi_deg is not None
                            else reading.sensor_relative_phi_deg
                        )
                        self.rotation_stage_feedback.set(
                            f"Stage ready · phi {displayed:+.3f}° · "
                            f"raw {reading.raw_angle_deg:.3f}° · mag {reading.magnitude}"
                        )
                    self._log(
                        f"Angular-stage {action}: steps={reading.commanded_steps}, "
                        f"raw={reading.raw_angle_deg:.3f}°, "
                        f"magnitude={reading.magnitude}."
                    )
        except Empty:
            pass
        self.after(self.POLL_MS, self._poll_stage_events)

    def _set_controls(self, state: str) -> None:
        super()._set_controls(state)
        if not hasattr(self, "_stage_widgets"):
            return
        calibration_enabled = (
            self._using_hardware()
            and state not in {"running", "emergency"}
            and not self._stage_busy
        )
        for widget in self._calibration_widgets:
            widget.configure(state="normal" if calibration_enabled else "disabled")
        stage_enabled = (
            self._using_hardware()
            and self._connected
            and state == "ready"
            and not self._stage_busy
        )
        for widget in self._stage_widgets:
            widget.configure(state="normal" if stage_enabled else "disabled")
        if self._using_hardware() and self._connected and state != "emergency":
            self.status_labels["Angle encoder"].configure(
                text="●  Angle encoder", style="Online.TLabel"
            )


def run() -> None:
    root = tk.Tk()
    MokeFrontendV4(root)
    root.mainloop()


if __name__ == "__main__":
    run()

