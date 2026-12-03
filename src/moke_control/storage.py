"""Append-oriented HDF5 and CSV storage for MOKE measurements."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any, Protocol


class MeasurementWriter(Protocol):
    path: Path

    def append(self, row: dict[str, Any]) -> None: ...

    def close(self, status: str = "completed") -> None: ...


class Hdf5DependencyError(RuntimeError):
    """Raised when HDF5 storage is requested without h5py installed."""


class Hdf5MeasurementWriter:
    """Append and flush one measurement row at a time.

    The file remains readable after every successful ``append``. Metadata is
    stored as HDF5 attributes and raw acquisition columns are separate,
    resizable datasets.
    """

    DATASETS = {
        "time": "string",
        "data_point": "i8",
        "loop": "i4",
        "point_in_loop": "i4",
        "branch": "string",
        "current_with_polarity_A": "f8",
        "voltage_measured_V": "f8",
    }
    HEADERS = {
        "time": ("Time", "ISO 8601"),
        "data_point": ("Data point", "index"),
        "loop": ("Loop", "index"),
        "point_in_loop": ("Point in loop", "index"),
        "branch": ("Branch", "ascending/descending"),
        "current_with_polarity_A": ("Current (with polarity)", "A"),
        "voltage_measured_V": ("Voltage measured", "V"),
    }

    def __init__(
        self,
        path: Path,
        *,
        metadata: dict[str, Any],
        sweep: dict[str, Any],
    ) -> None:
        try:
            import h5py
        except ImportError as exc:
            raise Hdf5DependencyError(
                "HDF5 saving requires h5py. Install the project requirements "
                "with: .venv312/bin/python -m pip install -r requirements.txt"
            ) from exc

        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._h5py = h5py
        self._file = h5py.File(path, "x")
        self._file.attrs["schema_version"] = "1.0"
        self._file.attrs["status"] = "running"
        for key, value in metadata.items():
            self._file.attrs[key] = value
        sweep_group = self._file.create_group("sweep")
        for key, value in sweep.items():
            sweep_group.attrs[key] = value

        data_group = self._file.create_group("data")
        string_type = h5py.string_dtype(encoding="utf-8")
        self._datasets = {}
        for name, data_type in self.DATASETS.items():
            dtype = string_type if data_type == "string" else data_type
            self._datasets[name] = data_group.create_dataset(
                name,
                shape=(0,),
                maxshape=(None,),
                chunks=True,
                dtype=dtype,
            )
            header, unit = self.HEADERS[name]
            self._datasets[name].attrs["header"] = header
            self._datasets[name].attrs["unit"] = unit
        self._file.flush()

    def append(self, row: dict[str, Any]) -> None:
        if self._file is None:
            raise RuntimeError("HDF5 measurement file is closed")
        missing = set(self.DATASETS) - set(row)
        if missing:
            raise ValueError(f"Measurement row is missing: {', '.join(sorted(missing))}")
        index = len(self._datasets["data_point"])
        for dataset in self._datasets.values():
            dataset.resize((index + 1,))
        for name, dataset in self._datasets.items():
            dataset[index] = row[name]
        self._file.flush()

    def close(self, status: str = "completed") -> None:
        if self._file is None:
            return
        self._file.attrs["status"] = status
        self._file.flush()
        self._file.close()
        self._file = None

    def __enter__(self) -> Hdf5MeasurementWriter:
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        self.close("failed" if exc_type is not None else "completed")


class CsvMeasurementWriter:
    """Stream a measurement to an Excel-compatible CSV file.

    Sample and sweep metadata are written above a conventional table. The
    status field has a fixed-width value so it can be updated in place when the
    run finishes without rewriting thousands of data rows.
    """

    FIELDNAMES = tuple(Hdf5MeasurementWriter.DATASETS)
    HEADERS = tuple(
        Hdf5MeasurementWriter.HEADERS[name][0]
        + (
            f" ({Hdf5MeasurementWriter.HEADERS[name][1]})"
            if Hdf5MeasurementWriter.HEADERS[name][1] in {"A", "V"}
            else ""
        )
        for name in FIELDNAMES
    )
    STATUS_WIDTH = 9

    def __init__(
        self,
        path: Path,
        *,
        metadata: dict[str, Any],
        sweep: dict[str, Any],
    ) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._handle = path.open("w+", encoding="utf-8", newline="")
        self._handle.write("Status,")
        self._status_offset = self._handle.tell()
        self._handle.write("running".ljust(self.STATUS_WIDTH) + "\n")
        writer = csv.writer(self._handle)
        writer.writerow(["MOKE measurement metadata"])
        for key, value in metadata.items():
            writer.writerow([key, value])
        for key, value in sweep.items():
            writer.writerow([key, value])
        writer.writerow([])
        writer.writerow(self.HEADERS)
        self._writer = writer
        self._handle.flush()

    def append(self, row: dict[str, Any]) -> None:
        if self._handle is None:
            raise RuntimeError("CSV measurement file is closed")
        missing = set(self.FIELDNAMES) - set(row)
        if missing:
            raise ValueError(f"Measurement row is missing: {', '.join(sorted(missing))}")
        self._writer.writerow([row[name] for name in self.FIELDNAMES])
        self._handle.flush()

    def close(self, status: str = "completed") -> None:
        if self._handle is None:
            return
        normalized = status[: self.STATUS_WIDTH].ljust(self.STATUS_WIDTH)
        self._handle.seek(self._status_offset)
        self._handle.write(normalized)
        self._handle.flush()
        self._handle.close()
        self._handle = None
