"""V2 measurement writers with an angular-position column."""

from .storage import CsvMeasurementWriter, Hdf5MeasurementWriter


class Hdf5AngularMeasurementWriter(Hdf5MeasurementWriter):
    DATASETS = {
        **Hdf5MeasurementWriter.DATASETS,
        "angle_deg": "f8",
    }
    HEADERS = {
        **Hdf5MeasurementWriter.HEADERS,
        "angle_deg": ("Sample angle phi", "deg"),
    }


class CsvAngularMeasurementWriter(CsvMeasurementWriter):
    FIELDNAMES = tuple(Hdf5AngularMeasurementWriter.DATASETS)
    HEADERS = tuple(
        Hdf5AngularMeasurementWriter.HEADERS[name][0]
        + (
            f" ({Hdf5AngularMeasurementWriter.HEADERS[name][1]})"
            if Hdf5AngularMeasurementWriter.HEADERS[name][1]
            in {"A", "V", "deg"}
            else ""
        )
        for name in FIELDNAMES
    )
