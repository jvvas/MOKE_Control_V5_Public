import sys
from pathlib import Path

import pytest


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from moke_control.backend_v3 import (
    MokeHardwareController,
    SafetyInterlockError,
    build_zero_origin_sequence,
)


class FakeSupply:
    max_current_A = 5.0

    def __init__(self, stuck_current_A=0.0):
        self.events = []
        self.connected = False
        self.current_A = 0.0
        self.output_enabled = False
        self.stuck_current_A = stuck_current_A

    def connect(self):
        self.connected = True
        self.events.append(("connect",))

    def identify(self):
        self.events.append(("identify",))
        return "Tektronix, PWS4305, TEST"

    def set_current(self, current_A):
        self.current_A = float(current_A)
        self.events.append(("set_current", self.current_A))

    def ramp_current(self, target_current_A, step_A=0.05, delay_s=0.2):
        self.current_A = float(target_current_A)
        self.events.append(("ramp_current", self.current_A))

    def output_on(self):
        self.output_enabled = True
        self.events.append(("output_on",))

    def output_off(self):
        self.output_enabled = False
        self.events.append(("output_off",))

    def measure_current(self):
        if not self.output_enabled:
            return self.stuck_current_A
        return self.current_A

    def measure_voltage(self):
        return self.current_A * 2.0 if self.output_enabled else 0.0

    def emergency_stop(self):
        self.current_A = 0.0
        self.output_enabled = False
        self.events.append(("emergency_stop",))

    def disconnect(self):
        self.output_off()
        self.connected = False
        self.events.append(("disconnect",))


class FakePico:
    def __init__(self, supply):
        self.supply = supply
        self.events = []

    def connect(self):
        self.events.append(("connect",))

    def firmware_version(self):
        return {"firmware": "test", "protocol": 1}

    def ping(self):
        self.events.append(("ping",))
        return {"message": "pong"}

    def set_polarity(self, polarity, *, current_is_zero=False):
        assert current_is_zero is True
        assert self.supply.output_enabled is False
        assert self.supply.current_A == pytest.approx(0.0)
        self.events.append(("polarity", polarity))
        return {"polarity": polarity}

    def abort(self):
        self.events.append(("abort",))

    def disconnect(self):
        self.events.append(("disconnect",))


class FakeLockin:
    def __init__(self):
        self.events = []

    def connect(self):
        self.events.append(("connect",))

    def identify(self):
        return "Anfatec USB LockIn 250 · test"

    def read_V(self):
        self.events.append(("read",))
        return {
            "X_V": 1.25,
            "Y_V": -0.5,
            "R_V": 1.3463,
            "theta_deg": 111.8,
            "status": 0x10002,
            "overload": True,
        }

    def disconnect(self):
        self.events.append(("disconnect",))


def make_controller(*, stuck_current_A=0.0):
    supply = FakeSupply(stuck_current_A=stuck_current_A)
    pico = FakePico(supply)
    controller = MokeHardwareController(supply, pico, sleep=lambda _seconds: None)
    return controller, supply, pico


def test_zero_origin_sequence_has_required_turning_points():
    sequence = build_zero_origin_sequence(0.2, loops=2, points_per_loop=5)

    assert len(sequence) == 10
    assert [point.current_A for point in sequence[:5]] == pytest.approx(
        [0.0, 0.1, 0.2, -0.2, 0.2]
    )
    assert [point.branch for point in sequence[:5]] == [
        "initializing",
        "initializing",
        "initializing",
        "descending",
        "ascending",
    ]
    assert sequence[5].current_A == pytest.approx(0.0)


def test_sequence_distributes_extra_points_and_keeps_exact_count():
    sequence = build_zero_origin_sequence(0.3, loops=1, points_per_loop=10)
    currents = [point.current_A for point in sequence]

    assert len(currents) == 10
    assert currents[0] == pytest.approx(0.0)
    assert max(currents) == pytest.approx(0.3)
    assert min(currents) == pytest.approx(-0.3)
    assert currents[-1] == pytest.approx(0.3)


