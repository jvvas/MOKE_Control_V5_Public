"""Launch MOKE Control V5 with automated hardware angular scans."""

from pathlib import Path
import sys


PROJECT_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from moke_control.frontend_v5 import run


if __name__ == "__main__":
    run()
