"""V3 storage schema for PWS4305/Pico sweeps with optional Anfatec data."""

from .storage import CsvMeasurementWriter, Hdf5MeasurementWriter


class Hdf5HardwareMeasurementWriter(Hdf5MeasurementWriter):
    DATASETS = {
        "time": "string",
        "data_point": "i8",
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
        "time": ("Time", "ISO 8601"),
        "data_point": ("Data point", "index"),
        "loop": ("Loop", "index"),
        "point_in_loop": ("Point in loop", "index"),
        "branch": ("Branch", "ascending/descending"),
        "relay_polarity": ("Relay polarity", "positive/negative"),
        "commanded_current_A": ("Commanded current (signed)", "A"),
        "measured_current_A": ("PWS4305 current readback (signed)", "A"),
        "measured_supply_voltage_V": ("PWS4305 voltage readback", "V"),
        "lockin_x_V": ("Anfatec X", "V"),
        "lockin_y_V": ("Anfatec Y", "V"),
        "lockin_r_V": ("Anfatec R", "V"),
        "lockin_theta_deg": ("Anfatec theta", "deg"),
        "lockin_status": ("Anfatec status", "bit field"),
        "lockin_overload": ("Anfatec overload", "boolean"),
    }


class CsvHardwareMeasurementWriter(CsvMeasurementWriter):
    FIELDNAMES = tuple(Hdf5HardwareMeasurementWriter.DATASETS)
    HEADERS = tuple(
        Hdf5HardwareMeasurementWriter.HEADERS[name][0]
        + (
            f" ({Hdf5HardwareMeasurementWriter.HEADERS[name][1]})"
            if Hdf5HardwareMeasurementWriter.HEADERS[name][1] in {"A", "V"}
            else ""
        )
        for name in FIELDNAMES
    )
