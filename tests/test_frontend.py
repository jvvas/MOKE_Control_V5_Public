import json
import math
import sys
from pathlib import Path

import pytest


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from moke_control.frontend import (
    SweepConfig,
    calculate_coercivity,
    calculate_responsive_layout,
    contiguous_plot_segments,
    correct_drift_from_repeated_loops,
    correct_drift_from_tails,
    load_field_calibration,
    safe_filename,
    write_json_atomic,
)
from moke_control.storage import CsvMeasurementWriter, Hdf5MeasurementWriter


def test_plot_segments_break_at_repeated_branch_and_loop_boundaries():
    segments = contiguous_plot_segments(
        [0.0, 1.0, 0.0, -1.0, 0.0, 0.0, 1.0],
        [0.0, 1.0, 0.2, -1.0, 0.1, 0.0, 1.1],
        [
            "ascending",
            "ascending",
            "descending",
            "descending",
            "ascending",
            "ascending",
            "ascending",
        ],
        [1, 1, 1, 1, 1, 2, 2],
    )

    assert [len(segment) for segment in segments] == [2, 2, 1, 2]
    assert segments[0][-1][0] == 1.0
    assert segments[2][0][0] == 0.0


def test_responsive_layout_fits_common_windows_laptop_screen():
    layout = calculate_responsive_layout(
        1366,
        768,
        design_width=1650,
        design_height=950,
        minimum_design_width=1380,
        minimum_design_height=820,
    )

    assert layout.width <= int(1366 * 0.96)
    assert layout.height <= int(768 * 0.92)
    assert 0.70 <= layout.scale <= 0.80
    assert layout.minimum_width <= layout.width
    assert layout.minimum_height <= layout.height


def test_responsive_layout_caps_growth_on_large_display():
    layout = calculate_responsive_layout(
        3840,
        2160,
        design_width=1650,
        design_height=950,
        minimum_design_width=1380,
        minimum_design_height=820,
    )

    assert layout.scale == pytest.approx(1.15)
    assert layout.width == round(1650 * 1.15)
    assert layout.height == round(950 * 1.15)


def test_field_calibration_loads_and_interpolates_positive_only_table(tmp_path):
    calibration_path = tmp_path / "hall_probe.csv"
    calibration_path.write_text(
        "Current (A),Field (mT)\n0,0\n0.1,12\n0.2,25\n",
        encoding="utf-8",
    )

    calibration = load_field_calibration(calibration_path)

    assert calibration.field_unit == "mT"
    assert calibration.convert(0.15) == pytest.approx(18.5)
    assert calibration.convert(-0.15) == pytest.approx(-18.5)
    assert calibration.convert(0.25) is None


def test_hysteresis_sequence_has_exact_loop_and_point_counts():
    config = SweepConfig(0.2, loops=2, points_per_loop=5, dwell_s=0.1)

    sequence = config.sequence

    assert len(sequence) == 10
    assert config.total_points == 10
    assert [point.current_A for point in sequence[:5]] == pytest.approx(
        (0.0, 0.1, 0.2, -0.2, 0.2)
    )
    assert [point.loop for point in sequence] == [1] * 5 + [2] * 5
    assert [point.point_in_loop for point in sequence[:5]] == [1, 2, 3, 4, 5]
    assert [point.branch for point in sequence[:5]] == [
        "initializing",
        "initializing",
        "initializing",
        "descending",
        "ascending",
    ]


def test_coercivity_uses_midpoint_crossings_of_both_branches():
    config = SweepConfig(0.2, loops=3, points_per_loop=201, dwell_s=0.0)
    fields = [point.current_A for point in config.sequence]
    branches = [point.branch for point in config.sequence]
    loops = [point.loop for point in config.sequence]
    signals = []
    for point in config.sequence:
        offset = 0.18 if point.branch == "ascending" else -0.18
        signals.append(0.0018 * math.tanh((point.current_A / 0.2 - offset) * 7.0))

    result = calculate_coercivity(fields, signals, branches, loops)

    assert result is not None
    assert result.midpoint_V == pytest.approx(0.0, abs=1e-7)
    assert result.descending_crossing == pytest.approx(-0.036, abs=2e-4)
    assert result.ascending_crossing == pytest.approx(0.036, abs=2e-4)
    assert result.coercive_field == pytest.approx(0.036, abs=2e-4)


def test_even_point_count_still_reaches_both_saturation_limits():
    config = SweepConfig(0.3, loops=1, points_per_loop=1000, dwell_s=0.0)

    currents = [point.current_A for point in config.sequence]

    assert len(currents) == 1000
    assert currents[0] == pytest.approx(0.0)
    assert max(currents) == pytest.approx(0.3)
    assert min(currents) == pytest.approx(-0.3)
    assert currents[-1] == pytest.approx(0.3)


def test_advanced_current_profile_uses_requested_start_minimum_and_maximum():
    config = SweepConfig(
        0.25,
        loops=1,
        points_per_loop=51,
        dwell_s=0.0,
        starting_current_A=-0.05,
        minimum_current_A=-0.15,
    )

    currents = [point.current_A for point in config.sequence]

    assert currents[0] == pytest.approx(-0.05)
    assert max(currents) == pytest.approx(0.25)
    assert min(currents) == pytest.approx(-0.15)
    assert currents[-1] == pytest.approx(0.25)


