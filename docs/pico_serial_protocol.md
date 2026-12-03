# Pico USB serial protocol

Protocol version: `1`

The Windows or macOS host communicates with the Raspberry Pi Pico using USB
CDC serial. Each message is one UTF-8 JSON object terminated by a line-feed
byte (`\n`). Commands are processed sequentially and are never retried
automatically by the host.

## Request

```json
{"protocol":1,"id":17,"command":"encoder.read","parameters":{}}
```

Required fields:

- `protocol`: protocol version integer
- `id`: positive request identifier assigned by the host
- `command`: command name
- `parameters`: command parameters object

## Successful response

```json
{"protocol":1,"id":17,"ok":true,"result":{"raw":2048,"degrees":180.0}}
```

## Error response

```json
{"protocol":1,"id":17,"ok":false,"error":{"code":"MOTOR_BUSY","message":"Motor is already moving"}}
```

The response must repeat the request ID. Diagnostic text must not be written
to the protocol stream because it would corrupt response framing.

## Initial command set

- `system.ping`
- `system.status`
- `system.version`
- `system.abort`
- `led.set`
- `led.blink`
- `encoder.read`
- `encoder.status`
- `motor.status`
- `motor.move_steps`
- `motor.stop`
- `motor.release`
- `relay.status`
- `relay.set_polarity`

Connection alone must not move the motor or change relay state. The host must
not automatically retry commands that could cause physical action.

### Motor commands

`motor.status` reports the four output levels, whether a coil is energized,
the retained half-step phase, and the signed commanded-step counter.

`motor.move_steps` accepts a signed integer number of half-steps and an optional
positive `step_delay_ms`. Positive and negative values select opposite sequence
directions. All four ULN2003 inputs are driven LOW after the movement completes,
including when movement exits with an exception.

```json
{"protocol":1,"id":5,"command":"motor.move_steps","parameters":{"steps":8,"step_delay_ms":2.0}}
```

`motor.release` and `motor.stop` both drive all four inputs LOW. Commands are
processed sequentially, so `motor.stop` cannot interrupt a blocking move that
is already executing; it releases the motor when the command server receives
it. Do not infer physical angle from step count until the assembled stage is
calibrated against the AS5600.

### LED commands

Set the onboard LED to a steady state:

```json
{"protocol":1,"id":2,"command":"led.set","parameters":{"enabled":true}}
```

Blink the onboard LED for 500 milliseconds:

```json
{"protocol":1,"id":3,"command":"led.blink","parameters":{"duration_ms":500}}
```

### Encoder commands

`encoder.read` returns the unmodified 12-bit reading, its direct degree
conversion, and AS5600 diagnostics. Calibration and mechanical zero are not
applied by the driver.

```json
{"protocol":1,"id":4,"ok":true,"result":{"raw":2048,"degrees":180.0,"raw_status":32,"magnet_detected":true,"magnet_too_weak":false,"magnet_too_strong":false,"agc":64,"magnitude":1900}}
```

`encoder.status` returns magnet, AGC, and magnitude diagnostics without an
angle reading. If address `0x36` is absent, the firmware returns the
`ENCODER_NOT_FOUND` error.

### Relay commands

`relay.status` is read-only. Before the first polarity command it reports that
the relay GPIO has not been initialized.

`relay.set_polarity` accepts `positive` or `negative` and requires an explicit
zero-current interlock assertion:

```json
{"protocol":1,"id":5,"command":"relay.set_polarity","parameters":{"polarity":"negative","current_is_zero":true}}
```

The historical GPIO behavior is blue LOW/yellow LOW for positive polarity and
blue HIGH/yellow LOW for negative polarity. The firmware reasserts the yellow
line LOW before every blue-line transition. This software assertion does not
measure the external supply current; experiment orchestration must first turn
the supply output off or verify that current is zero. Do not connect the relay
until its 3.3 V electrical compatibility has been confirmed.
