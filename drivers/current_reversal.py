import ctypes
import time

class CurrentReversal:

    def __init__(
        self, 
        dll_path, 
        address = 0x378, 
        initial_state = 0, 
        positive_state = 0, 
        negative_state = 1,
        switch_delay = 0.5
    ):
            
        """
        Initialize the current reversal controller.
        Parameters
        ----------
        dll_path : str
            Path to cviVXDWrapper.dll.
        address : int
            Parallel port I/O address.
        initial_state : int
            State written during initialize().
        positive_state : int
            Output value corresponding to positive current.
        negative_state : int
            Output value corresponding to negative current.
    
        """
        
        self.dll_path = dll_path
        self.address = address
        self.dll = None
        self.connected = False
        self.state = None
        self.initial_state = initial_state
        self.positive_state = positive_state
        self.negative_state = negative_state
        self.switch_delay = switch_delay




    def connect(self):
        """Load the NI DLL and configure the current reversal interface."""
        
        self.dll = ctypes.WinDLL(self.dll_path)

        self.dll.CVILowLevelSupportDriverLoaded.restype = ctypes.c_int

        if self.dll.CVILowLevelSupportDriverLoaded() != 1:
            raise RuntimeError("NI Low Level Driver not loaded")

        self.dll.CVI_outpd.argtypes = [
            ctypes.c_uint16,
            ctypes.c_uint32,
        ]
        self.dll.CVI_outpd.restype = None
        self.connected = True
        return self

    def _check_connected(self):
        if not self.connected:
            raise RuntimeError(
                "Current reversal controller is not connected. "
                "Call connect() first."
            )

    def initialize(self):
        """Initialize the controller to the configured initial state."""
        
        self._check_connected()

        self.dll.CVI_outpd(self.address, self.initial_state)
        self.state = self.initial_state
        time.sleep(self.switch_delay)

    def disconnect(self):
        """Disconnect from the current reversal controller."""
        
        self._check_connected()
        if self.state != self.initial_state:
            self.initialize()
        
        self.dll = None
        self.connected = False
        self.state = None

    def _write(self, state):
        self._check_connected()
        
        self.dll.CVI_outpd(self.address,state)
        self.state = state

    def set_positive(self):
        
        """Set the magnet to the positive current polarity."""
        
        self._write(self.positive_state)
        time.sleep(self.switch_delay)

    def set_negative(self):
        
        """Set the magnet to the negative current polarity."""
        self._write(self.negative_state)
        time.sleep(self.switch_delay)

    def is_connected(self):
        """Return True if the controller is connected."""
        return self.connected


if __name__ == "__main__":
    DLL_PATH = (
        r"C:\Program Files\National Instruments"
        r"\LabVIEW 2010\resource\cviVXDWrapper.dll"
    )

    reversal = CurrentReversal(DLL_PATH)
    reversal.connect()
    reversal.initialize()
    reversal.set_negative()
    reversal.set_positive()
    reversal.disconnect()
    
    print("Current reversal test completed")

