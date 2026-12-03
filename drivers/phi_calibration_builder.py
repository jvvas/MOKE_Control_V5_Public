"""Build a periodic phi calibration from a full AS5600 rotation scan."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
from pathlib import Path


class PhiCalibrationBuildError(ValueError):
    """Raised when a rotation scan cannot produce a reliable calibration."""


@dataclass(frozen=True)
class PhiCalibrationBuildResult:
    calibration_path: Path
    model_path: Path
    source_rows: int
    calibration_rows: int
    harmonic_order: int
    angle_rmse_deg: float
    magnitude_rmse: float
    phi_min_deg: float
    phi_max_deg: float
    endpoint_angle_delta_deg: float
    endpoint_magnitude_delta: float


def _circular_delta_deg(value: float, reference: float) -> float:
    return (value - reference + 180.0) % 360.0 - 180.0


def _basis(phi_rad: float, order: int) -> list[float]:
    values = [1.0]
    for harmonic in range(1, order + 1):
        values.extend(
            (math.cos(harmonic * phi_rad), math.sin(harmonic * phi_rad))
        )
    return values


def _solve(matrix: list[list[float]], vector: list[float]) -> list[float]:
    """Solve a small dense system with partial-pivot Gaussian elimination."""

    size = len(vector)
    augmented = [matrix[row][:] + [vector[row]] for row in range(size)]
    for column in range(size):
        pivot = max(range(column, size), key=lambda row: abs(augmented[row][column]))
        if abs(augmented[pivot][column]) < 1e-12:
            raise PhiCalibrationBuildError("Harmonic fit is singular")
        augmented[column], augmented[pivot] = augmented[pivot], augmented[column]
        scale = augmented[column][column]
        augmented[column] = [value / scale for value in augmented[column]]
        for row in range(size):
            if row == column:
                continue
            factor = augmented[row][column]
            if factor == 0.0:
                continue
            augmented[row] = [
                value - factor * pivot_value
                for value, pivot_value in zip(augmented[row], augmented[column])
            ]
    return [augmented[row][-1] for row in range(size)]


def _fit_components(
    phi_deg: list[float],
    field_x: list[float],
    field_y: list[float],
    order: int,
) -> tuple[list[float], list[float], float]:
    design = [_basis(math.radians(phi), order) for phi in phi_deg]
    width = len(design[0])
    normal = [[0.0] * width for _ in range(width)]
    target_x = [0.0] * width
    target_y = [0.0] * width
    for row, x_value, y_value in zip(design, field_x, field_y):
        for left in range(width):
            target_x[left] += row[left] * x_value
            target_y[left] += row[left] * y_value
            for right in range(width):
                normal[left][right] += row[left] * row[right]
    coefficients_x = _solve(normal, target_x)
    coefficients_y = _solve(normal, target_y)
    residual_sum = 0.0
    for row, x_value, y_value in zip(design, field_x, field_y):
        predicted_x = sum(value * coefficient for value, coefficient in zip(row, coefficients_x))
        predicted_y = sum(value * coefficient for value, coefficient in zip(row, coefficients_y))
        residual_sum += (predicted_x - x_value) ** 2 + (predicted_y - y_value) ** 2
    return coefficients_x, coefficients_y, residual_sum


def _predict(
    phi_deg: float,
    order: int,
    coefficients_x: list[float],
    coefficients_y: list[float],
) -> tuple[float, float]:
    row = _basis(math.radians(phi_deg), order)
    field_x = sum(value * coefficient for value, coefficient in zip(row, coefficients_x))
    field_y = sum(value * coefficient for value, coefficient in zip(row, coefficients_y))
    return math.degrees(math.atan2(field_y, field_x)) % 360.0, math.hypot(field_x, field_y)


def _read_scan(path: Path) -> tuple[list[float], list[float], list[float]]:
    try:
        with path.open(newline="", encoding="utf-8-sig") as handle:
            reader = csv.DictReader(handle)
            names = {str(name).strip().lower(): name for name in reader.fieldnames or ()}
            required = ("phi_deg", "sensor_angle_deg", "magnitude")
            missing = [name for name in required if name not in names]
            if missing:
                raise PhiCalibrationBuildError(
                    "Rotation scan is missing column(s): " + ", ".join(missing)
                )
            rows = []
            for row_number, row in enumerate(reader, start=2):
                if not any((value or "").strip() for value in row.values()):
                    continue
                try:
                    values = tuple(float(row[names[name]]) for name in required)
                except (TypeError, ValueError) as exc:
                    raise PhiCalibrationBuildError(
                        f"Invalid numeric value on row {row_number}"
                    ) from exc
                if not all(math.isfinite(value) for value in values):
                    raise PhiCalibrationBuildError(
                        f"Non-finite value on row {row_number}"
                    )
                rows.append(values)
    except OSError as exc:
        raise PhiCalibrationBuildError(f"Cannot read rotation scan: {exc}") from exc
    if len(rows) < 50:
        raise PhiCalibrationBuildError("Full-rotation calibration requires at least 50 rows")
    phi_deg = [row[0] for row in rows]
    sensor_angle_deg = [row[1] % 360.0 for row in rows]
    magnitude = [row[2] for row in rows]
    if any(right <= left for left, right in zip(phi_deg, phi_deg[1:])):
        raise PhiCalibrationBuildError("phi_deg must be strictly increasing")
    if phi_deg[-1] - phi_deg[0] < 350.0:
        raise PhiCalibrationBuildError("Rotation scan must cover at least 350 degrees")
    return phi_deg, sensor_angle_deg, magnitude


def build_phi_calibration(
    scan_path: Path | str,
    calibration_path: Path | str,
    *,
    maximum_harmonics: int = 12,
) -> PhiCalibrationBuildResult:
    """Fit a joint periodic field model and write a dense calibration CSV."""

    source = Path(scan_path).expanduser().resolve()
    destination = Path(calibration_path).expanduser().resolve()
    phi_deg, sensor_angle_deg, magnitude = _read_scan(source)
    source_rows = len(phi_deg)
    endpoint_angle_delta = _circular_delta_deg(
        sensor_angle_deg[-1], sensor_angle_deg[0]
    )
    endpoint_magnitude_delta = magnitude[-1] - magnitude[0]

    # Zero and 360 degrees describe the same physical orientation. Keep only
    # the first endpoint during fitting and lookup generation to avoid a
    # duplicated observation at opposite ends of the calibration domain.
    fit_stop = -1 if phi_deg[-1] - phi_deg[0] >= 359.0 else None
    fit_phi = phi_deg[:fit_stop]
    fit_angle = sensor_angle_deg[:fit_stop]
    fit_magnitude = magnitude[:fit_stop]
    field_x = [
        strength * math.cos(math.radians(angle))
        for angle, strength in zip(fit_angle, fit_magnitude)
    ]
    field_y = [
        strength * math.sin(math.radians(angle))
        for angle, strength in zip(fit_angle, fit_magnitude)
    ]

    best: tuple[float, int, list[float], list[float]] | None = None
    observation_count = 2 * len(fit_phi)
    maximum_order = max(1, min(int(maximum_harmonics), (len(fit_phi) - 2) // 2))
    for order in range(1, maximum_order + 1):
        coefficients_x, coefficients_y, residual_sum = _fit_components(
            fit_phi, field_x, field_y, order
        )
        parameter_count = 2 * (2 * order + 1)
        variance = max(residual_sum / observation_count, 1e-30)
        bic = observation_count * math.log(variance) + parameter_count * math.log(
            observation_count
        )
        candidate = (bic, order, coefficients_x, coefficients_y)
        if best is None or candidate[0] < best[0]:
            best = candidate
    if best is None:
        raise PhiCalibrationBuildError("No harmonic model could be fitted")
    _, order, coefficients_x, coefficients_y = best

    smoothed = [
        _predict(phi, order, coefficients_x, coefficients_y) for phi in fit_phi
    ]
    angle_errors = [
        _circular_delta_deg(predicted[0], observed)
        for predicted, observed in zip(smoothed, fit_angle)
    ]
    magnitude_errors = [
        predicted[1] - observed
        for predicted, observed in zip(smoothed, fit_magnitude)
    ]
    angle_rmse = math.sqrt(sum(error * error for error in angle_errors) / len(angle_errors))
    magnitude_rmse = math.sqrt(
        sum(error * error for error in magnitude_errors) / len(magnitude_errors)
    )

    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(("phi_deg", "sensor_angle_deg", "magnitude"))
        for phi, (angle, strength) in zip(fit_phi, smoothed):
            writer.writerow((f"{phi:.9g}", f"{angle:.9g}", f"{strength:.9g}"))

    model_path = destination.with_suffix(".model.json")
    coefficient_rows = []
    labels = ["constant"] + [
        f"{kind}_{harmonic}"
        for harmonic in range(1, order + 1)
        for kind in ("cos", "sin")
    ]
    for label, coefficient_x, coefficient_y in zip(
        labels, coefficients_x, coefficients_y
    ):
        coefficient_rows.append(
            {
                "term": label,
                "field_x": coefficient_x,
                "field_y": coefficient_y,
            }
        )
    document = {
        "schema_version": "1.0",
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source_scan": source.name,
        "model": "complex_field_fourier",
        "field_definition": (
            "field_x=magnitude*cos(sensor_angle); "
            "field_y=magnitude*sin(sensor_angle)"
        ),
        "harmonic_order": order,
        "coefficients": coefficient_rows,
        "source_rows": source_rows,
        "calibration_rows": len(fit_phi),
        "phi_min_deg": fit_phi[0],
        "phi_max_deg": fit_phi[-1],
        "angle_rmse_deg": angle_rmse,
        "magnitude_rmse": magnitude_rmse,
        "endpoint_angle_delta_deg": endpoint_angle_delta,
        "endpoint_magnitude_delta": endpoint_magnitude_delta,
        "limitation": (
            "The measured field path has non-local near-intersections. "
            "Absolute phi therefore requires a known zero or continuity hint."
        ),
    }
    model_path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    return PhiCalibrationBuildResult(
        calibration_path=destination,
        model_path=model_path,
        source_rows=source_rows,
        calibration_rows=len(fit_phi),
        harmonic_order=order,
        angle_rmse_deg=angle_rmse,
        magnitude_rmse=magnitude_rmse,
        phi_min_deg=fit_phi[0],
        phi_max_deg=fit_phi[-1],
        endpoint_angle_delta_deg=endpoint_angle_delta,
        endpoint_magnitude_delta=endpoint_magnitude_delta,
    )
