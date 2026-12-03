import pyvisa
import time

class TektronixPWS4305:
    def __init__(self, resource_name = None, simulation = False):

        """
        Create a Tektronix PWS4305 driver object.
        Stores connection details, simulation mode, and safety limits.
        No hardware connection is made until connect() is called.
        """

        self.resource_name = resource_name
        self.simulation = simulation
        self.connected = False
        self.rm = None
        self.instrument = None

        voltage_limit_V = 5.0
        self.voltage_limit_V = voltage_limit_V
        max_voltage_V = 30.0
        self.max_voltage_V = max_voltage_V

        self.current_setpoint_A = 0.0
        max_current_A = 5.0
        self.max_current_A = max_current_A

    def connect(self):

        """
        Connect to the Tektronix PWS4305 power supply.
        Opens a VISA session and initializes communication with the
        instrument. In simulation mode, no hardware connection is made.
        """

        if self.simulation:
            self.connected = True
            print("Connected to simulated Tektronix PWS4305")
            return

        self.rm = pyvisa.ResourceManager()
        if self.resource_name is None:
            resources = self.rm.list_resources()
            print("Available VISA resources:", resources)
            self.rm.close()
            self.rm = None
            raise RuntimeError("No resource_name specified. Please select from the resources mentioned")

        self.instrument = self.rm.open_resource(self.resource_name)
        self.instrument.timeout = 5000
        self.connected = True
        print("Connected to {}".format(self.resource_name))

        ## need to connect to the device based on the options available and set the voltage limits and set current to 0

    def identify(self):

        """
        Return the instrument identification string.
        Uses the SCPI *IDN? query in real mode.
        """

        if self.simulation:
            return "TEKTRONIX, PWS4305, SIMULATED"
        self._check_connected()

        return self.instrument.query("*IDN?").strip()

    def _check_connected(self):

        """
        Raise an error if the power supply is not connected.
        Used internally before commands that require an active connection.
        """

        if not self.connected:
            raise RuntimeError("Power supply is not connected")

    def output_on(self):

        """

        Turn the power supply output on.

        """
        self._check_connected()

        if self.simulation:
            print("Simulated output ON")
            return

        self.instrument.write("OUTP ON")

    def output_off(self):

        """

        Turn the power supply output off.

        """

        self._check_connected()

        if self.simulation:
            print("Simulated output OFF")
            return

        self.instrument.write("OUTP OFF")

    def set_voltage_limit(self, voltage_V):

        """
        Set the voltage limit in volts.
        The value is checked against the configured safety limit before
        being sent to the instrument.
        """

        self._check_connected()

        if voltage_V> self.max_voltage_V:
            raise ValueError("Voltage exceeds max_voltage_V = {} V".format(self.max_voltage_V))

        if voltage_V < 0:

            raise ValueError("Voltage limit must be positive")

        if self.simulation:
            self.voltage_limit_V = voltage_V
            print("Voltage limit set to {} V".format(self.voltage_limit_V))
            return

        self.instrument.write("VOLT {}".format(voltage_V))
        #print(f"Sending SCPI VOLT {voltage_V}")

    def set_current(self, current_A):

        """
        Set the current setpoint in amperes.
        Only positive current values are allowed. Field polarity will be
        handled separately by the polarity relay.
        """

        self._check_connected()

        if current_A < 0:
            raise ValueError("Current must be positive. Polarity will be handled separately")
        if current_A > self.max_current_A:
            raise ValueError("Current exceeds max_current = {} A".format(self.max_current_A))

        self.current_setpoint_A = current_A

        if self.simulation:
            print("Current setpoint set to {} A".format(self.current_setpoint_A))
            return

        self.instrument.write("CURR {}".format(current_A))

    def get_current(self):
        return self.current_setpoint_A

    def get_voltage_limit(self):
        return self.voltage_limit_V

    def measure_current(self):

        """
        Measure and return the actual output current in volts.
        """

        self._check_connected()

        if self.simulation:
            return self.current_setpoint_A

        response = self.instrument.query("MEAS:CURR?")
        return float(response)

    def measure_voltage(self):

        """
        Measure and return the actual output voltage in volts.
        """

        self._check_connected()

        if self.simulation:
            return self.voltage_limit_V

        response = self.instrument.query("MEAS:VOLT?")
        return float(response)

    def disconnect(self):

        """
        Close the VISA connection to the instrument.
        The stored driver settings are preserved after disconnecting.
        """

        if not self.connected:
            print("Power supply is already disconnected")
            return

        self.output_off()
        if self.simulation:
            self.connected = False
            print("Disconnected from simulated Tektronix PWS4305")
            return

        self.instrument.close()
        self.rm.close()

        self.instrument = None
        self.rm = None
        self.connected = False
        print("Disconnected")

    def ramp_current(self, target_current_A, step_A = 0.05, delay_s = 0.2):
        """
        Ramp the current setpoint smoothly to the target value.
        The output state is not changed by this function. Call
        output_on() or output_off() explicitly outside this method.
        """

        self._check_connected()

        if target_current_A < 0:
            raise ValueError("Targer current must be positive.")

        start_current_A = self.current_setpoint_A

        diff = target_current_A- start_current_A
        direction = 1 if diff > 0 else -1


        if abs(diff) < 1e-9:
            return


        current_A = start_current_A
        while abs(current_A - target_current_A) > 1e-9:
            current_A += direction*step_A

            if direction * (target_current_A - current_A)< 0:
                current_A =  target_current_A
            self.set_current(current_A)
            time.sleep(delay_s)

    def emergency_stop(self):

        """
        Immediately set current to zero and turn the output off.
        The VISA connection remains open after this command.
        """

        self._check_connected()

        try:
            self.set_current(0.0)
        finally:
            self.output_off()

        print("Emergency stop executed")

    def shutdown(self):

        """
        Safely ramp current to zero, turn output off, and disconnect.
        Intended as the normal end-of-experiment shutdown sequence.
        """

        self._check_connected()

        self.ramp_current(0.0)
        self.output_off()
        self.disconnect()

        print("Power supply shut down")




