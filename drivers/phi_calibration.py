"""Calibration of AS5600 ``(magnitude, angle)`` observations to mechanical phi."""

from __future__ import annotations

import csv
from dataclasses import dataclass
import math
from pathlib import Path


class PhiCalibrationError(ValueError):
    """Raised when a phi calibration file is incomplete or invalid."""


@dataclass(frozen=True)
class PhiCalibrationPoint:
    phi_deg: float
    sensor_angle_deg: float
    magnitude: float


@dataclass(frozen=True)
class PhiEstimate:
    phi_deg: float
    normalized_distance: float
    segment_index: int


def _circular_delta_deg(value: float, reference: float) -> float:
    return (value - reference + 180.0) % 360.0 - 180.0


class PhiCalibration:
    """Piecewise 2-D lookup along a measured full-rotation calibration path."""

    REQUIRED_COLUMNS = ("phi_deg", "sensor_angle_deg", "magnitude")

    def __init__(self, points: tuple[PhiCalibrationPoint, ...], *, source: Path) -> None:
        if len(points) < 3:
            raise PhiCalibrationError("Phi calibration requires at least three rows")
        previous = -math.inf
        for point in points:
            if not all(
                math.isfinite(value)
                for value in (point.phi_deg, point.sensor_angle_deg, point.magnitude)
            ):
                raise PhiCalibrationError("Phi calibration contains a non-finite value")
            if point.phi_deg <= previous:
                raise PhiCalibrationError("phi_deg must be strictly increasing")
            previous = point.phi_deg
        self.points = points
        self.source = source
        magnitude_values = [point.magnitude for point in points]
        self._magnitude_scale = max(
            max(magnitude_values) - min(magnitude_values), 1.0
        )
        unwrapped = [points[0].sensor_angle_deg]
        for point in points[1:]:
            unwrapped.append(
                unwrapped[-1]
                + _circular_delta_deg(point.sensor_angle_deg, unwrapped[-1])
            )
        self._angle_scale = max(max(unwrapped) - min(unwrapped), 1.0)

    @property
    def phi_min_deg(self) -> float:
        return self.points[0].phi_deg

    @property
    def phi_max_deg(self) -> float:
        return self.points[-1].phi_deg

    @classmethod
    def from_csv(cls, path: Path | str) -> "PhiCalibration":
        source = Path(path).expanduser().resolve()
        try:
            with source.open(newline="", encoding="utf-8-sig") as handle:
                reader = csv.DictReader(handle)
                if reader.fieldnames is None:
                    raise PhiCalibrationError("Phi calibration has no header row")
                normalized = {
                    name.strip().lower(): name for name in reader.fieldnames
                }
                missing = [name for name in cls.REQUIRED_COLUMNS if name not in normalized]
                if missing:
                    raise PhiCalibrationError(
                        "Phi calibration is missing column(s): " + ", ".join(missing)
                    )
                points = []
                for row_number, row in enumerate(reader, start=2):
                    if not any((value or "").strip() for value in row.values()):
                        continue
                    try:
                        points.append(
                            PhiCalibrationPoint(
                                phi_deg=float(row[normalized["phi_deg"]]),
                                sensor_angle_deg=float(
                                    row[normalized["sensor_angle_deg"]]
                                )
                                % 360.0,
                                magnitude=float(row[normalized["magnitude"]]),
                            )
                        )
                    except (TypeError, ValueError) as exc:
                        raise PhiCalibrationError(
                            f"Invalid numeric value on row {row_number}"
                        ) from exc
        except OSError as exc:
            raise PhiCalibrationError(
                f"Cannot read phi calibration file {source}: {exc}"
            ) from exc
        return cls(tuple(points), source=source)

    def estimate(
        self,
        sensor_angle_deg: float,
        magnitude: float,
        *,
        prior_phi_deg: float | None = None,
        continuity_window_deg: float = 60.0,
    ) -> PhiEstimate:
        """Project an observation onto the calibration path.

        Off-centred magnet paths can cross or nearly retrace in
        ``(sensor_angle, magnitude)`` space. When a prior phi is supplied,
        candidate segments inside the circular continuity window are preferred
        so a live scan does not jump to a distant but similar field state.
        """

        if not math.isfinite(sensor_angle_deg) or not math.isfinite(magnitude):
            raise PhiCalibrationError("Phi observation must contain finite values")
        if prior_phi_deg is not None and not math.isfinite(prior_phi_deg):
            raise PhiCalibrationError("prior_phi_deg must be finite")
        if not math.isfinite(continuity_window_deg) or continuity_window_deg <= 0:
            raise PhiCalibrationError("continuity_window_deg must be finite and positive")
        candidates: list[tuple[float, int, float, float]] = []
        for index, (start, stop) in enumerate(zip(self.points, self.points[1:])):
            segment_angle = _circular_delta_deg(
                stop.sensor_angle_deg, start.sensor_angle_deg
            ) / self._angle_scale
            segment_magnitude = (
                stop.magnitude - start.magnitude
            ) / self._magnitude_scale
            observation_angle = _circular_delta_deg(
                sensor_angle_deg, start.sensor_angle_deg
            ) / self._angle_scale
            observation_magnitude = (
                magnitude - start.magnitude
            ) / self._magnitude_scale
            length_squared = (
                segment_angle * segment_angle
                + segment_magnitude * segment_magnitude
            )
            fraction = 0.0
            if length_squared > 0:
                fraction = (
                    observation_angle * segment_angle
                    + observation_magnitude * segment_magnitude
                ) / length_squared
                fraction = min(max(fraction, 0.0), 1.0)
            angle_error = observation_angle - fraction * segment_angle
            magnitude_error = observation_magnitude - fraction * segment_magnitude
            distance = math.hypot(angle_error, magnitude_error)
            projected_phi = start.phi_deg + fraction * (stop.phi_deg - start.phi_deg)
            candidates.append((distance, index, fraction, projected_phi))
        if not candidates:
            raise PhiCalibrationError("Phi calibration contains no usable segment")
        eligible = candidates
        if prior_phi_deg is not None:
            period = max(self.phi_max_deg - self.phi_min_deg, 360.0)

            def circular_phi_distance(phi: float) -> float:
                delta = (phi - prior_phi_deg + period / 2.0) % period - period / 2.0
                return abs(delta)

            local = [
                candidate
                for candidate in candidates
                if circular_phi_distance(candidate[3]) <= continuity_window_deg
            ]
            if local:
                eligible = local
        distance, index, fraction, projected_phi = min(
            eligible, key=lambda candidate: candidate[0]
        )
        start = self.points[index]
        stop = self.points[index + 1]
        return PhiEstimate(
            phi_deg=projected_phi,
            normalized_distance=distance,
            segment_index=index,
        )

