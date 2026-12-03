from pathlib import Path
import sys


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from moke_control.storage_v5 import CsvHardwareAngularMeasurementWriter


def test_v5_csv_records_phi_encoder_and_instrument_values(tmp_path):
    path = tmp_path / "angular.csv"
    writer = CsvHardwareAngularMeasurementWriter(
        path,
        metadata={"mode": "test"},
        sweep={"angle_count": 1},
    )
    writer.append(
        {
            "time": "2026-11-27T12:00:00+05:30",
            "data_point": 1,
            "angle_index": 1,
            "target_phi_deg": 45.0,
            "calibrated_phi_deg": 44.8,
            "raw_sensor_angle_deg": 170.0,
            "sensor_magnitude": 55,
            "calibration_distance": 0.02,
            "loop": 1,
            "point_in_loop": 1,
            "branch": "ascending",
            "relay_polarity": "positive",
            "commanded_current_A": 0.0,
            "measured_current_A": 0.0,
            "measured_supply_voltage_V": 0.0,
            "lockin_x_V": 0.001,
            "lockin_y_V": 0.0,
            "lockin_r_V": 0.001,
            "lockin_theta_deg": 0.0,
            "lockin_status": 0,
            "lockin_overload": 0,
        }
    )
    writer.close("completed")

    content = path.read_text(encoding="utf-8")
    assert "Target phi (deg)" in content
    assert "Calibrated phi (deg)" in content
    assert "Raw AS5600 angle (deg)" in content
    assert "45.0,44.8,170.0,55,0.02" in content
