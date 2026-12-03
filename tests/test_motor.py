from pathlib import Path
import sys
import unittest


FIRMWARE_DIR = Path(__file__).resolve().parents[1] / "firmware" / "pico"
sys.path.insert(0, str(FIRMWARE_DIR))

from motor import ULN2003Stepper  # noqa: E402


class FakePin:
    def __init__(self, name, events, initial=1):
        self.name = name
        self.events = events
        self.level = initial

    def value(self, level=None):
        if level is None:
            return self.level
        self.level = int(level)
        self.events.append((self.name, self.level))


class ULN2003StepperTests(unittest.TestCase):
    def make_motor(self):
        events = []
        delays = []
        pins = [FakePin(f"in{index}", events) for index in range(1, 5)]
        motor = ULN2003Stepper(pins, delays.append)
        return motor, pins, events, delays

    def test_initialization_drives_all_inputs_low(self):
        motor, pins, events, _ = self.make_motor()
        self.assertEqual([pin.level for pin in pins], [0, 0, 0, 0])
        self.assertEqual(events[-4:], [("in1", 0), ("in2", 0), ("in3", 0), ("in4", 0)])
        self.assertFalse(motor.status()["energized"])

    def test_forward_move_uses_half_steps_then_releases(self):
        motor, pins, events, delays = self.make_motor()
        events.clear()
        result = motor.move_steps(2, 2.5)
        self.assertEqual(
            events[:8],
            [
                ("in1", 1), ("in2", 0), ("in3", 0), ("in4", 0),
                ("in1", 1), ("in2", 1), ("in3", 0), ("in4", 0),
            ],
        )
        self.assertEqual(delays, [2500, 2500])
        self.assertEqual([pin.level for pin in pins], [0, 0, 0, 0])
        self.assertEqual(result["moved_steps"], 2)
        self.assertEqual(result["position_steps"], 2)
        self.assertFalse(result["energized"])

    def test_reverse_move_uses_reverse_sequence(self):
        motor, _, events, _ = self.make_motor()
        events.clear()
        result = motor.move_steps(-2)
        self.assertEqual(events[:4], [("in1", 1), ("in2", 0), ("in3", 0), ("in4", 1)])
        self.assertEqual(events[4:8], [("in1", 0), ("in2", 0), ("in3", 0), ("in4", 1)])
        self.assertEqual(result["position_steps"], -2)

    def test_release_happens_when_delay_raises(self):
        events = []
        pins = [FakePin(f"in{index}", events) for index in range(1, 5)]

        def failing_sleep(_):
            raise RuntimeError("test failure")

        motor = ULN2003Stepper(pins, failing_sleep)
        with self.assertRaises(RuntimeError):
            motor.move_steps(1)
        self.assertEqual([pin.level for pin in pins], [0, 0, 0, 0])

    def test_invalid_inputs_do_not_energize_motor(self):
        motor, pins, _, _ = self.make_motor()
        for steps in (True, 1.5, "1"):
            with self.assertRaises(TypeError):
                motor.move_steps(steps)
        with self.assertRaises(ValueError):
            motor.move_steps(1, 0)
        self.assertEqual([pin.level for pin in pins], [0, 0, 0, 0])


if __name__ == "__main__":
    unittest.main()
