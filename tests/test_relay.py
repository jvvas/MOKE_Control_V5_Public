from pathlib import Path
import sys
import unittest


FIRMWARE_DIR = Path(__file__).resolve().parents[1] / "firmware" / "pico"
sys.path.insert(0, str(FIRMWARE_DIR))

from relay import PolarityRelay  # noqa: E402


class FakePin:
    def __init__(self, name, events, initial=0):
        self.name = name
        self.events = events
        self.level = initial

    def value(self, level=None):
        if level is None:
            return self.level
        self.level = int(level)
        self.events.append((self.name, self.level))


class PolarityRelayTests(unittest.TestCase):
    def make_relay(self):
        events = []
        polarity_pin = FakePin("blue", events, initial=1)
        low_pin = FakePin("yellow", events, initial=1)
        return PolarityRelay(polarity_pin, low_pin), events

    def test_construction_is_passive(self):
        relay, events = self.make_relay()
        self.assertEqual(events, [])
        self.assertFalse(relay.initialized)
        self.assertIsNone(relay.polarity)

    def test_initialize_drives_yellow_low_before_blue(self):
        relay, events = self.make_relay()
        result = relay.initialize()
        self.assertEqual(events, [("yellow", 0), ("blue", 0)])
        self.assertEqual(result["polarity"], "positive")
        self.assertEqual(result["low_level"], 0)

    def test_negative_sets_only_blue_high_after_yellow_low(self):
        relay, events = self.make_relay()
        relay.initialize()
        events.clear()
        result = relay.set_polarity("negative")
        self.assertEqual(events, [("yellow", 0), ("blue", 1)])
        self.assertEqual(result["polarity"], "negative")

    def test_positive_sets_both_lines_low(self):
        relay, events = self.make_relay()
        relay.initialize()
        relay.set_polarity("negative")
        events.clear()
        result = relay.set_polarity("positive")
        self.assertEqual(events, [("yellow", 0), ("blue", 0)])
        self.assertEqual(result["polarity"], "positive")

    def test_switching_requires_explicit_initialization(self):
        relay, events = self.make_relay()
        with self.assertRaises(RuntimeError):
            relay.set_polarity("negative")
        self.assertEqual(events, [])

    def test_invalid_polarity_is_rejected_without_gpio_write(self):
        relay, events = self.make_relay()
        relay.initialize()
        events.clear()
        with self.assertRaises(ValueError):
            relay.set_polarity("off")
        self.assertEqual(events, [])


if __name__ == "__main__":
    unittest.main()