def test_tail_correction_removes_time_dependent_baseline():
    config = SweepConfig(0.2, loops=3, points_per_loop=101, dwell_s=0.0)
    currents = []
    truth = []
    drifted = []
    for index, point in enumerate(config.sequence):
        offset = 0.18 if point.branch == "ascending" else -0.18
        signal = 0.0018 * math.tanh((point.current_A / 0.2 - offset) * 7.0)
        currents.append(point.current_A)
        truth.append(signal)
        drifted.append(signal + 0.02 * index / (config.total_points - 1))

    corrected = correct_drift_from_tails(currents, drifted, 0.10)

    def centred_rmse(values):
        errors = [value - expected for value, expected in zip(values, truth)]
        mean_error = sum(errors) / len(errors)
        return math.sqrt(
            sum((error - mean_error) ** 2 for error in errors) / len(errors)
        )

    assert centred_rmse(corrected) < centred_rmse(drifted) * 0.05


def test_repeated_loop_correction_aligns_complete_loops():
    config = SweepConfig(0.2, loops=3, points_per_loop=101, dwell_s=0.0)
    currents = []
    voltages = []
    loop_numbers = []
    truth = []
    for index, point in enumerate(config.sequence):
        offset = 0.18 if point.branch == "ascending" else -0.18
        signal = 0.0018 * math.tanh((point.current_A / 0.2 - offset) * 7.0)
        currents.append(point.current_A)
        truth.append(signal)
        loop_numbers.append(point.loop)
        voltages.append(signal + 0.02 * index / (config.total_points - 1))

    corrected = correct_drift_from_repeated_loops(
        currents,
        voltages,
        loop_numbers,
        config.points_per_loop,
        10.0,
    )

    raw_errors = [raw - expected for raw, expected in zip(voltages, truth)]
    corrected_errors = [value - expected for value, expected in zip(corrected, truth)]
    raw_mean = sum(raw_errors) / len(raw_errors)
    corrected_mean = sum(corrected_errors) / len(corrected_errors)
    raw_rmse = math.sqrt(
        sum((error - raw_mean) ** 2 for error in raw_errors) / len(raw_errors)
    )
    corrected_rmse = math.sqrt(
        sum((error - corrected_mean) ** 2 for error in corrected_errors)
        / len(corrected_errors)
    )
    assert corrected_rmse < raw_rmse * 0.05


@pytest.mark.parametrize(
    "config",
    [
        SweepConfig(0.0, 1, 5, 0.1),
        SweepConfig(-0.1, 1, 5, 0.1),
        SweepConfig(0.2, 0, 5, 0.1),
        SweepConfig(0.2, 1, 2, 0.1),
        SweepConfig(0.2, 1, 5, -1.0),
        SweepConfig(math.inf, 1, 5, 0.1),
    ],
)
def test_invalid_sweeps_are_rejected(config):
    with pytest.raises(ValueError):
        config.validate()


def test_safe_filename_is_portable():
    assert safe_filename("  Sample A / 01  ") == "Sample_A___01"
    assert safe_filename("***") == "sample"


def test_frontend_state_json_is_written_atomically(tmp_path):
    target = tmp_path / "frontend_state.json"
    document = {
        "save_directory": str(tmp_path),
        "last_saved_file": str(tmp_path / "measurement.h5"),
    }

    write_json_atomic(target, document)

    assert json.loads(target.read_text(encoding="utf-8")) == document
    assert not target.with_suffix(".json.tmp").exists()


def test_hdf5_writer_appends_rows(tmp_path):
    h5py = pytest.importorskip("h5py")
    target = tmp_path / "measurement.h5"
    writer = Hdf5MeasurementWriter(
        target,
        metadata={"sample_name": "Sample A", "operator": "Operator 1"},
        sweep={"maximum_current_A": 0.2, "loops": 1, "points_per_loop": 5},
    )
    writer.append(
        {
            "time": "2026-11-24T12:00:00.000+05:30",
            "data_point": 1,
            "loop": 1,
            "point_in_loop": 1,
            "branch": "ascending",
            "current_with_polarity_A": -0.2,
            "voltage_measured_V": 0.001,
        }
    )
    writer.close("completed")

    with h5py.File(target, "r") as measurement:
        assert measurement.attrs["status"] == "completed"
        assert measurement.attrs["sample_name"] == "Sample A"
        assert measurement["sweep"].attrs["points_per_loop"] == 5
        assert measurement["data/data_point"][:].tolist() == [1]
        assert measurement["data/current_with_polarity_A"][:].tolist() == [-0.2]


def test_csv_writer_creates_excel_compatible_table(tmp_path):
    target = tmp_path / "measurement.csv"
    writer = CsvMeasurementWriter(
        target,
        metadata={"sample_name": "Sample A", "operator": "Operator 1"},
        sweep={"maximum_current_A": 0.2, "loops": 1, "points_per_loop": 5},
    )
    writer.append(
        {
            "time": "2026-11-24T12:00:00.000+05:30",
            "data_point": 1,
            "loop": 1,
            "point_in_loop": 1,
            "branch": "ascending",
            "current_with_polarity_A": -0.2,
            "voltage_measured_V": 0.001,
        }
    )
    writer.close("completed")

    contents = target.read_text(encoding="utf-8")
    assert contents.startswith("Status,completed")
    assert "sample_name,Sample A" in contents
    assert "Current (with polarity) (A)" in contents
    assert "2026-11-24T12:00:00.000+05:30,1,1,1,ascending,-0.2,0.001" in contents
