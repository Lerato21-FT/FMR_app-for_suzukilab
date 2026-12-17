"""Stanford Research SR830 lock-in amplifier driver."""

import time
from collections.abc import Callable

from app.instruments.base import VisaResource
from app.models import (
    SR830_AUX_RANGE_V,
    SR830_MAX_SINE_V,
    SR830_MIN_SINE_V,
    LockInSettings,
)
from app.sr830_tables import time_constant_s

#: RMOD codes for the fixed reserve modes ("auto" uses ARSV instead).
RESERVE_CODES = {"high_reserve": 0, "normal": 1, "low_noise": 2}
#: ISRC codes for the voltage inputs.
INPUT_SOURCE_CODES = {"A": 0, "A-B": 1}
#: ICPL codes.
COUPLING_CODES = {"AC": 0, "DC": 1}
#: IGND codes.
GROUND_CODES = {"float": 0, "ground": 1}
#: ILIN codes for the line notch filters.
LINE_FILTER_CODES = {"none": 0, "line": 1, "line_2x": 2, "both": 3}

#: How long ARSV or APHS may take: this much plus ``AUTO_TIMEOUT_TAU`` time
#: constants (the SR830 settles the output before it decides).
AUTO_TIMEOUT_BASE_S = 10.0
AUTO_TIMEOUT_TAU = 100
#: Pause between status polls while ARSV or APHS runs.
AUTO_POLL_S = 0.05


class SR830:
    """SR830 over GPIB.

    ``*RST`` is deliberately never sent: it zeroes the Aux outputs, which
    would step the magnet field abruptly instead of ramping it. Every input
    and filter setting is therefore sent explicitly by :meth:`configure`.
    """

    def __init__(
        self,
        resource: VisaResource,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Wrap an open VISA resource; ``sleep`` and ``clock`` are for tests."""
        self._resource = resource
        self._sleep = sleep
        self._clock = clock
        self._time_constant_s = time_constant_s(LockInSettings().time_constant_index)

    def identify(self) -> str:
        """Return the ``*IDN?`` string."""
        return self._resource.query("*IDN?").strip()

    def configure(self, settings: LockInSettings) -> None:
        """Set reference, input, filters, reserve and sensitivity; modulation off.

        Auto Reserve is not run here: it needs the modulation on, so the run
        calls :meth:`auto_reserve` later.
        """
        write = self._resource.write
        write("OUTX 1")  # replies over GPIB
        write("FMOD 1")  # internal reference
        write(f"FREQ {settings.reference_frequency_hz:.4f}")
        write("HARM 1")
        write(f"SLVL {SR830_MIN_SINE_V:.3f}")
        write(f"ISRC {INPUT_SOURCE_CODES[settings.input_source]:d}")
        write(f"ICPL {COUPLING_CODES[settings.input_coupling]:d}")
        write(f"IGND {GROUND_CODES[settings.input_ground]:d}")
        write(f"ILIN {LINE_FILTER_CODES[settings.line_filter]:d}")
        write(f"OFLT {settings.time_constant_index:d}")
        write("OFSL 1")  # 12 dB/oct, as in the VI
        write("SYNC 0")  # sync filter off, as in the VI
        if settings.reserve != "auto":
            write(f"RMOD {RESERVE_CODES[settings.reserve]:d}")
        write(f"SENS {settings.sensitivity_index:d}")
        self._time_constant_s = time_constant_s(settings.time_constant_index)

    def auto_reserve(self) -> None:
        """Run Auto Reserve (``ARSV``) and wait until it has finished.

        Raises:
            TimeoutError: if the SR830 is still busy after the timeout.
        """
        self._run_auto("ARSV")

    def auto_phase(self) -> None:
        """Run auto-phase (``APHS``) and wait until it has finished.

        Raises:
            TimeoutError: if the SR830 is still busy after the timeout.
        """
        self._run_auto("APHS")

    def _run_auto(self, command: str) -> None:
        """Send ``command`` and poll serial-poll bit 1 (no command in progress)."""
        self._resource.write(command)
        timeout_s = AUTO_TIMEOUT_BASE_S + AUTO_TIMEOUT_TAU * self._time_constant_s
        deadline = self._clock() + timeout_s
        while self._resource.query("*STB? 1").strip() != "1":
            if self._clock() > deadline:
                raise TimeoutError(
                    f"SR830 {command} did not finish within {timeout_s:g} s"
                )
            self._sleep(AUTO_POLL_S)

    def set_sine_amplitude(self, volts_rms: float) -> None:
        """Set the sine output amplitude (0.004-5 V rms).

        Raises:
            ValueError: if the amplitude is out of range.
        """
        if not SR830_MIN_SINE_V <= volts_rms <= SR830_MAX_SINE_V:
            raise ValueError("sine amplitude must be between 0.004 and 5 V")
        self._resource.write(f"SLVL {volts_rms:.3f}")

    def set_aux_output(self, channel: int, volts: float) -> None:
        """Set Aux Out ``channel`` (1-4) to ``volts`` (+/-10.5 V, 1 mV steps).

        Raises:
            ValueError: if the channel or voltage is out of range.
        """
        _check_channel(channel)
        if abs(volts) > SR830_AUX_RANGE_V:
            raise ValueError("aux output must be within +/-10.5 V")
        self._resource.write(f"AUXV {channel:d},{volts:.3f}")

    def read_aux_output(self, channel: int) -> float:
        """Return the voltage currently set on Aux Out ``channel``."""
        _check_channel(channel)
        return float(self._resource.query(f"AUXV? {channel:d}"))

    def read_signal(self) -> tuple[float, float]:
        """Return X (V) and theta (deg), sampled together with ``SNAP?``.

        Raises:
            ValueError: if the reply cannot be parsed.
        """
        reply = self._resource.query("SNAP? 1,4").strip()
        parts = reply.split(",")
        if len(parts) != 2:
            raise ValueError(f"unexpected SNAP? reply: {reply!r}")
        return float(parts[0]), float(parts[1])


def _check_channel(channel: int) -> None:
    if channel not in (1, 2, 3, 4):
        raise ValueError("aux channel must be 1, 2, 3 or 4")
