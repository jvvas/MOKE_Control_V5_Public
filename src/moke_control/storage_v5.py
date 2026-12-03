"""V5 storage schema for hardware angular MOKE measurements."""

from .storage_v3 import CsvHardwareMeasurementWriter, Hdf5HardwareMeasurementWriter


class Hdf5HardwareAngularMeasurementWriter(Hdf5HardwareMeasurementWriter):
    DATASETS = {
        "time": "string",
        "data_point": "i8",
        "angle_index": "i4",
        "target_phi_deg": "f8",
        "calibrated_phi_deg": "f8",
        "raw_sensor_angle_deg": "f8",
        "sensor_magnitude": "i8",
        "calibration_distance": "f8",
        "loop": "i4",
        "point_in_loop": "i4",
        "branch": "string",
        "relay_polarity": "string",
        "commanded_current_A": "f8",
        "measured_current_A": "f8",
        "measured_supply_voltage_V": "f8",
        "lockin_x_V": "f8",
        "lockin_y_V": "f8",
        "lockin_r_V": "f8",
        "lockin_theta_deg": "f8",
        "lockin_status": "i8",
        "lockin_overload": "i1",
    }
    HEADERS = {
        **Hdf5HardwareMeasurementWriter.HEADERS,
        "angle_index": ("Angle index", "index"),
        "target_phi_deg": ("Target phi", "deg"),
        "calibrated_phi_deg": ("Calibrated phi", "deg"),
        "raw_sensor_angle_deg": ("Raw AS5600 angle", "deg"),
        "sensor_magnitude": ("AS5600 magnitude", "raw"),
        "calibration_distance": ("Phi calibration distance", "normalized"),
    }


class CsvHardwareAngularMeasurementWriter(CsvHardwareMeasurementWriter):
    FIELDNAMES = tuple(Hdf5HardwareAngularMeasurementWriter.DATASETS)
    HEADERS = tuple(
        Hdf5HardwareAngularMeasurementWriter.HEADERS[name][0]
        + (
            f" ({Hdf5HardwareAngularMeasurementWriter.HEADERS[name][1]})"
            if Hdf5HardwareAngularMeasurementWriter.HEADERS[name][1]
            in {"A", "V", "deg"}
            else ""
        )
        for name in FIELDNAMES
    )
