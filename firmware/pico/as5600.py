"""Passive MicroPython driver for the AS5600 magnetic angle sensor."""


class AS5600:
    """Read-only AS5600 interface using an injected MicroPython I2C object."""

    DEFAULT_ADDRESS = 0x36

    REG_STATUS = 0x0B
    REG_RAW_ANGLE = 0x0C
    REG_ANGLE = 0x0E
    REG_AGC = 0x1A
    REG_MAGNITUDE = 0x1B

    STATUS_MAGNET_DETECTED = 0x20
    STATUS_MAGNET_TOO_WEAK = 0x10
    STATUS_MAGNET_TOO_STRONG = 0x08

    COUNTS_PER_ROTATION = 4096

    def __init__(self, i2c, address=DEFAULT_ADDRESS):
        if not 0 <= address <= 0x7F:
            raise ValueError("I2C address must be a 7-bit address")
        self.i2c = i2c
        self.address = address

    def is_present(self):
        """Return whether the configured address appears on the I2C bus."""

        return self.address in self.i2c.scan()

    def _read_u8(self, register):
        return self.i2c.readfrom_mem(self.address, register, 1)[0]

    def _read_u12(self, register):
        data = self.i2c.readfrom_mem(self.address, register, 2)
        return ((data[0] & 0x0F) << 8) | data[1]

    def read_raw_angle(self):
        """Return the unscaled 12-bit angle in the range 0 to 4095."""

        return self._read_u12(self.REG_RAW_ANGLE)

    @classmethod
    def raw_to_degrees(cls, raw_angle):
        if not 0 <= raw_angle < cls.COUNTS_PER_ROTATION:
            raise ValueError("raw_angle must be between 0 and 4095")
        return raw_angle * 360.0 / cls.COUNTS_PER_ROTATION

    def read_angle_degrees(self):
        return self.raw_to_degrees(self.read_raw_angle())

    def read_status(self):
        status = self._read_u8(self.REG_STATUS)
        return {
            "raw_status": status,
            "magnet_detected": bool(status & self.STATUS_MAGNET_DETECTED),
            "magnet_too_weak": bool(status & self.STATUS_MAGNET_TOO_WEAK),
            "magnet_too_strong": bool(status & self.STATUS_MAGNET_TOO_STRONG),
        }

    def read_agc(self):
        return self._read_u8(self.REG_AGC)

    def read_magnitude(self):
        return self._read_u12(self.REG_MAGNITUDE)

    def read_sample(self):
        """Return raw angle, degrees, and unmodified diagnostic readings."""

        raw_angle = self.read_raw_angle()
        sample = {
            "raw": raw_angle,
            "degrees": self.raw_to_degrees(raw_angle),
            "agc": self.read_agc(),
            "magnitude": self.read_magnitude(),
        }
        sample.update(self.read_status())
        return sample
