"""ULN2003 driver for a four-phase 28BYJ-48 stepper motor."""


class ULN2003Stepper:
    """Drive a 28BYJ-48 through four ordered ULN2003 inputs."""

    HALF_STEP_SEQUENCE = (
        (1, 0, 0, 0),
        (1, 1, 0, 0),
        (0, 1, 0, 0),
        (0, 1, 1, 0),
        (0, 0, 1, 0),
        (0, 0, 1, 1),
        (0, 0, 0, 1),
        (1, 0, 0, 1),
    )

    def __init__(self, pins, sleep_us, default_step_delay_ms=2.0):
        if len(pins) != 4:
            raise ValueError("exactly four ordered IN1-IN4 pins are required")
        if default_step_delay_ms <= 0:
            raise ValueError("default_step_delay_ms must be positive")

        self.pins = tuple(pins)
        self.sleep_us = sleep_us
        self.default_step_delay_ms = float(default_step_delay_ms)
        self._phase_index = None
        self._position_steps = 0
        self._energized = False
        self.release()

    def _write_phase(self, phase):
        for pin, level in zip(self.pins, phase):
            pin.value(level)
        self._energized = any(phase)

    def release(self):
        """Drive all ULN2003 inputs LOW so no motor coil is energized."""

        self._write_phase((0, 0, 0, 0))
        return self.status()

    def move_steps(self, steps, step_delay_ms=None):
        """Move a signed number of half-steps and then release all coils."""

        if isinstance(steps, bool) or not isinstance(steps, int):
            raise TypeError("steps must be an integer")

        delay_ms = (
            self.default_step_delay_ms
            if step_delay_ms is None
            else step_delay_ms
        )
        if isinstance(delay_ms, bool) or not isinstance(delay_ms, (int, float)):
            raise TypeError("step_delay_ms must be a number")
        if delay_ms <= 0:
            raise ValueError("step_delay_ms must be positive")

        direction = 1 if steps >= 0 else -1
        delay_us = max(1, int(float(delay_ms) * 1000))

        try:
            for _ in range(abs(steps)):
                if self._phase_index is None:
                    self._phase_index = 0 if direction > 0 else 7
                else:
                    self._phase_index = (
                        self._phase_index + direction
                    ) % len(self.HALF_STEP_SEQUENCE)
                self._write_phase(self.HALF_STEP_SEQUENCE[self._phase_index])
                self.sleep_us(delay_us)
                self._position_steps += direction
        finally:
            self.release()

        result = self.status()
        result["moved_steps"] = steps
        result["step_delay_ms"] = float(delay_ms)
        return result

    def status(self):
        """Return commanded state without changing GPIO."""

        return {
            "energized": self._energized,
            "phase_index": self._phase_index,
            "position_steps": self._position_steps,
            "levels": [int(pin.value()) for pin in self.pins],
        }
