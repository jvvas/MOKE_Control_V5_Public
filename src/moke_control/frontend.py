"""Tkinter frontend for the MOKE control system.

The first frontend milestone is intentionally simulation-only.  It exercises
the complete UI/event path without connecting to, configuring, or energising
laboratory hardware.  Hardware orchestration can be attached behind the same
queue-based boundary once the safe measurement sequence is confirmed.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import csv
import json
import math
import os
from bisect import bisect_right
from pathlib import Path
from queue import Empty, Queue
import random
import subprocess
import sys
import threading
import tkinter as tk
import tkinter.font as tkfont
from tkinter import filedialog, messagebox, ttk
from typing import Any, Callable

from .storage import (
    CsvMeasurementWriter,
    Hdf5DependencyError,
    Hdf5MeasurementWriter,
    MeasurementWriter,
)
from .processing_hook import ProcessingScriptError, validate_processing_script
from .sweep_profile import build_loop_current_profile


PROJECT_ROOT = Path(
    getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2])
)
if getattr(sys, "frozen", False):
    local_app_data = Path(
        os.environ.get(
            "LOCALAPPDATA",
            Path.home() / "AppData" / "Local",
        )
    )
    USER_DATA_ROOT = local_app_data / "Amity" / "MOKE Control"
    USER_CONFIG_DIRECTORY = USER_DATA_ROOT / "config"
    DEFAULT_SAVE_DIRECTORY = Path.home() / "Documents" / "MOKE Measurements"
else:
    USER_DATA_ROOT = PROJECT_ROOT
    USER_CONFIG_DIRECTORY = PROJECT_ROOT / "config"
    DEFAULT_SAVE_DIRECTORY = PROJECT_ROOT / "data" / "raw"
FRONTEND_STATE_PATH = USER_CONFIG_DIRECTORY / "frontend_state.json"
AMITY_LOGO_PATH = PROJECT_ROOT / "input" / "logo.png"
BACKGROUND_IMAGE_PATH = (
    PROJECT_ROOT / "input" / "ChatGPT Image 24 Nov 2026, 16_39_37.png"
)


@dataclass(frozen=True)
class ResponsiveLayout:
    """Window geometry and visual scale derived from the active display."""

    scale: float
    width: int
    height: int
    x: int
    y: int
    minimum_width: int
    minimum_height: int


def calculate_responsive_layout(
    screen_width: int,
    screen_height: int,
    *,
    design_width: int,
    design_height: int,
    minimum_design_width: int,
    minimum_design_height: int,
) -> ResponsiveLayout:
    """Fit a reference layout into the screen while preserving proportions."""

    screen_width = max(int(screen_width), 800)
    screen_height = max(int(screen_height), 600)
    available_width = max(760, int(screen_width * 0.96))
    available_height = max(540, int(screen_height * 0.92))
    scale = min(
        available_width / design_width,
        available_height / design_height,
    )
    scale = min(1.15, max(0.55, scale))
    width = min(available_width, max(760, round(design_width * scale)))
    height = min(available_height, max(540, round(design_height * scale)))
    minimum_width = min(width, max(720, round(minimum_design_width * scale)))
    minimum_height = min(height, max(520, round(minimum_design_height * scale)))
    x = max(0, (screen_width - width) // 2)
    y = max(0, min((screen_height - height) // 2, round(screen_height * 0.04)))
    return ResponsiveLayout(
        scale=scale,
        width=width,
        height=height,
        x=x,
        y=y,
        minimum_width=minimum_width,
        minimum_height=minimum_height,
    )


def safe_filename(value: str) -> str:
    """Return a portable filename component while retaining readable text."""

    cleaned = "".join(character if character.isalnum() or character in "-_" else "_" for character in value.strip())
    return cleaned.strip("_") or "sample"


def write_json_atomic(path: Path, document: dict[str, Any]) -> None:
    """Write a JSON document without exposing a partially-written target file."""

    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = path.with_suffix(path.suffix + ".tmp")
    with temporary_path.open("w", encoding="utf-8") as handle:
        json.dump(document, handle, indent=2, ensure_ascii=False, allow_nan=False)
        handle.write("\n")
    temporary_path.replace(path)


def load_frontend_state(path: Path = FRONTEND_STATE_PATH) -> dict[str, str]:
    try:
        with path.open("r", encoding="utf-8") as handle:
            state = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(state, dict):
        return {}
    return {str(key): str(value) for key, value in state.items() if isinstance(value, str)}


def _solve_least_squares(
    rows: list[list[float]],
    targets: list[float],
) -> list[float] | None:
    """Solve a small regularized least-squares system without NumPy."""

    if not rows or len(rows) != len(targets):
        return None
    size = len(rows[0])
    normal = [[0.0 for _ in range(size + 1)] for _ in range(size)]
    for row, target in zip(rows, targets):
        for column in range(size):
            normal[column][size] += row[column] * target
            for other in range(size):
                normal[column][other] += row[column] * row[other]
    for index in range(size):
        normal[index][index] += 1.0e-10

    for pivot_index in range(size):
        pivot_row = max(
            range(pivot_index, size),
            key=lambda row_index: abs(normal[row_index][pivot_index]),
        )
        if abs(normal[pivot_row][pivot_index]) < 1.0e-14:
            return None
        normal[pivot_index], normal[pivot_row] = (
            normal[pivot_row],
            normal[pivot_index],
        )
        pivot = normal[pivot_index][pivot_index]
        for column in range(pivot_index, size + 1):
            normal[pivot_index][column] /= pivot
        for row_index in range(size):
            if row_index == pivot_index:
                continue
            factor = normal[row_index][pivot_index]
            if factor == 0:
                continue
            for column in range(pivot_index, size + 1):
                normal[row_index][column] -= factor * normal[pivot_index][column]
    return [normal[index][size] for index in range(size)]


def _solve_linear_system(
    matrix: list[list[float]],
    targets: list[float],
) -> list[float] | None:
    """Solve a small dense linear system with partial pivoting."""

    size = len(matrix)
    if size == 0 or len(targets) != size:
        return None
    augmented = [list(row) + [targets[index]] for index, row in enumerate(matrix)]
    for pivot_index in range(size):
        pivot_row = max(
            range(pivot_index, size),
            key=lambda row_index: abs(augmented[row_index][pivot_index]),
        )
        if abs(augmented[pivot_row][pivot_index]) < 1.0e-14:
            return None
        augmented[pivot_index], augmented[pivot_row] = (
            augmented[pivot_row],
            augmented[pivot_index],
        )
        pivot = augmented[pivot_index][pivot_index]
        for column in range(pivot_index, size + 1):
            augmented[pivot_index][column] /= pivot
        for row_index in range(size):
            if row_index == pivot_index:
                continue
            factor = augmented[row_index][pivot_index]
            if factor == 0:
                continue
            for column in range(pivot_index, size + 1):
                augmented[row_index][column] -= factor * augmented[pivot_index][column]
    return [augmented[index][size] for index in range(size)]


def correct_drift_from_tails(
    currents: list[float],
    voltages: list[float],
    tail_fraction: float,
) -> list[float]:
    """Remove a smooth time baseline estimated from both saturation tails.

    A separate constant signal level is fitted for the negative and positive
    current tails. A smooth baseline is fitted through consecutive tail
    regions and linearly interpolated across the switching region. This keeps
    the magnetic saturation difference while removing common temporal drift.
    """

    if len(currents) != len(voltages) or len(currents) < 3:
        return list(voltages)
    x_min, x_max = min(currents), max(currents)
    span = x_max - x_min
    if span <= 0:
        return list(voltages)
    fraction = min(max(float(tail_fraction), 0.01), 0.40)
    left_limit = x_min + span * fraction
    right_limit = x_max - span * fraction

    groups: list[tuple[int, float, float]] = []
    active_side = 0
    indices: list[int] = []
    values: list[float] = []

    def finish_group() -> None:
        nonlocal indices, values
        if indices:
            groups.append(
                (
                    active_side,
                    sum(indices) / len(indices),
                    sum(values) / len(values),
                )
            )
        indices = []
        values = []

    for index, (current, voltage) in enumerate(zip(currents, voltages)):
        side = -1 if current <= left_limit else 1 if current >= right_limit else 0
        if side == 0:
            finish_group()
            active_side = 0
            continue
        if active_side not in (0, side):
            finish_group()
        active_side = side
        indices.append(index)
        values.append(voltage)
    finish_group()

    if len(groups) < 3 or {group[0] for group in groups} != {-1, 1}:
        return list(voltages)

    anchor_count = len(groups)
    parameter_count = anchor_count + 2
    rows: list[list[float]] = []
    targets: list[float] = []
    for anchor_index, (side, _position, mean_voltage) in enumerate(groups):
        row = [0.0] * parameter_count
        row[0 if side < 0 else 1] = 1.0
        row[anchor_index + 2] = 1.0
        rows.append(row)
        targets.append(mean_voltage)

    # Fix the arbitrary baseline origin at the first tail, then penalize
    # curvature so the inferred drift remains smooth between tail anchors.
    origin = [0.0] * parameter_count
    origin[2] = 10.0
    rows.append(origin)
    targets.append(0.0)
    smoothness_weight = math.sqrt(0.0001)
    for anchor_index in range(1, anchor_count - 1):
        row = [0.0] * parameter_count
        row[anchor_index + 1] = smoothness_weight
        row[anchor_index + 2] = -2.0 * smoothness_weight
        row[anchor_index + 3] = smoothness_weight
        rows.append(row)
        targets.append(0.0)

    solution = _solve_least_squares(rows, targets)
    if solution is None:
        return list(voltages)
    anchor_positions = [group[1] for group in groups]
    anchor_drift = solution[2:]

    corrected: list[float] = []
    for index, voltage in enumerate(voltages):
        right = bisect_right(anchor_positions, index)
        if right == 0:
            drift = anchor_drift[0]
        elif right >= anchor_count:
            drift = anchor_drift[-1]
        else:
            left = right - 1
            width = anchor_positions[right] - anchor_positions[left]
            ratio = 0.0 if width == 0 else (index - anchor_positions[left]) / width
            drift = anchor_drift[left] + ratio * (
                anchor_drift[right] - anchor_drift[left]
            )
        corrected.append(voltage - drift)
    return corrected


def _fit_smooth_drift(
    residuals: list[float],
    spacing: int,
    smoothness: float = 0.1,
) -> list[float]:
    """Fit a regularized piecewise-linear baseline to ordered residuals."""

    point_count = len(residuals)
    if point_count < 2:
        return [0.0] * point_count
    knot_positions = list(range(0, point_count, max(2, spacing)))
    if knot_positions[-1] != point_count - 1:
        knot_positions.append(point_count - 1)
    knot_count = len(knot_positions)
    normal = [[0.0] * knot_count for _ in range(knot_count)]
    targets = [0.0] * knot_count
    point_weights: list[tuple[int, int, float, float]] = []

    right_knot = 1
    for index, residual in enumerate(residuals):
        while (
            right_knot < knot_count - 1
            and index > knot_positions[right_knot]
        ):
            right_knot += 1
        left_knot = max(0, right_knot - 1)
        width = knot_positions[right_knot] - knot_positions[left_knot]
        right_weight = 0.0 if width == 0 else (
            index - knot_positions[left_knot]
        ) / width
        left_weight = 1.0 - right_weight
        point_weights.append(
            (left_knot, right_knot, left_weight, right_weight)
        )
        normal[left_knot][left_knot] += left_weight * left_weight
        normal[left_knot][right_knot] += left_weight * right_weight
        normal[right_knot][left_knot] += left_weight * right_weight
        normal[right_knot][right_knot] += right_weight * right_weight
        targets[left_knot] += left_weight * residual
        targets[right_knot] += right_weight * residual

    for index in range(1, knot_count - 1):
        coefficients = ((index - 1, 1.0), (index, -2.0), (index + 1, 1.0))
        for row, row_value in coefficients:
            for column, column_value in coefficients:
                normal[row][column] += smoothness * row_value * column_value
    normal[0][0] += 10_000.0
    for index in range(knot_count):
        normal[index][index] += 1.0e-10
    knots = _solve_linear_system(normal, targets)
    if knots is None:
        return [0.0] * point_count
    return [
        knots[left] * left_weight + knots[right] * right_weight
        for left, right, left_weight, right_weight in point_weights
    ]


def correct_drift_from_repeated_loops(
    currents: list[float],
    voltages: list[float],
    loops: list[int],
    points_per_loop: int,
    smoothing_percent: float,
) -> list[float]:
    """Separate a repeated loop template from a smooth acquisition baseline."""

    if not (
        len(currents) == len(voltages) == len(loops)
        and points_per_loop >= 3
    ):
        return list(voltages)
    loop_counts: dict[int, int] = {}
    point_positions: list[int] = []
    for loop in loops:
        position = loop_counts.get(loop, 0)
        point_positions.append(position)
        loop_counts[loop] = position + 1
    complete_loops = {
        loop for loop, count in loop_counts.items() if count >= points_per_loop
    }
    if len(complete_loops) < 2:
        return correct_drift_from_tails(
            currents,
            voltages,
            min(max(float(smoothing_percent) / 100.0, 0.02), 0.30),
        )

    # Tail correction provides a physically sensible starting point and avoids
    # the repeated template absorbing most of the drift on the first pass.
    initialized = correct_drift_from_tails(currents, voltages, 0.20)
    drift = [raw - corrected for raw, corrected in zip(voltages, initialized)]

    def update_template(current_drift: list[float]) -> list[float]:
        sums = [0.0] * points_per_loop
        counts = [0] * points_per_loop
        for raw, baseline, loop, position in zip(
            voltages, current_drift, loops, point_positions
        ):
            if loop in complete_loops and position < points_per_loop:
                sums[position] += raw - baseline
                counts[position] += 1
        return [
            sums[index] / counts[index] if counts[index] else 0.0
            for index in range(points_per_loop)
        ]

    template = update_template(drift)
    spacing = max(
        5,
        round(points_per_loop * min(max(smoothing_percent, 5.0), 30.0) / 100.0),
    )
    for _ in range(5):
        residuals = [
            raw - template[min(position, points_per_loop - 1)]
            for raw, position in zip(voltages, point_positions)
        ]
        drift = _fit_smooth_drift(residuals, spacing, smoothness=0.1)
        template = update_template(drift)
    return [raw - baseline for raw, baseline in zip(voltages, drift)]


@dataclass(frozen=True)
class SampleMetadata:
    name: str
    operator: str
    project: str = ""
    notes: str = ""


@dataclass(frozen=True)
class FieldCalibration:
    source_path: Path
    current_A: tuple[float, ...]
    field: tuple[float, ...]
    field_unit: str

    def convert(self, current_A: float) -> float | None:
        """Linearly interpolate field, supporting positive-only tables."""

        signed_current = float(current_A)
        positive_only = self.current_A[0] >= 0
        lookup_current = abs(signed_current) if positive_only else signed_current
        if lookup_current < self.current_A[0] or lookup_current > self.current_A[-1]:
            return None
        right = bisect_right(self.current_A, lookup_current)
        if right == 0:
            value = self.field[0]
        elif right >= len(self.current_A):
            value = self.field[-1]
        else:
            left = right - 1
            width = self.current_A[right] - self.current_A[left]
            ratio = 0.0 if width == 0 else (
                lookup_current - self.current_A[left]
            ) / width
            value = self.field[left] + ratio * (self.field[right] - self.field[left])
        return -abs(value) if positive_only and signed_current < 0 else value


def load_field_calibration(path: Path) -> FieldCalibration:
    """Load a two-column current-versus-field CSV calibration."""

    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        rows = [row for row in csv.reader(handle) if row and any(cell.strip() for cell in row)]
    if len(rows) < 2:
        raise ValueError("Calibration file must contain at least two data rows.")

    def numeric_pair(row: list[str]) -> tuple[float, float] | None:
        if len(row) < 2:
            return None
        try:
            return float(row[0]), float(row[1])
        except ValueError:
            return None

    first_pair = numeric_pair(rows[0])
    header = ["current_A", "field"] if first_pair is not None else rows.pop(0)
    current_header = header[0].strip().lower()
    field_header = header[1].strip().lower() if len(header) > 1 else "field"
    current_scale = 0.001 if "ma" in current_header and "a/m" not in current_header else 1.0
    if "mt" in field_header:
        field_unit = "mT"
    elif "oe" in field_header:
        field_unit = "Oe"
    elif "a/m" in field_header or "am-1" in field_header:
        field_unit = "A/m"
    elif "tesla" in field_header or field_header.endswith("(t)") or field_header.endswith("_t"):
        field_unit = "T"
    else:
        field_unit = "field units"

    pairs: list[tuple[float, float]] = []
    if first_pair is not None:
        pairs.append((first_pair[0] * current_scale, first_pair[1]))
    for row in rows:
        pair = numeric_pair(row)
        if pair is not None:
            pairs.append((pair[0] * current_scale, pair[1]))
    if len(pairs) < 2:
        raise ValueError("Calibration file needs at least two numeric current/field pairs.")
    pairs.sort(key=lambda pair: pair[0])
    currents = [pair[0] for pair in pairs]
    if any(math.isclose(left, right, abs_tol=1e-12) for left, right in zip(currents, currents[1:])):
        raise ValueError("Calibration current values must be unique.")
    return FieldCalibration(
        source_path=path.resolve(),
        current_A=tuple(currents),
        field=tuple(pair[1] for pair in pairs),
        field_unit=field_unit,
    )


@dataclass(frozen=True)
class CoercivityResult:
    lower_level_V: float
    upper_level_V: float
    midpoint_V: float
    descending_crossing: float
    ascending_crossing: float
    coercive_field: float


def calculate_coercivity(
    fields: list[float],
    signals: list[float],
    branches: list[str],
    loops: list[int],
    plateau_fraction: float = 0.12,
) -> CoercivityResult | None:
    """Estimate coercivity from saturation levels and branch crossings."""

    size = len(fields)
    if size < 6 or not (
        len(signals) == size == len(branches) == len(loops)
    ):
        return None
    x_min, x_max = min(fields), max(fields)
    span = x_max - x_min
    if not math.isfinite(span) or span <= 0:
        return None
    fraction = min(max(float(plateau_fraction), 0.05), 0.30)
    left_limit = x_min + fraction * span
    right_limit = x_max - fraction * span
    lower_tail = [
        signal for field, signal in zip(fields, signals) if field <= left_limit
    ]
    upper_tail = [
        signal for field, signal in zip(fields, signals) if field >= right_limit
    ]
    if not lower_tail or not upper_tail:
        return None
    lower_level = sum(lower_tail) / len(lower_tail)
    upper_level = sum(upper_tail) / len(upper_tail)
    if upper_level < lower_level:
        lower_level, upper_level = upper_level, lower_level
    midpoint = (lower_level + upper_level) / 2.0

    crossings: dict[str, list[float]] = {"ascending": [], "descending": []}
    for loop_number in sorted(set(loops)):
        for branch in crossings:
            branch_points = [
                (field, signal)
                for field, signal, point_branch, point_loop in zip(
                    fields, signals, branches, loops
                )
                if point_loop == loop_number and point_branch == branch
            ]
            candidates: list[float] = []
            for (x1, y1), (x2, y2) in zip(branch_points, branch_points[1:]):
                offset1 = y1 - midpoint
                offset2 = y2 - midpoint
                if offset1 == 0:
                    candidates.append(x1)
                elif offset1 * offset2 < 0 and not math.isclose(y1, y2):
                    candidates.append(x1 + (midpoint - y1) * (x2 - x1) / (y2 - y1))
            if candidates:
                crossings[branch].append(min(candidates, key=abs))

    if not crossings["ascending"] or not crossings["descending"]:
        return None
    ascending = sum(crossings["ascending"]) / len(crossings["ascending"])
    descending = sum(crossings["descending"]) / len(crossings["descending"])
    coercive_field = abs(ascending - descending) / 2.0
    return CoercivityResult(
        lower_level_V=lower_level,
        upper_level_V=upper_level,
        midpoint_V=midpoint,
        descending_crossing=descending,
        ascending_crossing=ascending,
        coercive_field=coercive_field,
    )


@dataclass(frozen=True)
class SweepPoint:
    loop: int
    point_in_loop: int
    branch: str
    current_A: float


@dataclass(frozen=True)
class SweepConfig:
    """Inputs for repeated, complete bipolar hysteresis loops."""

    maximum_current_A: float
    loops: int
    points_per_loop: int
    dwell_s: float
    starting_current_A: float | None = None
    minimum_current_A: float | None = None

    @property
    def effective_starting_current_A(self) -> float:
        return 0.0 if self.starting_current_A is None else self.starting_current_A

    @property
    def effective_minimum_current_A(self) -> float:
        return (
            -self.maximum_current_A
            if self.minimum_current_A is None
            else self.minimum_current_A
        )

    def validate(self) -> None:
        values = (
            self.maximum_current_A,
            self.effective_starting_current_A,
            self.effective_minimum_current_A,
            self.dwell_s,
        )
        if not all(math.isfinite(value) for value in values):
            raise ValueError("Sweep values must be finite numbers.")
        if self.maximum_current_A <= 0:
            raise ValueError("Maximum current must be greater than zero.")
        if self.effective_minimum_current_A >= self.maximum_current_A:
            raise ValueError("Minimum current must be below maximum current.")
        if not (
            self.effective_minimum_current_A
            <= self.effective_starting_current_A
            <= self.maximum_current_A
        ):
            raise ValueError(
                "Starting current must lie between minimum and maximum current."
            )
        if isinstance(self.loops, bool) or not isinstance(self.loops, int) or self.loops < 1:
            raise ValueError("Number of loops must be a positive integer.")
        if (
            isinstance(self.points_per_loop, bool)
            or not isinstance(self.points_per_loop, int)
            or self.points_per_loop < 4
        ):
            raise ValueError("Points per loop must be an integer of at least 4.")
        if self.dwell_s < 0:
            raise ValueError("Dwell time cannot be negative.")

    @property
    def total_points(self) -> int:
        self.validate()
        return self.loops * self.points_per_loop

    @property
    def sequence(self) -> tuple[SweepPoint, ...]:
        """Return exact point counts for start -> maximum -> minimum -> maximum."""

        self.validate()
        result: list[SweepPoint] = []
        for loop_index in range(1, self.loops + 1):
            profile = build_loop_current_profile(
                self.effective_starting_current_A,
                self.maximum_current_A,
                self.effective_minimum_current_A,
                self.points_per_loop,
            )
            for index, (branch, current_A) in enumerate(profile, start=1):
                result.append(
                    SweepPoint(
                        loop=loop_index,
                        point_in_loop=index,
                        branch=branch,
                        current_A=current_A,
                    )
                )
        return tuple(result)


def contiguous_plot_segments(
    x_values: list[float],
    y_values: list[float],
    branches: list[str],
    loops: list[int],
) -> list[list[tuple[float, float]]]:
    """Split acquired points whenever the sweep branch or loop changes.

    A branch name may recur later in the same loop. Keeping only contiguous
    points prevents the plot from drawing a false line across the intervening
    sweep leg or from the end of one loop to the beginning of the next.
    """

    if not (len(x_values) == len(y_values) == len(branches) == len(loops)):
        raise ValueError("Plot arrays must have matching lengths")
    segments: list[list[tuple[float, float]]] = []
    current: list[tuple[float, float]] = []
    previous_key: tuple[int, str] | None = None
    for x_value, y_value, branch, loop in zip(
        x_values,
        y_values,
        branches,
        loops,
    ):
        key = (loop, branch)
        if current and key != previous_key:
            segments.append(current)
            current = []
        current.append((x_value, y_value))
        previous_key = key
    if current:
        segments.append(current)
    return segments


class LivePlot(tk.Canvas):
    """Small dependency-free plot for current versus simulated lock-in X."""

    BG = "#ffffff"
    GRID = "#cfd9e6"
    TEXT = "#203552"
    TRACE = "#153d78"
    ASCENDING = TRACE
    DESCENDING = TRACE
    REFRESH_MS = 50

    def __init__(
        self,
        master: tk.Misc,
        coercivity_callback: Callable[[CoercivityResult | None], None] | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(master, background=self.BG, highlightthickness=0, **kwargs)
        self._x: list[float] = []
        self._y: list[float] = []
        self._branch: list[str] = []
        self._loop: list[int] = []
        self._drift_correction_enabled = False
        self._smoothing_percent = 10.0
        self._points_per_loop = 0
        self._x_axis_label = "Current setpoint (A)"
        self._y_axis_label = "Lock-in X (V)"
        self._coercivity_enabled = False
        self._coercivity_callback = coercivity_callback
        self._redraw_pending = False
        self.bind("<Configure>", lambda _event: self.redraw())

    def clear(self) -> None:
        self._x.clear()
        self._y.clear()
        self._branch.clear()
        self._loop.clear()
        self.redraw()

    def add_point(
        self,
        x_value: float,
        y_value: float,
        branch: str,
        loop: int,
    ) -> None:
        self._x.append(x_value)
        self._y.append(y_value)
        self._branch.append(branch)
        self._loop.append(loop)
        # Coalesce rapid updates into a predictable time-based refresh. This
        # remains responsive at low point rates without redrawing thousands of
        # accumulated points for every high-rate acquisition.
        if not self._redraw_pending:
            self._redraw_pending = True
            self.after(self.REFRESH_MS, self._run_scheduled_redraw)

    def _run_scheduled_redraw(self) -> None:
        self._redraw_pending = False
        self.redraw()

    def set_measurement_shape(self, points_per_loop: int) -> None:
        self._points_per_loop = int(points_per_loop)

    def set_x_axis_label(self, label: str) -> None:
        self._x_axis_label = label
        self.redraw()

    def set_y_axis_label(self, label: str) -> None:
        self._y_axis_label = label
        self.redraw()

    def set_drift_correction(
        self,
        enabled: bool,
        smoothing_percent: float,
    ) -> None:
        self._drift_correction_enabled = bool(enabled)
        self._smoothing_percent = float(smoothing_percent)
        self.redraw()

    def set_coercivity(self, enabled: bool) -> None:
        self._coercivity_enabled = bool(enabled)
        self.redraw()

    def redraw(self) -> None:
        self.delete("all")
        width = max(self.winfo_width(), 300)
        height = max(self.winfo_height(), 220)
        left, top, right, bottom = 72, 28, width - 24, height - 54

        self.create_rectangle(left, top, right, bottom, outline=self.GRID, width=1)
        for index in range(1, 5):
            x = left + (right - left) * index / 5
            y = top + (bottom - top) * index / 5
            self.create_line(x, top, x, bottom, fill=self.GRID)
            self.create_line(left, y, right, y, fill=self.GRID)

        self.create_text(
            (left + right) / 2,
            height - 18,
            text=self._x_axis_label,
            fill=self.TEXT,
        )
        self.create_text(
            18,
            (top + bottom) / 2,
            text=self._y_axis_label,
            fill=self.TEXT,
            angle=90,
        )

        if not self._x:
            if self._coercivity_callback is not None:
                self._coercivity_callback(None)
            self.create_text(
                (left + right) / 2,
                (top + bottom) / 2,
                text="Live data will appear here",
                fill="#8a98aa",
                font=("Arial", 15),
            )
            return

        plotted_y = (
            correct_drift_from_repeated_loops(
                self._x,
                self._y,
                self._loop,
                self._points_per_loop,
                self._smoothing_percent,
            )
            if self._drift_correction_enabled
            else self._y
        )
        coercivity_result = (
            calculate_coercivity(
                self._x,
                plotted_y,
                self._branch,
                self._loop,
            )
            if self._coercivity_enabled
            else None
        )
        if self._coercivity_callback is not None:
            self._coercivity_callback(coercivity_result)
        x_min, x_max = min(self._x), max(self._x)
        y_min, y_max = min(plotted_y), max(plotted_y)
        if math.isclose(x_min, x_max):
            x_min -= 0.5
            x_max += 0.5
        if math.isclose(y_min, y_max):
            margin = max(abs(y_min) * 0.1, 1e-6)
            y_min -= margin
            y_max += margin
        else:
            margin = (y_max - y_min) * 0.12
            y_min -= margin
            y_max += margin

        def px(value: float) -> float:
            return left + (value - x_min) / (x_max - x_min) * (right - left)

        def py(value: float) -> float:
            return bottom - (value - y_min) / (y_max - y_min) * (bottom - top)

        self.create_text(left, bottom + 17, text=f"{x_min:.3g}", fill=self.TEXT, anchor="w")
        self.create_text(right, bottom + 17, text=f"{x_max:.3g}", fill=self.TEXT, anchor="e")
        self.create_text(left - 8, top, text=f"{y_max:.3g}", fill=self.TEXT, anchor="e")
        self.create_text(left - 8, bottom, text=f"{y_min:.3g}", fill=self.TEXT, anchor="e")

        if coercivity_result is not None:
            for level, colour, dash in (
                (coercivity_result.upper_level_V, "#5d6b7c", (5, 3)),
                (coercivity_result.lower_level_V, "#5d6b7c", (5, 3)),
                (coercivity_result.midpoint_V, "#c23b3b", (3, 3)),
            ):
                self.create_line(
                    left,
                    py(level),
                    right,
                    py(level),
                    fill=colour,
                    width=2,
                    dash=dash,
                )

        for segment in contiguous_plot_segments(
            self._x,
            plotted_y,
            self._branch,
            self._loop,
        ):
            coordinates: list[float] = []
            for x_value, y_value in segment:
                coordinates.extend((px(x_value), py(y_value)))
            if len(coordinates) >= 4:
                self.create_line(
                    *coordinates,
                    fill=self.TRACE,
                    width=2,
                    smooth=True,
                )
            for index in range(0, len(coordinates), 2):
                x, y = coordinates[index], coordinates[index + 1]
                self.create_oval(
                    x - 1.5,
                    y - 1.5,
                    x + 1.5,
                    y + 1.5,
                    fill=self.TRACE,
                    outline="",
                )

        if coercivity_result is not None:
            for crossing in (
                coercivity_result.ascending_crossing,
                coercivity_result.descending_crossing,
            ):
                marker_x = px(crossing)
                marker_y = py(coercivity_result.midpoint_V)
                self.create_oval(
                    marker_x - 6,
                    marker_y - 6,
                    marker_x + 6,
                    marker_y + 6,
                    fill="#ffffff",
                    outline=self.TRACE,
                    width=3,
                )


class MokeFrontend(ttk.Frame):
    POLL_MS = 20
    # Deliberately severe drift profile used to develop and validate future
    # correction tools. Its baseline movement is larger than the simulated
    # MOKE signal, so raw loops become progressively obscured.
    SIMULATION_DRIFT_RATE_V_PER_S = 5.0e-5
    SIMULATION_DRIFT_AMPLITUDE_V = 1.5e-2
    SIMULATION_DRIFT_PERIOD_S = 240.0
    SIMULATION_RANDOM_WALK_STEP_V = 1.0e-4

    def __init__(self, master: tk.Tk) -> None:
        super().__init__(master, padding=12, style="App.TFrame")
        self.master = master
        self._events: Queue[tuple[str, Any]] = Queue()
        self._processing_events: Queue[tuple[str, str]] = Queue()
        self._abort = threading.Event()
        self._worker: threading.Thread | None = None
        self._connected = False
        self._measurement_path: Path | None = None
        self._measurement_writer: MeasurementWriter | None = None
        self._save_failed = False
        self.calibration: FieldCalibration | None = None
        self._configure_window()
        self._configure_styles()
        self._create_variables()
        self._build()
        self._set_controls("offline")
        self._log("Frontend ready — simulation mode; no hardware commands are enabled.")
        self.after(self.POLL_MS, self._poll_events)
        self.after(self.POLL_MS, self._poll_processing_events)

    def _configure_window(self) -> None:
        self.master.title("MOKE Control · Amity")
        self._apply_responsive_geometry(1400, 900, 1180, 800)
        self.master.configure(background="#edf4fb")
        self.master.protocol("WM_DELETE_WINDOW", self._on_close)

    def _apply_responsive_geometry(
        self,
        design_width: int,
        design_height: int,
        minimum_design_width: int,
        minimum_design_height: int,
    ) -> None:
        """Apply screen-aware geometry without discarding the OS DPI scale."""

        if not hasattr(self, "_native_tk_scaling"):
            try:
                self._native_tk_scaling = float(
                    self.master.tk.call("tk", "scaling")
                )
            except (tk.TclError, TypeError, ValueError):
                self._native_tk_scaling = 1.0
        layout = calculate_responsive_layout(
            self.master.winfo_screenwidth(),
            self.master.winfo_screenheight(),
            design_width=design_width,
            design_height=design_height,
            minimum_design_width=minimum_design_width,
            minimum_design_height=minimum_design_height,
        )
        self._responsive_layout = layout
        self._ui_scale = layout.scale
        try:
            self.master.tk.call(
                "tk",
                "scaling",
                self._native_tk_scaling * layout.scale,
            )
        except tk.TclError:
            pass
        self.master.geometry(
            f"{layout.width}x{layout.height}+{layout.x}+{layout.y}"
        )
        self.master.minsize(layout.minimum_width, layout.minimum_height)
        self.configure(padding=self._px(12))
        if sys.platform == "win32" and layout.scale < 0.86:
            self.master.after_idle(self._maximize_for_small_windows_display)

    def _maximize_for_small_windows_display(self) -> None:
        try:
            self.master.state("zoomed")
        except tk.TclError:
            pass

    def _px(self, value: int | float, minimum: int = 1) -> int:
        """Scale a pixel dimension using the current responsive layout."""

        return max(minimum, round(float(value) * getattr(self, "_ui_scale", 1.0)))

    def _configure_styles(self) -> None:
        style = ttk.Style(self.master)
        if "clam" in style.theme_names():
            style.theme_use("clam")
        for named_font in (
            "TkDefaultFont",
            "TkTextFont",
            "TkMenuFont",
            "TkHeadingFont",
            "TkCaptionFont",
            "TkSmallCaptionFont",
            "TkIconFont",
            "TkTooltipFont",
            "TkFixedFont",
        ):
            try:
                font = tkfont.nametofont(named_font)
                current_size = int(font.cget("size"))
                larger_size = current_size + 2 if current_size > 0 else current_size - 2
                font.configure(family="Arial", size=larger_size)
            except tk.TclError:
                pass
        style.configure("App.TFrame", background="#edf4fb")
        style.configure(
            "Card.TFrame",
            background="#ffffff",
            relief="flat",
            borderwidth=0,
        )
        self.master.option_add("*TCombobox*Listbox.background", "#ffffff")
        self.master.option_add("*TCombobox*Listbox.foreground", "#172033")
        self.master.option_add("*TCombobox*Listbox.selectBackground", "#dbeafe")
        self.master.option_add("*TCombobox*Listbox.selectForeground", "#172033")
        style.configure(
            "TLabel",
            background="#ffffff",
            foreground="#253244",
            font=("Arial", 12),
        )
        style.configure("Muted.TLabel", foreground="#68778a")
        style.configure(
            "Title.TLabel",
            background="#edf4fb",
            foreground="#102d55",
            font=("Arial Narrow", 46, "bold"),
        )
        style.configure("HeaderLogo.TLabel", background="#edf4fb")
        style.configure(
            "Subtitle.TLabel",
            background="#edf4fb",
            foreground="#405577",
            font=("Arial", 12),
        )
        style.configure(
            "CardTitle.TLabel",
            foreground="#102d55",
            font=("Arial", 13, "bold"),
        )
        style.configure("Online.TLabel", foreground="#087f5b", font=("Arial", 11, "bold"))
        style.configure("Offline.TLabel", foreground="#8a98aa", font=("Arial", 11, "bold"))
        style.configure(
            "Running.TLabel",
            background="#edf4fb",
            foreground="#087f5b",
            font=("Arial", 12, "bold"),
        )
        style.configure(
            "Idle.TLabel",
            background="#edf4fb",
            foreground="#405577",
            font=("Arial", 12, "bold"),
        )
        style.configure(
            "StateIdle.TLabel",
            background="#fff5d8",
            foreground="#203552",
            bordercolor="#efb300",
            borderwidth=1,
            relief="solid",
            padding=(14, 7),
            font=("Arial", 12, "bold"),
        )
        style.configure(
            "StateRunning.TLabel",
            background="#dff4e8",
            foreground="#087f5b",
            bordercolor="#72c49c",
            borderwidth=1,
            relief="solid",
            padding=(14, 7),
            font=("Arial", 12, "bold"),
        )
        style.configure(
            "TEntry",
            fieldbackground="#ffffff",
            foreground="#172033",
            bordercolor="#cbd5e1",
            insertcolor="#172033",
            padding=5,
        )
        style.configure(
            "TCombobox",
            fieldbackground="#ffffff",
            background="#ffffff",
            foreground="#172033",
            arrowcolor="#526174",
            bordercolor="#cbd5e1",
            padding=4,
        )
        style.map(
            "TCombobox",
            fieldbackground=[("readonly", "#ffffff")],
            foreground=[("readonly", "#172033")],
            selectbackground=[("readonly", "#ffffff")],
            selectforeground=[("readonly", "#172033")],
        )
        style.configure(
            "TButton",
            background="#e8edf4",
            foreground="#253244",
            padding=(10, 6),
            borderwidth=0,
        )
        style.map(
            "TButton",
            background=[("active", "#dce4ee"), ("disabled", "#edf1f5")],
            foreground=[("disabled", "#9aa6b5")],
        )
        style.configure(
            "Accent.TButton",
            background="#103c78",
            foreground="white",
            font=("Arial", 12, "bold"),
            bordercolor="#efb300",
            borderwidth=2,
        )
        style.map(
            "Accent.TButton",
            background=[("active", "#0a2e61"), ("disabled", "#a8bce9")],
            foreground=[("disabled", "#edf3ff")],
        )
        style.configure(
            "Danger.TButton",
            background="#fbe3e3",
            foreground="#b4232f",
            font=("Arial", 12, "bold"),
        )
        style.map(
            "Danger.TButton",
            background=[("active", "#f5cccc"), ("disabled", "#f6eded")],
            foreground=[("disabled", "#c99ba0")],
        )
        style.configure(
            "Horizontal.TProgressbar",
            troughcolor="#dfe6ef",
            background="#255f9f",
            bordercolor="#dfe6ef",
            lightcolor="#255f9f",
            darkcolor="#255f9f",
        )
        style.configure(
            "TCheckbutton",
            background="#ffffff",
            foreground="#203552",
            font=("Arial", 11, "bold"),
        )
        style.map(
            "TCheckbutton",
            background=[("active", "#ffffff")],
            foreground=[("disabled", "#9aa6b5")],
        )

    def _create_variables(self) -> None:
        saved_state = load_frontend_state()
        self.sample_name = tk.StringVar(value="Test sample")
        self.operator = tk.StringVar()
        self.project = tk.StringVar(value="MOKE upgrade")
        self.maximum_current = tk.StringVar(value="0.20")
        self.loop_count = tk.StringVar(value="5")
        self.points_per_loop = tk.StringVar(value="1001")
        self.dwell_time = tk.StringVar(value="0.20")
        self.advanced_sweep_enabled = tk.BooleanVar(
            value=saved_state.get("advanced_sweep_enabled", "false").lower()
            == "true"
        )
        self.starting_current = tk.StringVar(
            value=saved_state.get("starting_current_A", "0")
        )
        self.minimum_current = tk.StringVar(
            value=saved_state.get("minimum_current_A", "-0.20")
        )
        self.point_count = tk.StringVar(value="5,005 total points")
        self.run_state = tk.StringVar(value="IDLE")
        self.progress_text = tk.StringVar(value="0 / 0 points")
        self.latest_current = tk.StringVar(value="—")
        self.latest_signal = tk.StringVar(value="—")
        self.drift_correction_enabled = tk.BooleanVar(value=False)
        self.drift_smoothing_percent = tk.DoubleVar(value=10.0)
        self.drift_smoothing_label = tk.StringVar(value="10% smoothing")
        self.coercive_field_enabled = tk.BooleanVar(value=False)
        self.coercive_field_text = tk.StringVar(value="Hc: —")
        self.save_directory = tk.StringVar(
            value=saved_state.get("save_directory", str(DEFAULT_SAVE_DIRECTORY))
        )
        self.last_saved_file = tk.StringVar(
            value=saved_state.get("last_saved_file", "No data saved yet")
        )
        self.storage_format = tk.StringVar(
            value=saved_state.get("storage_format", "CSV for Excel (.csv)")
        )
        self.processing_script_path = tk.StringVar(
            value=saved_state.get("processing_script_path", "")
        )
        calibration_path = saved_state.get("calibration_path", "")
        if calibration_path:
            try:
                self.calibration = load_field_calibration(Path(calibration_path))
            except (OSError, ValueError):
                self.calibration = None
        self.calibration_status = tk.StringVar(value=self._calibration_status_text())
        for variable in (
            self.maximum_current,
            self.loop_count,
            self.points_per_loop,
            self.starting_current,
            self.minimum_current,
        ):
            variable.trace_add("write", self._update_point_count)

    def _build(self) -> None:
        self.pack(fill="both", expand=True)
        self.columnconfigure(0, minsize=self._px(370))
        self.columnconfigure(1, weight=1)
        self.rowconfigure(1, weight=1)

        header = ttk.Frame(self, style="App.TFrame")
        self.header = header
        header.grid(
            row=0,
            column=0,
            columnspan=2,
            sticky="ew",
            pady=(0, self._px(8)),
        )
        header.configure(height=self._px(74))
        header.grid_propagate(False)
        header.rowconfigure((0, 1), weight=1)
        self.background_image: tk.PhotoImage | None = None
        if BACKGROUND_IMAGE_PATH.is_file():
            try:
                self.background_image = tk.PhotoImage(
                    file=str(BACKGROUND_IMAGE_PATH)
                )
                background = tk.Label(
                    header,
                    image=self.background_image,
                    borderwidth=0,
                    highlightthickness=0,
                    anchor="nw",
                )
                background.place(x=0, y=0, relwidth=1, relheight=1)
            except tk.TclError:
                self.background_image = None
        title_column = 0
        self.amity_logo: tk.PhotoImage | None = None
        if AMITY_LOGO_PATH.is_file():
            try:
                source_logo = tk.PhotoImage(file=str(AMITY_LOGO_PATH))
                self.amity_logo = source_logo.subsample(2, 2)
                ttk.Label(
                    header,
                    image=self.amity_logo,
                    style="HeaderLogo.TLabel",
                ).grid(
                    row=0,
                    column=0,
                    rowspan=2,
                    sticky="w",
                    padx=(0, self._px(18)),
                )
                title_column = 1
            except tk.TclError:
                self.amity_logo = None
        self.title_column = title_column
        header.columnconfigure(title_column, weight=1)
        if title_column == 1:
            # Balance the logo and status areas so the title is centred in the
            # complete header rather than only in the remaining middle space.
            header.columnconfigure(0, minsize=self._px(235))
            header.columnconfigure(2, minsize=self._px(235))
        self.title_label = ttk.Label(
            header, text="MOKE CONTROL", style="Title.TLabel"
        )
        self.title_label.grid(
            row=0,
            column=title_column,
            rowspan=2,
        )
        self.run_state_label = ttk.Label(
            header,
            textvariable=self.run_state,
            style="StateIdle.TLabel",
        )
        self.run_state_label.grid(
            row=0, column=title_column + 1, rowspan=2, sticky="e"
        )

        sidebar_host = ttk.Frame(self, style="App.TFrame")
        sidebar_host.grid(
            row=1,
            column=0,
            sticky="nsew",
            padx=(0, self._px(14)),
        )
        sidebar_host.columnconfigure(0, weight=1)
        sidebar_host.rowconfigure(0, weight=1)
        self.sidebar_canvas = tk.Canvas(
            sidebar_host,
            background="#edf4fb",
            highlightthickness=0,
            borderwidth=0,
            width=self._px(356),
        )
        self.sidebar_canvas.grid(row=0, column=0, sticky="nsew")
        self.sidebar_scrollbar = ttk.Scrollbar(
            sidebar_host,
            orient="vertical",
            command=self.sidebar_canvas.yview,
        )
        self.sidebar_scrollbar.grid(row=0, column=1, sticky="ns")
        self.sidebar_canvas.configure(yscrollcommand=self.sidebar_scrollbar.set)
        sidebar = ttk.Frame(self.sidebar_canvas, style="App.TFrame")
        self._sidebar_window = self.sidebar_canvas.create_window(
            (0, 0),
            window=sidebar,
            anchor="nw",
        )
        sidebar.bind("<Configure>", self._sync_sidebar_scroll_region)
        self.sidebar_canvas.bind("<Configure>", self._size_sidebar_to_canvas)
        self.sidebar_canvas.bind("<Enter>", self._enable_sidebar_mousewheel)
        self.sidebar_canvas.bind("<Leave>", self._disable_sidebar_mousewheel)
        sidebar.columnconfigure(0, weight=1)
        self._build_sample_card(sidebar)
        self._build_sweep_card(sidebar)
        self._build_status_card(sidebar)
        self._build_storage_card(sidebar)

        main = ttk.Frame(self, style="App.TFrame")
        main.grid(row=1, column=1, sticky="nsew")
        main.columnconfigure(0, weight=1)
        main.rowconfigure(1, weight=1)
        self._build_metrics(main)
        self._build_plot(main)
        self._build_run_panel(main)

    def _sync_sidebar_scroll_region(self, _event: tk.Event[Any]) -> None:
        self.sidebar_canvas.configure(scrollregion=self.sidebar_canvas.bbox("all"))

    def _size_sidebar_to_canvas(self, event: tk.Event[Any]) -> None:
        self.sidebar_canvas.itemconfigure(self._sidebar_window, width=event.width)

    def _enable_sidebar_mousewheel(self, _event: tk.Event[Any]) -> None:
        self.sidebar_canvas.bind_all("<MouseWheel>", self._scroll_sidebar)

    def _disable_sidebar_mousewheel(self, _event: tk.Event[Any]) -> None:
        self.sidebar_canvas.unbind_all("<MouseWheel>")

    def _scroll_sidebar(self, event: tk.Event[Any]) -> None:
        delta = int(getattr(event, "delta", 0))
        if delta:
            self.sidebar_canvas.yview_scroll(-1 if delta > 0 else 1, "units")

    def _card(
        self,
        parent: tk.Misc,
        row: int,
        title: str,
        pady: tuple[int, int] = (0, 6),
    ) -> ttk.Frame:
        card = ttk.Frame(
            parent,
            padding=(self._px(12), self._px(8)),
            style="Card.TFrame",
        )
        scaled_pady = (self._px(pady[0], 0), self._px(pady[1], 0))
        card.grid(row=row, column=0, sticky="ew", pady=scaled_pady)
        card.columnconfigure(1, weight=1)
        title_bar = ttk.Frame(card, style="Card.TFrame")
        title_bar.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 5))
        tk.Frame(
            title_bar,
            width=self._px(4),
            height=self._px(40),
            background="#efb300",
        ).pack(
            side="left", padx=(0, self._px(10))
        )
        section_icons = {
            "Sample": "▱",
            "Sweep setup": "∿",
            "Instrument status": "⚙",
            "Data storage": "▭",
        }
        icon = section_icons.get(title)
        if icon:
            icon_size = 36 if title == "Sweep setup" else 30
            ttk.Label(
                title_bar,
                text=icon,
                style="CardTitle.TLabel",
                font=("Arial", icon_size, "bold"),
                anchor="center",
                width=2,
            ).pack(side="left", padx=(0, 10), anchor="center")
        ttk.Label(title_bar, text=title, style="CardTitle.TLabel").pack(
            side="left", anchor="center"
        )
        return card

    def _labeled_entry(self, parent: ttk.Frame, row: int, label: str, variable: tk.StringVar) -> ttk.Entry:
        ttk.Label(parent, text=label, style="Muted.TLabel").grid(
            row=row, column=0, sticky="w", pady=2, padx=(0, 9)
        )
        entry = ttk.Entry(parent, textvariable=variable, width=18)
        entry.grid(row=row, column=1, sticky="ew", pady=2)
        return entry

    def _build_sample_card(self, parent: ttk.Frame) -> None:
        card = self._card(parent, 0, "Sample")
        self._labeled_entry(card, 1, "Name", self.sample_name)
        self._labeled_entry(card, 2, "Operator", self.operator)
        self._labeled_entry(card, 3, "Project", self.project)

    def _build_sweep_card(self, parent: ttk.Frame) -> None:
        card = self._card(parent, 1, "Sweep setup")
        self._labeled_entry(card, 1, "Maximum current (A)", self.maximum_current)
        self._labeled_entry(card, 2, "Loops", self.loop_count)
        self._labeled_entry(card, 3, "Points per loop", self.points_per_loop)
        self._labeled_entry(card, 4, "Dwell (s)", self.dwell_time)
        self.advanced_sweep_toggle = ttk.Checkbutton(
            card,
            text="Advanced current range",
            variable=self.advanced_sweep_enabled,
            command=self._toggle_advanced_sweep,
        )
        self.advanced_sweep_toggle.grid(
            row=5,
            column=0,
            columnspan=2,
            sticky="w",
            pady=(5, 2),
        )
        self._sweep_advanced_frame = ttk.Frame(card, style="Card.TFrame")
        self._sweep_advanced_frame.grid(
            row=6,
            column=0,
            columnspan=2,
            sticky="ew",
        )
        self._sweep_advanced_frame.columnconfigure(1, weight=1)
        self._labeled_entry(
            self._sweep_advanced_frame,
            0,
            "Starting current (A)",
            self.starting_current,
        )
        self._labeled_entry(
            self._sweep_advanced_frame,
            1,
            "Minimum current (A)",
            self.minimum_current,
        )
        ttk.Label(card, textvariable=self.point_count, style="Muted.TLabel").grid(
            row=7, column=1, sticky="e", pady=(2, 0)
        )
        self.calibration_button = ttk.Button(
            card,
            text="Calibration…",
            command=self._select_calibration_file,
        )
        self.calibration_button.grid(row=8, column=0, sticky="w", pady=(5, 0))
        ttk.Label(
            card,
            textvariable=self.calibration_status,
            style="Muted.TLabel",
            anchor="e",
            wraplength=185,
        ).grid(row=8, column=1, sticky="e", pady=(5, 0))
        self._toggle_advanced_sweep(save=False)

    def _toggle_advanced_sweep(self, *, save: bool = True) -> None:
        if self.advanced_sweep_enabled.get():
            self._sweep_advanced_frame.grid()
        else:
            self._sweep_advanced_frame.grid_remove()
        self._update_point_count()
        if save and hasattr(self, "log_text"):
            self._save_frontend_state()

    def _build_status_card(self, parent: ttk.Frame) -> None:
        card = self._card(parent, 2, "Instrument status")
        self.status_labels: dict[str, ttk.Label] = {}
        for row, name in enumerate(("Power supply", "Lock-in", "Pico / relay", "Angle encoder"), start=1):
            ttk.Label(card, text=name).grid(row=row, column=0, sticky="w", pady=2)
            label = ttk.Label(card, text="●  OFFLINE", style="Offline.TLabel")
            label.grid(row=row, column=1, sticky="e", pady=2)
            self.status_labels[name] = label

    def _build_storage_card(self, parent: ttk.Frame) -> None:
        card = self._card(parent, 3, "Data storage", pady=(0, 0))
        card.columnconfigure(0, weight=1)
        card.columnconfigure(1, weight=0)
        ttk.Label(card, text="Format", style="Muted.TLabel").grid(
            row=1, column=0, columnspan=2, sticky="w", pady=(0, 3)
        )
        format_box = ttk.Combobox(
            card,
            textvariable=self.storage_format,
            values=("HDF5 (.h5)", "CSV for Excel (.csv)"),
            state="readonly",
        )
        format_box.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(0, 5))
        format_box.bind("<<ComboboxSelected>>", lambda _event: self._save_frontend_state())
        ttk.Label(card, text="Folder", style="Muted.TLabel").grid(
            row=3, column=0, columnspan=2, sticky="w", pady=(0, 3)
        )
        entry = ttk.Entry(card, textvariable=self.save_directory)
        entry.grid(row=4, column=0, sticky="ew", padx=(0, 7))
        ttk.Button(card, text="Browse…", command=self._browse_save_directory).grid(row=4, column=1)
        ttk.Label(card, text="Processing script (optional)", style="Muted.TLabel").grid(
            row=5, column=0, columnspan=2, sticky="w", pady=(6, 3)
        )
        processing_row = ttk.Frame(card, style="Card.TFrame")
        processing_row.grid(row=6, column=0, columnspan=2, sticky="ew")
        processing_row.columnconfigure(0, weight=1)
        self.processing_script_entry = ttk.Entry(
            processing_row,
            textvariable=self.processing_script_path,
            state="readonly",
        )
        self.processing_script_entry.grid(row=0, column=0, sticky="ew", padx=(0, 5))
        self.processing_script_button = ttk.Button(
            processing_row,
            text="Browse…",
            command=self._select_processing_script,
        )
        self.processing_script_button.grid(row=0, column=1, padx=(0, 5))
        self.processing_script_clear_button = ttk.Button(
            processing_row,
            text="Clear",
            command=self._clear_processing_script,
        )
        self.processing_script_clear_button.grid(row=0, column=2)
        ttk.Label(
            card,
            text="Runs process_measurement(data_path) after a successful save.",
            style="Muted.TLabel",
            wraplength=280,
        ).grid(row=7, column=0, columnspan=2, sticky="w", pady=(3, 0))
        ttk.Label(card, text="Last saved file", style="Muted.TLabel").grid(
            row=8, column=0, columnspan=2, sticky="w", pady=(6, 1)
        )
        ttk.Label(
            card,
            textvariable=self.last_saved_file,
            style="Muted.TLabel",
            wraplength=250,
        ).grid(row=9, column=0, columnspan=2, sticky="w")

    def _build_metrics(self, parent: ttk.Frame) -> None:
        metrics = ttk.Frame(parent, style="App.TFrame")
        metrics.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        metrics.columnconfigure((0, 1, 2), weight=1)
        self._metric(metrics, 0, "◎", "CURRENT SETPOINT", self.latest_current)
        self._metric(metrics, 1, "∿", "LOCK-IN X", self.latest_signal)
        self._metric(metrics, 2, "▱", "MODE", tk.StringVar(value="Hysteresis"))

    def _metric(
        self,
        parent: ttk.Frame,
        column: int,
        icon: str,
        label: str,
        variable: tk.StringVar,
    ) -> None:
        card = ttk.Frame(parent, style="Card.TFrame", padding=(14, 11))
        card.grid(row=0, column=column, sticky="ew", padx=(0 if column == 0 else 6, 0 if column == 2 else 6))
        tk.Frame(card, width=4, height=70, background="#efb300").pack(
            side="left", padx=(0, 12)
        )
        icon_size = 38 if label == "LOCK-IN X" else 31
        ttk.Label(
            card,
            text=icon,
            style="CardTitle.TLabel",
            font=("Arial", icon_size, "bold"),
            anchor="center",
            width=2,
        ).pack(
            side="left",
            padx=(0, 12),
            anchor="center",
        )
        content = ttk.Frame(card, style="Card.TFrame")
        content.pack(side="left", fill="both", expand=True)
        ttk.Label(content, text=label, style="Muted.TLabel").pack(anchor="w")
        ttk.Label(content, textvariable=variable, style="CardTitle.TLabel").pack(
            anchor="w", pady=(4, 0)
        )

    def _build_plot(self, parent: ttk.Frame) -> None:
        card = ttk.Frame(parent, style="Card.TFrame", padding=12)
        card.grid(row=1, column=0, sticky="nsew")
        card.columnconfigure(0, weight=1)
        card.rowconfigure(1, weight=1)
        plot_header = ttk.Frame(card, style="Card.TFrame")
        plot_header.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        tk.Frame(plot_header, width=4, height=40, background="#efb300").pack(
            side="left", padx=(0, 10)
        )
        ttk.Label(
            plot_header,
            text="⌁",
            style="CardTitle.TLabel",
            font=("Arial", 31, "bold"),
            anchor="center",
            width=2,
        ).pack(side="left", padx=(0, 10), anchor="center")
        ttk.Label(plot_header, text="Live signal", style="CardTitle.TLabel").pack(
            side="left", anchor="center"
        )
        correction_controls = ttk.Frame(plot_header, style="Card.TFrame")
        correction_controls.pack(side="right", anchor="center")
        ttk.Checkbutton(
            correction_controls,
            text="Drift correction",
            variable=self.drift_correction_enabled,
            command=self._on_drift_correction_changed,
        ).grid(row=0, column=0, sticky="w", padx=(0, 10))
        ttk.Scale(
            correction_controls,
            from_=5,
            to=30,
            variable=self.drift_smoothing_percent,
            command=self._on_drift_smoothing_changed,
            length=150,
        ).grid(row=0, column=1, sticky="ew", padx=(0, 8))
        ttk.Label(
            correction_controls,
            textvariable=self.drift_smoothing_label,
            style="Muted.TLabel",
            width=12,
        ).grid(row=0, column=2, sticky="w")
        ttk.Checkbutton(
            correction_controls,
            text="Coercive field",
            variable=self.coercive_field_enabled,
            command=self._on_coercive_field_changed,
        ).grid(row=1, column=0, sticky="w", padx=(0, 10), pady=(5, 0))
        ttk.Entry(
            correction_controls,
            textvariable=self.coercive_field_text,
            state="readonly",
            width=29,
        ).grid(row=1, column=1, columnspan=2, sticky="ew", padx=(0, 0), pady=(5, 0))
        self.plot = LivePlot(
            card,
            coercivity_callback=self._update_coercivity_display,
        )
        self.plot.grid(row=1, column=0, sticky="nsew")
        if self.calibration is not None:
            self.plot.set_x_axis_label(
                f"Magnetic field ({self.calibration.field_unit})"
            )

    def _build_run_panel(self, parent: ttk.Frame) -> None:
        panel = ttk.Frame(parent, style="App.TFrame")
        panel.grid(row=2, column=0, sticky="ew", pady=(12, 0))
        panel.columnconfigure(0, weight=1)

        progress_area = ttk.Frame(panel, style="App.TFrame")
        progress_area.grid(row=0, column=0, sticky="ew", padx=(0, 12))
        progress_area.columnconfigure(0, weight=1)
        self.progress = ttk.Progressbar(progress_area, maximum=100)
        self.progress.grid(row=0, column=0, sticky="ew")
        ttk.Label(progress_area, textvariable=self.progress_text, style="Subtitle.TLabel").grid(row=1, column=0, sticky="w", pady=(5, 0))

        buttons = ttk.Frame(panel, style="App.TFrame")
        buttons.grid(row=0, column=1, sticky="e")
        self.connect_button = ttk.Button(buttons, text="Connect simulation", command=self._toggle_connection)
        self.connect_button.grid(row=0, column=0, padx=(0, 8))
        self.start_button = ttk.Button(buttons, text="Start sweep", style="Accent.TButton", command=self._start_sweep)
        self.start_button.grid(row=0, column=1, padx=(0, 8))
        self.abort_button = ttk.Button(buttons, text="Abort", style="Danger.TButton", command=self._abort_sweep)
        self.abort_button.grid(row=0, column=2)

        log_card = ttk.Frame(parent, style="Card.TFrame", padding=10)
        log_card.grid(row=3, column=0, sticky="ew", pady=(12, 0))
        log_card.columnconfigure(0, weight=1)
        log_header = ttk.Frame(log_card, style="Card.TFrame")
        log_header.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        tk.Frame(log_header, width=4, height=38, background="#efb300").pack(
            side="left", padx=(0, 10)
        )
        ttk.Label(log_header, text="Activity log", style="CardTitle.TLabel").pack(
            side="left"
        )
        self.log_text = tk.Text(
            log_card,
            height=5,
            background="#f8fafc",
            foreground="#3d4b5f",
            insertbackground="#172033",
            relief="flat",
            padx=8,
            pady=7,
            font=("Arial", 11),
            state="disabled",
        )
        self.log_text.grid(row=1, column=0, sticky="ew")

    def _read_config(self) -> SweepConfig:
        try:
            maximum_current_A = float(self.maximum_current.get())
            advanced = self.advanced_sweep_enabled.get()
            config = SweepConfig(
                maximum_current_A=maximum_current_A,
                loops=int(self.loop_count.get()),
                points_per_loop=int(self.points_per_loop.get()),
                dwell_s=float(self.dwell_time.get()),
                starting_current_A=(
                    float(self.starting_current.get()) if advanced else 0.0
                ),
                minimum_current_A=(
                    float(self.minimum_current.get())
                    if advanced
                    else -maximum_current_A
                ),
            )
        except ValueError as exc:
            raise ValueError("Sweep fields must contain valid numbers.") from exc
        config.validate()
        return config

    def _update_point_count(self, *_args: Any) -> None:
        try:
            count = self._read_config().total_points
            self.point_count.set(f"{count:,} total point{'s' if count != 1 else ''}")
        except ValueError:
            self.point_count.set("Check values")

    def _browse_save_directory(self) -> None:
        initial = Path(self.save_directory.get()).expanduser()
        if not initial.is_dir():
            initial = DEFAULT_SAVE_DIRECTORY
        selected = filedialog.askdirectory(
            parent=self.master,
            title="Choose measurement data folder",
            initialdir=str(initial),
            mustexist=False,
        )
        if selected:
            self.save_directory.set(selected)
            self._save_frontend_state()

    def _select_processing_script(self) -> None:
        current = self.processing_script_path.get().strip()
        initial_directory = (
            Path(current).expanduser().parent
            if current
            else PROJECT_ROOT / "input"
        )
        selected = filedialog.askopenfilename(
            parent=self.master,
            title="Choose measurement processing script",
            initialdir=str(initial_directory),
            filetypes=(("Python scripts", "*.py"), ("All files", "*.*")),
        )
        if not selected:
            return
        try:
            script_path = validate_processing_script(Path(selected))
        except ProcessingScriptError as exc:
            messagebox.showerror("Invalid processing script", str(exc))
            return
        self.processing_script_path.set(str(script_path))
        self._save_frontend_state()
        self._log(f"Processing script attached: {script_path.name}.")

    def _clear_processing_script(self) -> None:
        if self.processing_script_path.get().strip():
            self.processing_script_path.set("")
            self._save_frontend_state()
            self._log("Automatic processing script detached.")

    def _start_processing_script(self, data_path: Path | None) -> None:
        selected = self.processing_script_path.get().strip()
        if not selected or data_path is None:
            return
        try:
            script_path = validate_processing_script(Path(selected))
        except ProcessingScriptError as exc:
            self._processing_events.put(("error", str(exc)))
            return
        measurement_path = Path(data_path).resolve()
        self._log(
            f"Running {script_path.name} on {measurement_path.name} in the background."
        )

        def worker() -> None:
            completed = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "moke_control.processing_hook",
                    str(script_path),
                    str(measurement_path),
                ],
                cwd=str(PROJECT_ROOT),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            output = completed.stdout.strip()
            if completed.returncode == 0:
                self._processing_events.put(("complete", output))
            else:
                error = completed.stderr.strip() or output or (
                    f"Processing script exited with code {completed.returncode}."
                )
                self._processing_events.put(("error", error))

        threading.Thread(target=worker, daemon=True).start()

    def _poll_processing_events(self) -> None:
        try:
            while True:
                event, detail = self._processing_events.get_nowait()
                if event == "complete":
                    self._log(
                        "Processing script completed."
                        + (f" Result: {detail}" if detail else "")
                    )
                else:
                    self._log(f"Processing script failed: {detail}")
                    messagebox.showerror("Processing script failed", detail)
        except Empty:
            pass
        self.after(self.POLL_MS, self._poll_processing_events)

    def _calibration_status_text(self) -> str:
        if self.calibration is None:
            return "No file linked"
        return f"{self.calibration.source_path.name}  ({self.calibration.field_unit})"

    def _select_calibration_file(self) -> None:
        initial_directory = (
            self.calibration.source_path.parent if self.calibration else Path.cwd()
        )
        selected = filedialog.askopenfilename(
            parent=self.master,
            title="Choose Hall-probe current-to-field calibration",
            initialdir=str(initial_directory),
            filetypes=(("CSV files", "*.csv"), ("All files", "*.*")),
        )
        if not selected:
            return
        try:
            calibration = load_field_calibration(Path(selected))
        except (OSError, ValueError) as exc:
            messagebox.showerror("Invalid calibration file", str(exc))
            return
        self.calibration = calibration
        self.calibration_status.set(self._calibration_status_text())
        self.plot.set_x_axis_label(f"Magnetic field ({calibration.field_unit})")
        self._save_frontend_state()
        self._log(
            f"Linked field calibration {calibration.source_path.name} "
            f"({len(calibration.current_A)} points, {calibration.field_unit})."
        )

    def _on_drift_correction_changed(self) -> None:
        enabled = self.drift_correction_enabled.get()
        self.plot.set_drift_correction(
            enabled,
            self.drift_smoothing_percent.get(),
        )
        self._log(
            "Drift-corrected plot enabled; saved measurement data remains raw."
            if enabled
            else "Raw plot restored."
        )

    def _on_drift_smoothing_changed(self, value: str) -> None:
        percent = round(float(value))
        self.drift_smoothing_label.set(f"{percent}% smoothing")
        if self.drift_correction_enabled.get():
            self.plot.set_drift_correction(True, percent)

    def _on_coercive_field_changed(self) -> None:
        enabled = self.coercive_field_enabled.get()
        self.coercive_field_text.set("Calculating…" if enabled else "Hc: —")
        self.plot.set_coercivity(enabled)
        self._log(
            "Coercive-field markers enabled."
            if enabled
            else "Coercive-field markers hidden."
        )

    def _update_coercivity_display(
        self,
        result: CoercivityResult | None,
    ) -> None:
        if not self.coercive_field_enabled.get():
            self.coercive_field_text.set("Hc: —")
            return
        if result is None:
            self.coercive_field_text.set("Waiting for both branches…")
            return
        unit = self.calibration.field_unit if self.calibration else "A"
        self.coercive_field_text.set(
            f"Hc = {result.coercive_field:.4g} {unit}  "
            f"({result.descending_crossing:+.4g}, {result.ascending_crossing:+.4g})"
        )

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
        }
        try:
            write_json_atomic(FRONTEND_STATE_PATH, state)
        except OSError as exc:
            self._log(f"Could not remember data location: {exc}")

    def _prepare_measurement_file(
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
        filename = f"{safe_filename(metadata.name)}_{timestamp:%Y%m%d_%H%M%S}{extension}"
        self._measurement_path = save_directory / filename
        suffix = 2
        while self._measurement_path.exists():
            filename = (
                f"{safe_filename(metadata.name)}_{timestamp:%Y%m%d_%H%M%S}_{suffix}{extension}"
            )
            self._measurement_path = save_directory / filename
            suffix += 1
        writer_class = CsvMeasurementWriter if use_csv else Hdf5MeasurementWriter
        measurement_metadata = {
            "sample_name": metadata.name,
            "operator": metadata.operator,
            "project": metadata.project,
            "started_at": timestamp.isoformat(timespec="seconds"),
            "mode": "simulation",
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
                "simulation_drift_rate_V_per_s": self.SIMULATION_DRIFT_RATE_V_PER_S,
                "simulation_drift_amplitude_V": self.SIMULATION_DRIFT_AMPLITUDE_V,
                "simulation_drift_period_s": self.SIMULATION_DRIFT_PERIOD_S,
                "simulation_random_walk_step_V": self.SIMULATION_RANDOM_WALK_STEP_V,
            },
        )
        self.last_saved_file.set(str(self._measurement_path))
        self.save_directory.set(str(self._measurement_path.parent))
        self._save_frontend_state()

    def _close_measurement(self, status: str) -> None:
        if self._measurement_writer is None:
            return
        writer = self._measurement_writer
        self._measurement_writer = None
        writer.close(status)

    def _toggle_connection(self) -> None:
        if self._connected:
            self._connected = False
            self._set_controls("offline")
            self._log("Simulation disconnected.")
            return
        self._connected = True
        self._set_controls("ready")
        self._log("Simulation connected. Hardware remains untouched.")

    def _start_sweep(self) -> None:
        if not self._connected:
            messagebox.showinfo("Connect first", "Connect the simulation before starting a sweep.")
            return
        try:
            config = self._read_config()
        except ValueError as exc:
            messagebox.showerror("Invalid sweep", str(exc))
            return
        metadata = SampleMetadata(self.sample_name.get().strip(), self.operator.get().strip(), self.project.get().strip())
        if not metadata.name:
            messagebox.showerror("Missing sample", "Enter a sample name before starting.")
            return

        if self.calibration is not None and any(
            self.calibration.convert(current_A) is None
            for current_A in (
                config.effective_minimum_current_A,
                config.maximum_current_A,
            )
        ):
            messagebox.showerror(
                "Calibration range too small",
                "The linked calibration does not cover the selected minimum "
                "and maximum current range.",
            )
            return

        try:
            self._prepare_measurement_file(metadata, config)
        except (OSError, Hdf5DependencyError) as exc:
            messagebox.showerror("Cannot save data", str(exc))
            return
        self._save_failed = False

        self.plot.set_measurement_shape(config.points_per_loop)
        self.plot.set_x_axis_label(
            f"Magnetic field ({self.calibration.field_unit})"
            if self.calibration is not None
            else "Current setpoint (A)"
        )
        self.plot.clear()
        self.progress.configure(value=0)
        self.latest_current.set("—")
        self.latest_signal.set("—")
        self._abort.clear()
        self._set_controls("running")
        self._log(f"Saving measurement to {self._measurement_path}.")
        self._log(
            f"Starting {config.loops} loop(s), {config.points_per_loop} points per loop "
            f"({config.total_points:,} total) for {metadata.name!r}."
        )
        self._log(
            "Severe drift simulation enabled; baseline movement exceeds the MOKE signal."
        )
        self._worker = threading.Thread(target=self._simulate_sweep, args=(config,), daemon=True)
        self._worker.start()

    def _simulate_sweep(self, config: SweepConfig) -> None:
        sequence = config.sequence
        random_source = random.Random(420)
        random_walk_V = 0.0
        for index, sweep_point in enumerate(sequence, start=1):
            if self._abort.is_set():
                self._events.put(("aborted", None))
                return
            current_A = sweep_point.current_A
            scaled = current_A / config.maximum_current_A
            coercive_offset = 0.18 if sweep_point.branch == "ascending" else -0.18
            signal_V = 0.0018 * math.tanh((scaled - coercive_offset) * 7.0)
            elapsed_s = (index - 1) * config.dwell_s
            linear_drift_V = self.SIMULATION_DRIFT_RATE_V_PER_S * elapsed_s
            slow_drift_V = self.SIMULATION_DRIFT_AMPLITUDE_V * math.sin(
                2.0 * math.pi * elapsed_s / self.SIMULATION_DRIFT_PERIOD_S
            )
            random_walk_V += random_source.gauss(
                0.0,
                self.SIMULATION_RANDOM_WALK_STEP_V,
            )
            signal_V += linear_drift_V + slow_drift_V + random_walk_V
            signal_V += random_source.gauss(0, 0.000035)
            measured_at = datetime.now().astimezone()
            self._events.put(
                (
                    "point",
                    (index, len(sequence), sweep_point, signal_V, measured_at),
                )
            )
            # The first simulated point is available immediately. Dwell is the
            # interval between subsequent acquisitions, not startup latency.
            if index < len(sequence) and self._abort.wait(config.dwell_s):
                self._events.put(("aborted", None))
                return
        self._events.put(("complete", None))

    def _abort_sweep(self) -> None:
        if self._worker and self._worker.is_alive():
            self._abort.set()
            self._log("Abort requested; waiting for worker to stop.")

    def _poll_events(self) -> None:
        try:
            while True:
                event, payload = self._events.get_nowait()
                if event == "point":
                    index, total, sweep_point, signal_V, measured_at = payload
                    signed_current_A = sweep_point.current_A
                    plot_x = signed_current_A
                    if self.calibration is not None:
                        calibrated_field = self.calibration.convert(signed_current_A)
                        if calibrated_field is not None:
                            plot_x = calibrated_field
                    saved_time = measured_at.isoformat(timespec="milliseconds")
                    self.plot.add_point(
                        plot_x,
                        signal_V,
                        sweep_point.branch,
                        sweep_point.loop,
                    )
                    self.latest_current.set(f"{signed_current_A:+.4f} A")
                    self.latest_signal.set(f"{signal_V:.6f} V")
                    self.progress.configure(value=index / total * 100)
                    self.progress_text.set(f"{index} / {total} points")
                    if self._measurement_writer is not None:
                        try:
                            self._measurement_writer.append(
                                {
                                    "time": saved_time,
                                    "data_point": index,
                                    "loop": sweep_point.loop,
                                    "point_in_loop": sweep_point.point_in_loop,
                                    "branch": sweep_point.branch,
                                    "current_with_polarity_A": signed_current_A,
                                    "voltage_measured_V": signal_V,
                                }
                            )
                        except (OSError, RuntimeError, ValueError) as exc:
                            try:
                                self._close_measurement("failed")
                            except OSError:
                                pass
                            self._save_failed = True
                            self._abort.set()
                            self._log(f"Data save failed; sweep abort requested: {exc}")
                            messagebox.showerror("Data save failed", str(exc))
                    self._log(
                        f"Loop {sweep_point.loop}, point {sweep_point.point_in_loop}: "
                        f"current={signed_current_A:+.4f} A, "
                        f"voltage={signal_V:.6f} V"
                    )
                elif event == "complete":
                    self.plot.redraw()
                    completed_path = self._measurement_path
                    if not self._save_failed:
                        try:
                            self._close_measurement("completed")
                        except (OSError, RuntimeError, ValueError) as exc:
                            self._save_failed = True
                            self._log(f"Could not finalize data file: {exc}")
                            messagebox.showerror("Data save failed", str(exc))
                    self._set_controls("ready")
                    if self._save_failed:
                        self._log("Simulation sweep ended, but its data file is incomplete.")
                    else:
                        self._log(f"Simulation sweep complete. Data saved to {self.last_saved_file.get()}.")
                        self._start_processing_script(completed_path)
                elif event == "aborted":
                    self.plot.redraw()
                    try:
                        self._close_measurement("aborted")
                    except (OSError, RuntimeError, ValueError) as exc:
                        self._log(f"Could not finalize aborted data file: {exc}")
                    self._set_controls("ready")
                    self._log("Simulation sweep aborted; collected points were retained.")
        except Empty:
            pass
        self.after(self.POLL_MS, self._poll_events)

    def _set_controls(self, state: str) -> None:
        running = state == "running"
        connected = state in {"ready", "running"}
        self.start_button.configure(state="disabled" if not connected or running else "normal")
        self.abort_button.configure(state="normal" if running else "disabled")
        self.connect_button.configure(
            state="disabled" if running else "normal",
            text="Disconnect" if connected else "Connect simulation",
        )
        self.calibration_button.configure(state="disabled" if running else "normal")
        self.processing_script_button.configure(
            state="disabled" if running else "normal"
        )
        self.processing_script_clear_button.configure(
            state="disabled" if running else "normal"
        )
        self.run_state.set("RUNNING" if running else "READY" if connected else "IDLE")
        self.run_state_label.configure(
            style="StateRunning.TLabel" if connected else "StateIdle.TLabel"
        )
        for label in self.status_labels.values():
            label.configure(
                text="●  SIMULATED" if connected else "●  OFFLINE",
                style="Online.TLabel" if connected else "Offline.TLabel",
            )

    def _log(self, message: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        self.log_text.configure(state="normal")
        self.log_text.insert("end", f"{stamp}  {message}\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _on_close(self) -> None:
        if self._worker and self._worker.is_alive():
            if not messagebox.askyesno("Sweep running", "Abort the simulation and close the application?"):
                return
            self._abort.set()
            try:
                self._close_measurement("aborted")
            except (OSError, RuntimeError, ValueError):
                pass
        self._save_frontend_state()
        self.master.destroy()


def run() -> None:
    root = tk.Tk()
    MokeFrontend(root)
    root.mainloop()


if __name__ == "__main__":
    run()
