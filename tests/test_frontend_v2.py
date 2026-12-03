import sys
from pathlib import Path

import pytest


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from moke_control.frontend_v2 import AngularScanConfig


def test_angular_scan_angles_include_both_endpoints():
    config = AngularScanConfig(0.0, 180.0, 37, 0.5, "Sample edge")

    config.validate()

    assert config.step_deg == pytest.approx(5.0)
    assert config.angles[0] == pytest.approx(0.0)
    assert config.angles[-1] == pytest.approx(180.0)
    assert len(config.angles) == 37


@pytest.mark.parametrize(
    "config",
    [
        AngularScanConfig(0.0, 180.0, 0, 0.5, "Sample edge"),
        AngularScanConfig(0.0, 0.0, 2, 0.5, "Sample edge"),
        AngularScanConfig(0.0, 180.0, 37, -0.1, "Sample edge"),
        AngularScanConfig(0.0, 180.0, 37, 0.5, ""),
    ],
)
def test_invalid_angular_scan_settings_are_rejected(config):
    with pytest.raises(ValueError):
        config.validate()
