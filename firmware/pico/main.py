"""Minimal MOKE 2.0 command server for Raspberry Pi Pico MicroPython."""

import json
import sys
import time
from machine import I2C, Pin

from as5600 import AS5600
from motor import ULN2003Stepper
from relay import PolarityRelay


PROTOCOL_VERSION = 1
FIRMWARE_VERSION = "0.3.0"
MAX_BLINK_DURATION_MS = 10_000
MOTOR_GPIOS = (2, 3, 4, 5)
MOTOR_DEFAULT_STEP_DELAY_MS = 2.0
RELAY_POLARITY_GPIO = 14
RELAY_LOW_GPIO = 15


def create_onboard_led():
    """Create the onboard LED output on current and older Pico firmware."""

    try:
        return Pin("LED", Pin.OUT)
    except (TypeError, ValueError):
        return Pin(25, Pin.OUT)


led = create_onboard_led()
led.off()

i2c = I2C(0, sda=Pin(8), scl=Pin(9), freq=400_000)
encoder = AS5600(i2c)
motor = ULN2003Stepper(
    [Pin(gpio, Pin.OUT, value=0) for gpio in MOTOR_GPIOS],
    time.sleep_us,
    MOTOR_DEFAULT_STEP_DELAY_MS,
)
relay = None


def get_relay():
    """Lazily configure relay GPIO only after an explicit relay command."""

    global relay
    if relay is None:
        # Configure the fixed LOW line first to avoid a transient invalid state.
        low_pin = Pin(RELAY_LOW_GPIO, Pin.OUT, value=0)
        polarity_pin = Pin(RELAY_POLARITY_GPIO, Pin.OUT, value=0)
        relay = PolarityRelay(polarity_pin, low_pin)
        relay.initialize()
    return relay


def success(request_id, result=None):
    return {
        "protocol": PROTOCOL_VERSION,
        "id": request_id,
        "ok": True,
        "result": result or {},
    }


def failure(request_id, code, message):
    return {
        "protocol": PROTOCOL_VERSION,
        "id": request_id,
        "ok": False,
        "error": {"code": code, "message": message},
    }


def handle_request(request):
    request_id = request.get("id")
    if request.get("protocol") != PROTOCOL_VERSION:
        return failure(request_id, "PROTOCOL_MISMATCH", "Unsupported protocol version")
    if not isinstance(request_id, int) or request_id < 1:
        return failure(request_id, "INVALID_ID", "Request ID must be a positive integer")

    command = request.get("command")
    parameters = request.get("parameters", {})
    if not isinstance(parameters, dict):
        return failure(request_id, "INVALID_PARAMETERS", "Parameters must be an object")

    if command == "system.ping":
        return success(request_id, {"message": "pong"})

    if command == "system.version":
        return success(
            request_id,
            {"firmware": FIRMWARE_VERSION, "protocol": PROTOCOL_VERSION},
        )

    if command == "system.status":
        return success(
            request_id,
            {
                "led": bool(led.value()),
                "motor": motor.status(),
                "encoder": "present" if encoder.is_present() else "not_detected",
                "relay": "not_initialized" if relay is None else relay.polarity,
            },
        )

    if command == "system.abort":
        led.off()
        motor.release()
        return success(request_id, {"aborted": True, "motor_released": True})

    if command == "led.set":
        enabled = parameters.get("enabled")
        if not isinstance(enabled, bool):
            return failure(request_id, "INVALID_LED_STATE", "enabled must be boolean")
        led.value(1 if enabled else 0)
        return success(request_id, {"enabled": bool(led.value())})

    if command == "led.blink":
        duration_ms = parameters.get("duration_ms", 500)
        if (
            isinstance(duration_ms, bool)
            or not isinstance(duration_ms, int)
            or not 1 <= duration_ms <= MAX_BLINK_DURATION_MS
        ):
            return failure(
                request_id,
                "INVALID_DURATION",
                "duration_ms must be an integer between 1 and 10000",
            )
        led.on()
        time.sleep_ms(duration_ms)
        led.off()
        return success(request_id, {"blinked": True, "duration_ms": duration_ms})

    if command == "encoder.status":
        if not encoder.is_present():
            return failure(request_id, "ENCODER_NOT_FOUND", "AS5600 was not detected")
        try:
            status = encoder.read_status()
            status["agc"] = encoder.read_agc()
            status["magnitude"] = encoder.read_magnitude()
            return success(request_id, status)
        except OSError:
            return failure(request_id, "ENCODER_IO_ERROR", "AS5600 I2C read failed")

    if command == "encoder.read":
        if not encoder.is_present():
            return failure(request_id, "ENCODER_NOT_FOUND", "AS5600 was not detected")
        try:
            return success(request_id, encoder.read_sample())
        except OSError:
            return failure(request_id, "ENCODER_IO_ERROR", "AS5600 I2C read failed")

    if command == "motor.status":
        return success(request_id, motor.status())

    if command == "motor.move_steps":
        steps = parameters.get("steps")
        step_delay_ms = parameters.get(
            "step_delay_ms", MOTOR_DEFAULT_STEP_DELAY_MS
        )
        if isinstance(steps, bool) or not isinstance(steps, int):
            return failure(request_id, "INVALID_STEPS", "steps must be an integer")
        if (
            isinstance(step_delay_ms, bool)
            or not isinstance(step_delay_ms, (int, float))
            or step_delay_ms <= 0
        ):
            return failure(
                request_id,
                "INVALID_STEP_DELAY",
                "step_delay_ms must be a positive number",
            )
        return success(request_id, motor.move_steps(steps, step_delay_ms))

    if command == "motor.stop":
        result = motor.release()
        result["stopped"] = True
        return success(request_id, result)

    if command == "motor.release":
        return success(request_id, motor.release())

    if command == "relay.status":
        if relay is None:
            return success(
                request_id,
                {
                    "initialized": False,
                    "polarity": None,
                    "polarity_level": None,
                    "low_level": None,
                },
            )
        return success(request_id, relay.status())

    if command == "relay.set_polarity":
        polarity = parameters.get("polarity")
        if polarity not in (PolarityRelay.POSITIVE, PolarityRelay.NEGATIVE):
            return failure(
                request_id,
                "INVALID_POLARITY",
                "polarity must be 'positive' or 'negative'",
            )
        if parameters.get("current_is_zero") is not True:
            return failure(
                request_id,
                "RELAY_INTERLOCK",
                "current_is_zero must be explicitly confirmed before switching",
            )
        controller = get_relay()
        return success(request_id, controller.set_polarity(polarity))

    return failure(request_id, "UNKNOWN_COMMAND", "Command is not implemented")


def send_response(response):
    sys.stdout.write(json.dumps(response) + "\n")


def run_command_server():
    while True:
        line = sys.stdin.readline()
        if not line:
            time.sleep_ms(10)
            continue
        try:
            request = json.loads(line)
            if not isinstance(request, dict):
                response = failure(None, "INVALID_REQUEST", "Request must be an object")
            else:
                response = handle_request(request)
        except (ValueError, TypeError):
            response = failure(None, "INVALID_JSON", "Request is not valid JSON")
        send_response(response)


run_command_server()
