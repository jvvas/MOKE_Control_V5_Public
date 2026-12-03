# Pico firmware

`main.py` is the MicroPython USB serial command server. It implements system
checks, onboard LED control, and read-only AS5600 access through `as5600.py`.
`relay.py` contains the guarded polarity-relay GPIO driver. `motor.py` contains
the ULN2003/28BYJ-48 half-step driver.

AS5600 wiring configured in firmware:

- SDA: GP8, physical pin 11
- SCL: GP9, physical pin 12
- Supply: Pico 3.3 V, physical pin 36
- Ground: a Pico GND pin

The AS5600 uses I2C address `0x36`. The driver does not write configuration or
OTP registers.

Motor allocation:

- Yellow, ULN2003 IN1: GP2, physical pin 4
- Green, ULN2003 IN2: GP3, physical pin 5
- Blue, ULN2003 IN3: GP4, physical pin 6
- Violet, ULN2003 IN4: GP5, physical pin 7
- ULN2003/common supply ground: GND, physical pin 8
- ULN2003 VCC: separate regulated 5 V USB supply

The four inputs start LOW. Movement uses the eight-state half-step sequence and
releases every coil after each command. The separate motor-supply ground must
be common with Pico ground; its +5 V rail must not be connected to Pico 3.3 V.

Relay allocation:

- Blue polarity control: GP14, physical pin 19
- Yellow fixed-LOW line: GP15, physical pin 20
- Green common ground: GND, physical pin 18

The relay pins are configured lazily, so importing firmware or connecting over
USB does not change their state. A polarity command requires the host to send
an explicit `current_is_zero` confirmation. The interface must still be
electrically validated before it is connected to the Pico.

The firmware starts with the onboard LED off. Press `Ctrl+C` from a serial
terminal or MicroPython development tool to interrupt the command loop during
development.
