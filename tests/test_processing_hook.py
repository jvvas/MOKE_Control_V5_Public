from pathlib import Path
import sys

import pytest


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from moke_control.processing_hook import (
    ProcessingScriptError,
    execute_processing_script,
    validate_processing_script,
)


def test_processing_hook_receives_completed_measurement_path(tmp_path):
    data_path = tmp_path / "measurement.csv"
    data_path.write_text("Status,completed\n", encoding="utf-8")
    script_path = tmp_path / "processor.py"
    script_path.write_text(
        "from pathlib import Path\n"
        "def process_measurement(data_path: Path):\n"
        "    output = data_path.with_suffix('.processed.txt')\n"
        "    output.write_text(data_path.name, encoding='utf-8')\n"
        "    return output.name\n",
        encoding="utf-8",
    )

    assert validate_processing_script(script_path) == script_path.resolve()
    assert execute_processing_script(script_path, data_path) == "measurement.processed.txt"
    assert (tmp_path / "measurement.processed.txt").read_text(
        encoding="utf-8"
    ) == "measurement.csv"


def test_processing_hook_requires_named_entry_point(tmp_path):
    script_path = tmp_path / "processor.py"
    script_path.write_text("def other_name(data_path):\n    pass\n", encoding="utf-8")

    with pytest.raises(ProcessingScriptError, match="process_measurement"):
        validate_processing_script(script_path)