def test_advanced_sequence_and_initial_ramp_use_requested_current_bounds():
    controller, supply, _pico = make_controller()
    controller.connect()
    readings = []

    controller.run_sweep(
        starting_current_A=0.05,
        maximum_current_A=0.2,
        minimum_current_A=-0.1,
        loops=1,
        points_per_loop=11,
        dwell_s=0.0,
        on_point=lambda _index, _total, reading: readings.append(reading),
    )

    currents = [reading.commanded_current_A for reading in readings]
    assert currents[0] == pytest.approx(0.05)
    assert max(currents) == pytest.approx(0.2)
    assert min(currents) == pytest.approx(-0.1)
    assert currents[-1] == pytest.approx(0.2)
    assert ("ramp_current", 0.05) in supply.events


def test_connect_is_passive_and_does_not_touch_output():
    controller, supply, pico = make_controller()

    status = controller.connect()

    assert status["connected"] is True
    assert supply.events == [("connect",), ("identify",)]
    assert pico.events == [("connect",), ("ping",)]


def test_optional_lockin_is_connected_read_and_returned_with_each_point():
    supply = FakeSupply()
    pico = FakePico(supply)
    lockin = FakeLockin()
    controller = MokeHardwareController(
        supply, pico, lockin=lockin, sleep=lambda _seconds: None
    )
    readings = []

    status = controller.connect()
    controller.run_sweep(
        maximum_current_A=0.2,
        loops=1,
        points_per_loop=5,
        dwell_s=0.0,
        on_point=lambda _index, _total, reading: readings.append(reading),
    )

    assert status["lockin"] == "Anfatec USB LockIn 250 · test"
    assert len(readings) == 5
    assert readings[0].lockin_x_V == pytest.approx(1.25)
    assert readings[0].lockin_y_V == pytest.approx(-0.5)
    assert readings[0].lockin_overload is True
    assert lockin.events.count(("read",)) == 5


def test_live_lockin_read_uses_connected_optional_instrument():
    supply = FakeSupply()
    pico = FakePico(supply)
    lockin = FakeLockin()
    controller = MokeHardwareController(
        supply, pico, lockin=lockin, sleep=lambda _seconds: None
    )
    controller.connect()

    values = controller.read_lockin()

    assert values["X_V"] == pytest.approx(1.25)
    assert values["theta_deg"] == pytest.approx(111.8)
    assert lockin.events[-1] == ("read",)


def test_sweep_switches_relay_only_at_zero_and_finishes_safe():
    controller, supply, pico = make_controller()
    controller.connect()
    readings = []

    controller.run_sweep(
        maximum_current_A=0.2,
        loops=1,
        points_per_loop=5,
        dwell_s=0.0,
        on_point=lambda index, total, reading: readings.append(
            (index, total, reading)
        ),
    )

    assert [reading.commanded_current_A for _, _, reading in readings] == pytest.approx(
        [0.0, 0.1, 0.2, -0.2, 0.2]
    )
    assert [reading.measured_current_A for _, _, reading in readings] == pytest.approx(
        [0.0, 0.1, 0.2, -0.2, 0.2]
    )
    assert ("polarity", "negative") in pico.events
    assert pico.events[-1] == ("polarity", "positive")
    assert supply.current_A == pytest.approx(0.0)
    assert supply.output_enabled is False
    assert controller.status()["polarity"] == "positive"


def test_nonzero_readback_blocks_relay_switching():
    controller, supply, _pico = make_controller(stuck_current_A=0.01)
    controller.connect()

    with pytest.raises(SafetyInterlockError, match="Relay switch blocked"):
        controller.run_sweep(
            maximum_current_A=0.2,
            loops=1,
            points_per_loop=5,
            dwell_s=0.0,
            on_point=lambda *_args: None,
        )

    assert supply.output_enabled is False


@pytest.mark.parametrize("points", [0, 1, 4])
def test_hardware_sequence_requires_all_five_turning_points(points):
    with pytest.raises(ValueError):
        build_zero_origin_sequence(0.2, loops=1, points_per_loop=points)
