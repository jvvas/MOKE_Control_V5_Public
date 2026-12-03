from datetime import datetime
from pathlib import Path
from queue import Queue
import sys
import threading
import time


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from drivers.angular_stage import PhiReading
from moke_control.backend_v3 import HardwareReading, build_zero_origin_sequence
from moke_control.frontend import SweepConfig
from moke_control.frontend_v2 import AngularScanConfig
from moke_control.backend_v5 import PhiCalibrationAcquisitionPoint
from moke_control.frontend_v5 import MokeFrontendV5


class FakeVariable:
    def __init__(self):
        self.value = ""

    def set(self, value):
        self.value = value


class FakeProgress:
    def __init__(self):
        self.options = {}

    def configure(self, **options):
        self.options.update(options)


def phi_reading(phi):
    return PhiReading(
        measured_at_s=time.time(),
        raw_angle_deg=160.0 + phi / 10.0,
        sensor_relative_phi_deg=phi,
        magnitude=50,
        agc=64,
        raw_angle_count=None,
        magnet_detected=True,
        magnet_too_weak=False,
        magnet_too_strong=False,
        commanded_steps=round(phi * 12_288 / 360),
        nominal_commanded_phi_deg=phi,
        calibrated_phi_deg=phi,
        calibration_distance=0.01,
    )


class FakeAngularController:
    def __init__(self):
        self.events = []

    def set_phi_zero(self):
        self.events.append(("zero",))
        return phi_reading(0.0)

    def quick_calibrate_phi_zero(self):
        self.events.append(("quick_zero",))
        return phi_reading(0.0)

    def move_stage_to_phi(self, target, **_kwargs):
        self.events.append(("move", target))
        return phi_reading(target)

    def run_sweep(self, *, maximum_current_A, loops, points_per_loop, on_point, **_kwargs):
        self.events.append(("sweep", maximum_current_A))
        sequence = build_zero_origin_sequence(
            maximum_current_A, loops, points_per_loop
        )
        for index, point in enumerate(sequence, start=1):
            on_point(
                index,
                len(sequence),
                HardwareReading(
                    point=point,
                    measured_at=datetime.now().astimezone(),
                    polarity="negative" if point.current_A < 0 else "positive",
                    commanded_current_A=point.current_A,
                    measured_current_A=point.current_A,
                    measured_voltage_V=point.current_A,
                    lockin_x_V=point.current_A,
                    lockin_y_V=0.0,
                    lockin_r_V=abs(point.current_A),
                    lockin_theta_deg=0.0,
                    lockin_status=0,
                    lockin_overload=False,
                ),
            )

    def safe_stop(self):
        self.events.append(("safe_stop",))


def test_hardware_angular_worker_moves_and_sweeps_at_every_angle():
    frontend = object.__new__(MokeFrontendV5)
    frontend.hardware_controller = FakeAngularController()
    frontend._angular_events = Queue()
    frontend._abort = threading.Event()
    frontend._wait_if_paused = lambda: True
    frontend.calibration = None
    frontend._angular_correct_drift = False
    frontend._angular_smoothing_percent = 10.0
    sweep = SweepConfig(0.2, loops=1, points_per_loop=5, dwell_s=0.0)
    angular = AngularScanConfig(0.0, 10.0, 3, 0.0, "known zero")

    frontend._run_hardware_angular_scan(
        sweep, angular, 75.0, preflight_required=False
    )

    controller_events = frontend.hardware_controller.events
    assert [event for event in controller_events if event[0] == "move"] == [
        ("move", 0.0),
        ("move", 5.0),
        ("move", 10.0),
    ]
    assert len([event for event in controller_events if event[0] == "sweep"]) == 3
    queued = []
    while not frontend._angular_events.empty():
        queued.append(frontend._angular_events.get_nowait()[0])
    assert queued[0] == "hardware_preflight_reused"
    assert queued.count("hardware_rotation_start") == 3
    assert queued.count("hardware_point") == 15
    assert queued.count("hardware_angle_complete") == 3
    assert queued[-1] == "hardware_complete"


def test_detailed_calibration_sample_updates_shared_progress_status():
    frontend = object.__new__(MokeFrontendV5)
    frontend._calibration_events = Queue()
    frontend._calibration_requested_revolutions = 2
    frontend._calibration_last_percent = 0.0
    frontend.progress = FakeProgress()
    frontend.progress_text = FakeVariable()
    frontend.rotation_stage_feedback = FakeVariable()
    frontend.current_angle_status = FakeVariable()
    frontend.after = lambda *_args: None
    sample = PhiCalibrationAcquisitionPoint(
        index=96,
        total=192,
        travel_phi_deg=360.0,
        revolution=2,
        reading=phi_reading(360.0),
    )
    frontend._calibration_events.put(("sample", sample))

    frontend._poll_calibration_events()

    assert frontend.progress.options["value"] == 50.0
    assert "Calibration 50.0%" in frontend.progress_text.value
    assert "revolution 2/2" in frontend.progress_text.value
    assert "raw angle" in frontend.progress_text.value
    assert "magnitude 50" in frontend.progress_text.value


def test_abort_control_cancels_detailed_calibration_worker():
    frontend = object.__new__(MokeFrontendV5)
    frontend._calibration_scan_active = True
    frontend._abort = threading.Event()
    frontend.abort_button = FakeProgress()
    frontend.progress_text = FakeVariable()
    frontend.rotation_stage_feedback = FakeVariable()
    messages = []
    frontend._log = messages.append

    frontend._abort_sweep()

    assert frontend._abort.is_set()
    assert frontend.abort_button.options["state"] == "disabled"
    assert "abort requested" in frontend.progress_text.value.lower()
    assert messages


def test_alignment_sample_updates_progress_and_rotation_feedback():
    frontend = object.__new__(MokeFrontendV5)
    frontend._calibration_events = Queue()
    frontend.progress = FakeProgress()
    frontend.progress_text = FakeVariable()
    frontend.rotation_stage_feedback = FakeVariable()
    shown = []
    frontend._show_phi = shown.append
    frontend.after = lambda *_args: None
    sample = PhiCalibrationAcquisitionPoint(
        index=192,
        total=384,
        travel_phi_deg=180.0,
        revolution=1,
        reading=phi_reading(180.0),
    )
    frontend._calibration_events.put(("alignment_sample", sample))

    frontend._poll_calibration_events()

    assert frontend.progress.options["value"] == 50.0
    assert "Alignment rotation 50.0%" in frontend.progress_text.value
    assert "180.0°/360°" in frontend.rotation_stage_feedback.value
    assert shown == [sample.reading]


def test_abort_control_cancels_fast_alignment_worker():
    frontend = object.__new__(MokeFrontendV5)
    frontend._calibration_scan_active = False
    frontend._signal_check_active = False
    frontend._alignment_active = True
    frontend._abort = threading.Event()
    frontend.abort_button = FakeProgress()
    frontend.progress_text = FakeVariable()
    frontend.rotation_stage_feedback = FakeVariable()
    messages = []
    frontend._log = messages.append

    frontend._abort_sweep()

    assert frontend._abort.is_set()
    assert frontend.abort_button.options["state"] == "disabled"
    assert "Alignment abort requested" in frontend.progress_text.value
    assert messages
