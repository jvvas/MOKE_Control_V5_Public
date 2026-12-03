#try:
try:
    from . import LockIn_IOCTL
except (ImportError, OSError):
    LockIn_IOCTL = None
#except ImportError:
 #   LockIn_IOCTL = None

class AnafatecLockIn250:
    def __init__(
        self,
        simulation=True,
        *,
        time_constant_index=12,
        roll_off_index=2,
        hard_gain=1,
        reference_mode=1,
    ):
        self.simulation = simulation
        self.connected = False
        self.device = None

        self.frequency_Hz = 100.0
        self.amplitude_V = 1.0
        self.phase_deg = 0.0

        #time constants
        self.time_constant_index = int(time_constant_index)
        self.allowed_time_constants_s = [
            10e-6, 20e-6, 50e-6,
            100e-6, 200e-6, 500e-6,
            1e-3, 2e-3, 5e-3,
            10e-3, 20e-3, 50e-3,
            100e-3, 200e-3, 500e-3,
            1.0, 2.0, 5.0
        ]
        self.time_constant_s = self.allowed_time_constants_s[self.time_constant_index]
        if roll_off_index not in (0, 1, 2):
            raise ValueError("roll_off_index must be 0, 1, or 2")
        if hard_gain not in (1, 10, 100):
            raise ValueError("hard_gain must be 1, 10, or 100")
        if reference_mode not in (0, 1, 2):
            raise ValueError("reference_mode must be 0, 1, or 2")
        self.roll_off_index = int(roll_off_index)
        self.hard_gain = int(hard_gain)
        self.reference_mode = int(reference_mode)

        #sensitivity part
        self.allowed_sensitivities_V = [
            10e-9, 20e-9, 50e-9,
            100e-9, 200e-9, 500e-9,
            1e-6, 2e-6, 5e-6,
            10e-6, 20e-6, 50e-6,
            100e-6, 200e-6, 500e-6,
            1e-3, 2e-3, 5e-3,
            10e-3, 20e-3, 50e-3,
            100e-3, 200e-3, 500e-3,
            1, 2, 5,
            10
        ]
        self.sensitivity_index = len(self.allowed_sensitivities_V)-1
        self.sensitivity_V = self.allowed_sensitivities_V[self.sensitivity_index]

        #reference source

        #self.allowed_reference_sources = ["internal", "external"]
        #self.reference_source_index = 1
        #self.reference_source = self.allowed_reference_sources[self.reference_source_index]




## Basic connection disconnection features first

    def connect(self):
        if self.simulation:
            self.connected = True
            self.device = "Simulated LockIn"
            print("Connected to simulated Anfatec USB LockIn 250")
            return

        if LockIn_IOCTL is None:
                raise RuntimeError(

                    "LockIn_IOCTL could not be imported This requires windows and drivers from Anafatec"
                        )

        ##connects to the device

        try:
            self.device = LockIn_IOCTL.LockIn()
        except Exception as exc:
            raise RuntimeError(
                f"Could not open and initialize the Anfatec lock-in: {exc}"
            ) from exc
        self.connected = True

        ##initializes the devices to initial settings

        #self.set_frequency(self.frequency_Hz)
        #self.set_amplitude(self.amplitude_V)
        #self.set_phase(self.phase_deg)
        #self.set_sensitivity_index(self.sensitivity_index)
        #self.set_reference_source(self.reference_source_index)
        #self.set_time_constant_index(self.time_constant_index)
        settings = (
            ("ExtTTL reference", self.device.SetLockInPllOn, self.reference_mode),
            ("time constant", self.device.SetLockInTimeConst, self.time_constant_index),
            ("roll-off", self.device.SetLockInRollOff, self.roll_off_index),
            ("dynamic gain", self.device.SetLockInHardGain, self.hard_gain),
            ("AC coupling", self.device.SetLockInCoupling, 1),
            ("phase", self.device.SetLockInPhase, 0),
            ("harmonic", self.device.SetLockInHarm, 1),
        )
        for name, setter, value in settings:
            try:
                setter(value)
            except Exception as exc:
                raise RuntimeError(
                    f"Anfatec rejected the {name} setting ({value}): {exc}"
                ) from exc


    def disconnect(self):
        if not self.connected:
            print("Lock-in already disconnected")
            return

        device = self.device
        self.connected = False
        self.device = None
        if not self.simulation and device is not None:
            device.close()


        print("Anfatec USB LockIn 250 disconnected")

    def _check_connected(self):
        if not self.connected:
            raise RuntimeError("Lock-in not connected")

    def identify(self):
        self._check_connected()
        if self.simulation:
            return "Anafetec USB LockIn 250 :Simulated"

        return "Anafatec USB LockIn 250"

        # TODO: Query the real device
        #self._check_connected()

    def shutdown(self):
        self._check_connected()
        self.disconnect()


