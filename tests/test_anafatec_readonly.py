import math

import pytest

from drivers.anafatec_readonly import (
    AnafatecDriverError,
    AnafatecReadOnlyLockIn250,
)


class FakeTransport:
    def __init__(self):
        self.opened = False
        self.closed = False

    def open(self):
        self.opened = True

    def read_xy_raw(self):
        return (3, 4)

    def read_status(self):
        return 0x10002

    def read_registry_double(self, value_name):
        assert value_name == "ADScale0"
        return 0.5

    def close(self):
        self.closed = True


def test_passive_reader_scales_one_xy_sample_and_status():
    transport = FakeTransport()
    lockin = AnafatecReadOnlyLockIn250("TEST_SERIAL", transport=transport)

    identity = lockin.connect()
    reading = lockin.read()
    lockin.disconnect()

    assert transport.opened
    assert transport.closed
    assert "read-only" in identity
    assert reading.x_V == pytest.approx(1.5)
    assert reading.y_V == pytest.approx(2.0)
    assert reading.r_V == pytest.approx(2.5)
    assert reading.theta_deg == pytest.approx(math.degrees(math.atan2(3, 4)))
    assert reading.overload is True
    assert reading.usb_lockin is True


def test_read_requires_connection():
    lockin = AnafatecReadOnlyLockIn250(transport=FakeTransport())

    with pytest.raises(AnafatecDriverError):
        lockin.read()
