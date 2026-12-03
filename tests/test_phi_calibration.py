import csv
import json
import math
from pathlib import Path
import sys

import pytest


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from drivers.phi_calibration import PhiCalibration, PhiCalibrationError
from drivers.phi_calibration_builder import build_phi_calibration


def write_calibration(path, rows):
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(("phi_deg", "sensor_angle_deg", "magnitude"))
        writer.writerows(rows)


def test_two_channel_calibration_interpolates_across_angle_wrap(tmp_path):
    path = tmp_path / "phi.csv"
    write_calibration(path, ((0, 350, 10), (90, 20, 20), (180, 80, 30)))

    calibration = PhiCalibration.from_csv(path)
    estimate = calibration.estimate(5, 15)

    assert estimate.phi_deg == pytest.approx(45.0)
    assert estimate.normalized_distance == pytest.approx(0.0)


def test_calibration_requires_increasing_phi(tmp_path):
    path = tmp_path / "bad.csv"
    write_calibration(path, ((0, 10, 20), (90, 20, 30), (45, 30, 40)))

    with pytest.raises(PhiCalibrationError, match="strictly increasing"):
        PhiCalibration.from_csv(path)


def test_empty_template_is_not_accepted_as_calibration():
    path = PROJECT_ROOT / "input" / "phi_calibration_template.csv"

    with pytest.raises(PhiCalibrationError, match="at least three"):
        PhiCalibration.from_csv(path)


def test_continuity_hint_resolves_repeated_field_state(tmp_path):
    path = tmp_path / "crossing.csv"
    write_calibration(
        path,
        (
            (0, 0, 10),
            (10, 10, 11),
            (170, 20, 20),
            (180, 0, 10),
            (190, 350, 11),
            (350, 340, 20),
        ),
    )

    calibration = PhiCalibration.from_csv(path)

    assert calibration.estimate(0, 10).phi_deg == pytest.approx(0)
    assert calibration.estimate(0, 10, prior_phi_deg=180).phi_deg == pytest.approx(180)


def test_builder_fits_joint_periodic_field_and_writes_model(tmp_path):
    scan = tmp_path / "scan.csv"
    with scan.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(("phi_deg", "sensor_angle_deg", "magnitude"))
        for phi in range(361):
            radians = math.radians(phi)
            field_x = 40 + 12 * math.cos(radians) + 5 * math.cos(2 * radians)
            field_y = -8 + 7 * math.sin(radians) - 4 * math.sin(2 * radians)
            writer.writerow(
                (
                    phi,
                    math.degrees(math.atan2(field_y, field_x)) % 360,
                    math.hypot(field_x, field_y),
                )
            )

    destination = tmp_path / "phi_calibration_auto.csv"
    result = build_phi_calibration(scan, destination)

    assert result.harmonic_order == 2
    assert result.calibration_rows == 360
    assert result.angle_rmse_deg < 1e-6
    assert result.magnitude_rmse < 1e-6
    assert PhiCalibration.from_csv(destination).points
    document = json.loads(result.model_path.read_text(encoding="utf-8"))
    assert document["source_scan"] == "scan.csv"
    assert document["model"] == "complex_field_fourier"

