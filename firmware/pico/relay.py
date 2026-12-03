"""Passive GPIO driver for the MOKE polarity-relay interface.

The constructor does not write either GPIO. Call ``initialize()`` explicitly
after the external current has been reduced to zero and the relay interface has
been electrically validated.
"""


class PolarityRelay:
    """Control the historical blue/yellow polarity-relay signals."""

    POSITIVE = "positive"
    NEGATIVE = "negative"

    def __init__(self, polarity_pin, low_pin):
        self.polarity_pin = polarity_pin
        self.low_pin = low_pin
        self._initialized = False
        self._polarity = None

    @property
    def initialized(self):
        return self._initialized

    @property
    def polarity(self):
        return self._polarity

    def initialize(self):
        """Initialize both signals LOW, the historical positive state."""

        # The yellow line must be LOW before the blue line is changed.
        self.low_pin.value(0)
        self.polarity_pin.value(0)
        self._initialized = True
        self._polarity = self.POSITIVE
        return self.status()

    def set_polarity(self, polarity):
        """Set an explicit polarity after initialization."""

        if polarity not in (self.POSITIVE, self.NEGATIVE):
            raise ValueError("polarity must be 'positive' or 'negative'")
        if not self._initialized:
            raise RuntimeError("relay is not initialized")

        # Reassert the fixed LOW line before every polarity transition.
        self.low_pin.value(0)
        self.polarity_pin.value(1 if polarity == self.NEGATIVE else 0)
        self._polarity = polarity
        return self.status()

    def status(self):
        """Return the logical state without changing either GPIO."""

        return {
            "initialized": self._initialized,
            "polarity": self._polarity,
            "polarity_level": int(self.polarity_pin.value()),
            "low_level": int(self.low_pin.value()),
        }