## set/get parameters

    def set_frequency(self, frequency_Hz):
        self._check_connected()
        if frequency_Hz < 10e-3 or frequency_Hz > 250e3:
            raise ValueError("Frequency out of range (10 mHz to 250 kHz). Please enter frequency in this range")
        self.frequency_Hz = frequency_Hz

        if self.simulation:
            print("Frequency set to {} Hz".format(self.frequency_Hz))
            return

        self.device.SetLockInFreq(self.frequency_Hz)

        print("Frequency set to {} Hz".format(self.frequency_Hz))

        #TODO passing the frequency to the actual device

    def get_frequency(self):
        self._check_connected()
        return self.frequency_Hz


    def set_amplitude(self, amplitude_V):
        self._check_connected()
        if amplitude_V< 0.1e-3 or amplitude_V>7:
            raise ValueError("Amplitude out of range, set between 0.1 mV to 7 V")
        self.amplitude_V = amplitude_V

        if self.simulation:
            print("Amplitude set to {} V".format(self.amplitude_V))
            return

        #TODO: actual device pass
        self.device.SetLockInAmpl(self.amplitude_V)

        print("Amplitude set to {} V".format(self.amplitude_V))

    def get_amplitude(self):
        self._check_connected()
        return self.amplitude_V

    def set_phase(self, phase_deg):
        self._check_connected()

        phase_deg = phase_deg % 360

        self.phase_deg = phase_deg

        if self.simulation:
            print("Phase has been set to {} deg".format(self.phase_deg))
            return


        self.device.SetLockInPhase(self.phase_deg)

        print("Phase set to {} deg".format(self.phase_deg))


    def get_phase(self):
        self._check_connected()
        return self.phase_deg

    def set_time_constant_index(self, time_constant_index):
        self._check_connected()

        if time_constant_index < 0 or time_constant_index >= len(self.allowed_time_constants_s):
            raise ValueError(
                "Time constant out of range. "
                "Time constant index needs to be between 0 and {}. "
                "Please use function get_allowed_time_constants_s() for more information."
                .format(len(self.allowed_time_constants_s) - 1)
            )

        self.time_constant_index = time_constant_index
        self.time_constant_s = self.allowed_time_constants_s[self.time_constant_index]

        if self.simulation:
            print("Time constant has been set to {} s".format(self.time_constant_s))
            return

        #TODO: Actual device setting
        self.device.SetLockInTimeConst(self.time_constant_index)
        print("Time constant set to {} s".format(self.time_constant_s))

    def get_time_constant(self):
        self._check_connected()
        return self.time_constant_s

    def get_time_constant_index(self):
        self._check_connected()
        return self.time_constant_index

    def get_allowed_time_constants_s(self):
        for index, value in enumerate(self.allowed_time_constants_s):
            print("{}:{}".format(index, value))


    def set_sensitivity_index(self,sensitivity_index):
        self._check_connected()

        if sensitivity_index < 0 or sensitivity_index >= len(self.allowed_sensitivities_V):
            raise ValueError(
                "Sensitivity index out of range. "
                "The index must be between 0 and {}. "
                "Please check function get_allowed_sensitivities_V() for more information."
                .format(len(self.allowed_sensitivities_V) - 1)
            )

        self.sensitivity_index = sensitivity_index
        self.sensitivity_V = self.allowed_sensitivities_V[self.sensitivity_index]

        if self.simulation:
            print("Sensitivity has been set to {} V".format(self.sensitivity_V))
            return

        #TODO: Actual device part
        #self.device.SetLockInSensitivity(self.sensitivity_index)
        #print("Sensitivity set to {} V".format(self.sensitivity_V))

    def get_sensitivity_V(self):
        self._check_connected()
        return self.sensitivity_V

    def get_sensitivity_index(self):
        self._check_connected()
        return self.sensitivity_index

    def get_allowed_sensitivities_V(self):
        for index, value in enumerate(self.allowed_sensitivities_V):
            print("{}: {}".format(index, value))


    #reference sources

    def set_reference_source(self, reference_source_index):
        self._check_connected()
        if reference_source_index not in (0,1,2):
            raise ValueError("Enter 0 for internal and 1 for external")

        self.reference_source = self.allowed_reference_sources[reference_source_index]
        self.reference_source_index = reference_source_index

        if self.simulation:
            print("The reference source is {}".format(self.reference_source))
            return

        self.device.SetLockInPllOn(1)
        print("Reference set to {}".format(self.reference_source))


    def get_reference_source(self):
        self._check_connected()
        return self.reference_source

    def get_reference_source_index(self):
        self._check_connected()
        return self.reference_source_index

    def get_allowed_reference_sources(self):
        for index, value in enumerate(self.allowed_reference_sources):
            print("{}: {}".format(index, value))


    def read_V(self):
        self._check_connected()

        if self.simulation:
            return {
                "X_V": 0.0,
                "Y_V": 0.0,
                "R_V": 0.0,
                "theta_deg": 0.0,
            }

        status = self.device.GetLockInStatus()
        return {
           "X_V": self.device.GetLockInChannel(11),
           "Y_V": self.device.GetLockInChannel(10),
           "R_V": self.device.GetLockInChannel(12),
           "theta_deg": self.device.GetLockInChannel(13),
           "status": status,
           "overload": bool(status & 0x2),
        }











