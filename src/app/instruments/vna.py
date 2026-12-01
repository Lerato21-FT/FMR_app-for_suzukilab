"""Rohde & Schwarz VNA driver (ZNB/ZNA family) over HiSLIP.

The SCPI matches ``Sequences/Lerato/FMR_VNA old magnet/instruments.py``,
which has been used on the lab's VNA. Differences from that script:

- ``configure`` never turns the RF output on; the run engine does that
  explicitly with :meth:`set_output`, and always turns it off again.
- The trace is read with ``query`` and parsed here, so the driver needs only
  ``write``/``query`` from the VISA resource.
"""

from app.instruments.base import VisaResource
from app.vna_models import VnaSweepSettings

#: Name of the VNA trace that carries the measured S-parameter.
TRACE_NAME = "Trc1"


class RohdeSchwarzVna:
    """R&S VNA, channel 1, one trace."""

    def __init__(self, resource: VisaResource) -> None:
        """Wrap an open VISA resource."""
        self._resource = resource

    def identify(self) -> str:
        """Return the ``*IDN?`` string."""
        return self._resource.query("*IDN?").strip()

    def configure(self, sweep: VnaSweepSettings) -> None:
        """Set the sweep, IF bandwidth, power and S-parameter; single-sweep mode.

        The S-parameter comes from a fixed set (``VnaSweepSettings``), so no
        free text reaches the SCPI string.
        """
        write = self._resource.write
        write("SYST:DISPLAY:UPDATE ON")  # live display; slightly slower sweeps
        write(f"SENS1:FREQ:STAR {sweep.start_ghz * 1e9:.0f}")
        write(f"SENS1:FREQ:STOP {sweep.stop_ghz * 1e9:.0f}")
        write(f"SENS1:SWE:POIN {sweep.points:d}")
        write(f"SENS1:BAND {sweep.if_bandwidth_hz:g}")
        write(f"SOUR1:POW {sweep.power_dbm:.2f}")
        write(f"CALC1:PAR:MOD '{TRACE_NAME}', '{sweep.s_parameter}'")
        write("INIT1:CONT OFF")  # sweep only when triggered

    def set_output(self, enabled: bool) -> None:
        """Turn the port-1 RF output on or off."""
        self._resource.write("OUTP1 ON" if enabled else "OUTP1 OFF")

    def capture(self) -> list[complex]:
        """Trigger one sweep, wait until it completes, and read the trace.

        Raises:
            ValueError: if the reply is not an even number of numbers.
        """
        self._resource.query("INIT1:IMM; *OPC?")
        reply = self._resource.query("CALC1:DATA? SDAT").strip()
        values = [float(part) for part in reply.split(",") if part.strip()]
        if len(values) % 2:
            raise ValueError(
                f"VNA returned {len(values)} values; expected real/imaginary pairs"
            )
        return [
            complex(re, im) for re, im in zip(values[0::2], values[1::2], strict=True)
        ]

    def release(self) -> None:
        """Return to continuous sweeping, as the front panel expects."""
        self._resource.write("INIT1:CONT ON")
