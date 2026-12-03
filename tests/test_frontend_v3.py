from pathlib import Path
import sys


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from moke_control.frontend_v3 import MokeFrontendV3


def test_live_lockin_summary_contains_all_four_components():
    summary = MokeFrontendV3._format_lockin_live(
        {
            "X_V": 0.00125,
            "Y_V": -0.0025,
            "R_V": 0.002795,
            "theta_deg": 153.435,
            "overload": False,
        }
    )

    assert "X +0.00125 V" in summary
    assert "Y -0.0025 V" in summary
    assert "R 0.002795 V" in summary
    assert "θ +153.435°" in summary
