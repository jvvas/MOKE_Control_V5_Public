from pathlib import Path
import sys
import unittest


FIRMWARE_DIR = Path(__file__).resolve().parents[1] / "firmware" / "pico"
sys.path.insert(0, str(FIRMWARE_DIR))

from as5600 import AS5600  # noqa: E402


class FakeI2C:
    def __init__(self, registers=None, devices=None):
        self.registers = registers or {}
        self.devices = devices if devices is not None else [AS5600.DEFAULT_ADDRESS]

    def scan(self):
        return list(self.devices)

    def readfrom_mem(self, address, register, length):
        data = self.registers[register]
        if isinstance(data, int):
            data = bytes([data])
        self.assert_length(data, length)
        return data

    @staticmethod
    def assert_length(data, length):
        if len(data) != length:
            raise AssertionError("Fake register length does not match read")


class AS5600Tests(unittest.TestCase):
    def test_presence_uses_standard_address(self):
        self.assertTrue(AS5600(FakeI2C()).is_present())
        self.assertFalse(AS5600(FakeI2C(devices=[])).is_present())

    def test_raw_angle_masks_high_nibble(self):
        sensor = AS5600(FakeI2C({AS5600.REG_RAW_ANGLE: bytes([0xFA, 0xBC])}))
        self.assertEqual(sensor.read_raw_angle(), 0xABC)

    def test_degree_conversion_preserves_full_resolution(self):
        self.assertEqual(AS5600.raw_to_degrees(0), 0.0)
        self.assertEqual(AS5600.raw_to_degrees(2048), 180.0)
        self.assertAlmostEqual(AS5600.raw_to_degrees(4095), 359.912109375)

    def test_status_bits_are_reported_individually(self):
        sensor = AS5600(FakeI2C({AS5600.REG_STATUS: 0x30}))
        self.assertEqual(
            sensor.read_status(),
            {
                "raw_status": 0x30,
                "magnet_detected": True,
                "magnet_too_weak": True,
                "magnet_too_strong": False,
            },
        )

    def test_sample_includes_raw_and_diagnostics(self):
        sensor = AS5600(
            FakeI2C(
                {
                    AS5600.REG_RAW_ANGLE: bytes([0x08, 0x00]),
                    AS5600.REG_AGC: 64,
                    AS5600.REG_MAGNITUDE: bytes([0x07, 0x6C]),
                    AS5600.REG_STATUS: 0x20,
                }
            )
        )
        sample = sensor.read_sample()
        self.assertEqual(sample["raw"], 2048)
        self.assertEqual(sample["degrees"], 180.0)
        self.assertEqual(sample["agc"], 64)
        self.assertEqual(sample["magnitude"], 1900)
        self.assertTrue(sample["magnet_detected"])


if __name__ == "__main__":
    unittest.main()
