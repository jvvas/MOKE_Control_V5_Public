"""Template for optional MOKE post-processing.

Select a copy of this file in the application's Data storage panel. The
function runs automatically after a measurement file closes successfully.
"""

from pathlib import Path


def process_measurement(data_path: Path) -> str:
    """Process one completed .csv or .h5 measurement.

    Add the analysis method here. Sidecar outputs should be written beside
    ``data_path`` so the original raw measurement remains unchanged.
    """

    return f"Processing hook received {data_path.name}"
