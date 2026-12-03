import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from drivers.pico_serial import (  # noqa: E402
    PicoCommandError,
    PicoProtocolError,
    PicoSerial,
    PicoTimeoutError,
)


class FakeSerial:
    def __init__(self, responder=None, **settings):
        self.settings = settings
        self.responder = responder
        self.is_open = True
        self.writes = []
        self.responses = []
        self.reset_input_buffer_calls = 0

    def write(self, data):
        self.writes.append(data)
        if self.responder is not None:
            request = json.loads(data.decode("utf-8"))
            response = self.responder(request)
            if response is not None:
                if isinstance(response, bytes):
                    self.responses.append(response)
                else:
                    self.responses.append(
                        (json.dumps(response, separators=(",", ":")) + "\n").encode()
                    )
        return len(data)

    def flush(self):
        return None

    def readline(self):
        return self.responses.pop(0) if self.responses else b""

    def reset_input_buffer(self):
        self.reset_input_buffer_calls += 1
        self.responses.clear()

    def close(self):
        self.is_open = False


def successful_response(result=None):
    def responder(request):
        return {
            "protocol": request["protocol"],
            "id": request["id"],
            "ok": True,
            "result": result or {},
        }

    return responder


class PicoSerialTests(unittest.TestCase):
    def make_driver(self, responder, timeout_s=0.01):
        fake = FakeSerial(responder=responder)
        driver = PicoSerial(
            "TEST_PORT",
            timeout_s=timeout_s,
            serial_factory=lambda **settings: self._configure_fake(fake, settings),
        )
        driver.connect()
        return driver, fake

    @staticmethod
    def _configure_fake(fake, settings):
        fake.settings = settings
        return fake

    def test_connect_is_passive_and_disconnect_closes_port(self):
        driver, fake = self.make_driver(successful_response())
        self.assertEqual(fake.writes, [])
        self.assertEqual(fake.reset_input_buffer_calls, 1)
        self.assertTrue(driver.is_connected)
        driver.disconnect()
        self.assertFalse(driver.is_connected)

    def test_ping_uses_versioned_request_and_returns_result(self):
        driver, fake = self.make_driver(successful_response({"firmware": "test"}))
        result = driver.ping()
        request = json.loads(fake.writes[0].decode("utf-8"))
        self.assertEqual(request["protocol"], 1)
        self.assertEqual(request["id"], 1)
        self.assertEqual(request["command"], "system.ping")
        self.assertEqual(result, {"firmware": "test"})

    def test_move_steps_sends_explicit_parameters(self):
        driver, fake = self.make_driver(successful_response())
        driver.move_steps(-25, step_delay_ms=2.5)
        request = json.loads(fake.writes[0].decode("utf-8"))
        self.assertEqual(request["command"], "motor.move_steps")
        self.assertEqual(request["parameters"], {"steps": -25, "step_delay_ms": 2.5})

    def test_move_steps_allows_time_for_slow_motion(self):
        driver, fake = self.make_driver(None, timeout_s=2.0)
        driver._read_response = Mock(
            return_value={"protocol": 1, "id": 1, "ok": True, "result": {}}
        )
        driver.move_steps(-64, step_delay_ms=50.0)
        driver._read_response.assert_called_once_with(timeout_s=5.2)
        request = json.loads(fake.writes[0].decode("utf-8"))
        self.assertEqual(request["parameters"], {"steps": -64, "step_delay_ms": 50.0})

    def test_motor_status_is_read_only(self):
        driver, fake = self.make_driver(
            successful_response({"energized": False})
        )
        result = driver.motor_status()
        request = json.loads(fake.writes[0].decode("utf-8"))
        self.assertEqual(request["command"], "motor.status")
        self.assertEqual(request["parameters"], {})
        self.assertEqual(result, {"energized": False})

    def test_set_led_sends_explicit_boolean(self):
        driver, fake = self.make_driver(successful_response({"enabled": True}))
        result = driver.set_led(True)
        request = json.loads(fake.writes[0].decode("utf-8"))
        self.assertEqual(request["command"], "led.set")
        self.assertEqual(request["parameters"], {"enabled": True})
        self.assertEqual(result, {"enabled": True})

    def test_encoder_status_uses_read_only_command(self):
        driver, fake = self.make_driver(
            successful_response({"magnet_detected": True})
        )
        result = driver.encoder_status()
        request = json.loads(fake.writes[0].decode("utf-8"))
        self.assertEqual(request["command"], "encoder.status")
        self.assertEqual(request["parameters"], {})
        self.assertEqual(result, {"magnet_detected": True})

    def test_blink_led_sends_duration(self):
        driver, fake = self.make_driver(successful_response({"blinked": True}))
        driver.blink_led(750)
        request = json.loads(fake.writes[0].decode("utf-8"))
        self.assertEqual(request["command"], "led.blink")
        self.assertEqual(request["parameters"], {"duration_ms": 750})

    def test_failed_command_raises_typed_error(self):
        def responder(request):
            return {
                "protocol": 1,
                "id": request["id"],
                "ok": False,
                "error": {"code": "MOTOR_BUSY", "message": "Motor is busy"},
            }

        driver, _ = self.make_driver(responder)
        with self.assertRaises(PicoCommandError) as caught:
            driver.move_steps(10)
        self.assertEqual(caught.exception.code, "MOTOR_BUSY")

    def test_malformed_response_raises_protocol_error(self):
        driver, _ = self.make_driver(lambda request: b"not-json\n")
        with self.assertRaisesRegex(PicoProtocolError, "not-json"):
            driver.ping()

    def test_ping_ignores_micropython_startup_messages(self):
        driver, fake = self.make_driver(successful_response({"pong": True}))
        original_responder = fake.responder

        def responder_with_startup_messages(request):
            fake.responses.extend(
                [
                    b"\x04MPY: soft reboot\r\n",
                    b"raw REPL; CTRL-B to exit\r\n",
                    b"MicroPython v1.29.0 on 2026-08-24\r\n",
                    b'Type "help()" for more information.\r\n',
                ]
            )
            return original_responder(request)

        fake.responder = responder_with_startup_messages
        self.assertEqual(driver.ping(), {"pong": True})

    def test_no_response_raises_timeout(self):
        driver, _ = self.make_driver(lambda request: None, timeout_s=0.001)
        with self.assertRaises(PicoTimeoutError):
            driver.ping()

    def test_invalid_polarity_is_rejected_before_write(self):
        driver, fake = self.make_driver(successful_response())
        with self.assertRaises(ValueError):
            driver.set_polarity("off")
        self.assertEqual(fake.writes, [])

    def test_relay_switch_requires_zero_current_confirmation(self):
        driver, fake = self.make_driver(successful_response())
        with self.assertRaises(ValueError):
            driver.set_polarity("negative")
        self.assertEqual(fake.writes, [])

    def test_relay_switch_sends_explicit_interlock(self):
        driver, fake = self.make_driver(
            successful_response({"polarity": "negative"})
        )
        result = driver.set_polarity("negative", current_is_zero=True)
        request = json.loads(fake.writes[0].decode("utf-8"))
        self.assertEqual(request["command"], "relay.set_polarity")
        self.assertEqual(
            request["parameters"],
            {"polarity": "negative", "current_is_zero": True},
        )
        self.assertEqual(result, {"polarity": "negative"})

    def test_relay_status_is_read_only(self):
        driver, fake = self.make_driver(
            successful_response({"initialized": False})
        )
        result = driver.relay_status()
        request = json.loads(fake.writes[0].decode("utf-8"))
        self.assertEqual(request["command"], "relay.status")
        self.assertEqual(request["parameters"], {})
        self.assertEqual(result, {"initialized": False})


if __name__ == "__main__":
    unittest.main()
