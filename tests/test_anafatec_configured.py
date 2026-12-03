from pathlib import Path
import sys
from types import SimpleNamespace


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from drivers import anafatec_usblockin250 as driver


class FakeDevice:
    def __init__(self):
        self.calls = []
        self.closed = False

    def __getattr__(self, name):
        if name.startswith("SetLockIn"):
            return lambda value: self.calls.append((name, value))
        raise AttributeError(name)

    def close(self):
        self.closed = True


def test_connect_applies_the_previous_ui_configuration(monkeypatch):
    device = FakeDevice()
    monkeypatch.setattr(
        driver,
        "LockIn_IOCTL",
        SimpleNamespace(LockIn=lambda: device),
    )
    lockin = driver.AnafatecLockIn250(simulation=False)

    lockin.connect()

    assert device.calls == [
        ("SetLockInPllOn", 1),
        ("SetLockInTimeConst", 12),
        ("SetLockInRollOff", 2),
        ("SetLockInHardGain", 1),
        ("SetLockInCoupling", 1),
        ("SetLockInPhase", 0),
        ("SetLockInHarm", 1),
    ]
    lockin.disconnect()
    assert device.closed is True


def test_selected_filter_and_dynamic_settings_are_sent_on_connect(monkeypatch):
    device = FakeDevice()
    monkeypatch.setattr(
        driver,
        "LockIn_IOCTL",
        SimpleNamespace(LockIn=lambda: device),
    )
    lockin = driver.AnafatecLockIn250(
        simulation=False,
        time_constant_index=15,
        roll_off_index=1,
        hard_gain=10,
        reference_mode=1,
    )

    lockin.connect()

    assert ("SetLockInPllOn", 1) in device.calls
    assert ("SetLockInTimeConst", 15) in device.calls
    assert ("SetLockInRollOff", 1) in device.calls
    assert ("SetLockInHardGain", 10) in device.calls
