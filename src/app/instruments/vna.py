"""Rohde & Schwarz VNA driver (ZNB/ZNA family) over HiSLIP.

The SCPI follows ``Sequences/Lerato/FMR_VNA old magnet/instruments.py``,
with these differences:

- ``configure`` never turns the RF output on; the run engine does that
  explicitly with :meth:`set_output`, and always turns it off again.
- The S-parameter is set with ``CALC1:PAR:MEAS`` on an existing trace, or
  ``CALC1:PAR:SDEF`` when the trace is missing. The script's
  ``CALC1:PAR:MOD`` is not a ZNB command: the lab's ZNB rejected it with
  error -158 "String data not allowed".
- ``configure`` sets the trigger source to free run (``TRIG1:SEQ:SOUR IMM``).
  The lab's ZNB43 was left on MAN, so every triggered sweep waited for the
  front-panel key and ``*OPC?`` timed out (2026-12-02).
- The trace is read with ``query`` and parsed here. Besides ``write`` and
  ``query``, the driver uses the VISA resource's ``clear`` (device clear) in
  :meth:`RohdeSchwarzVna.abort`.
"""

from app.instruments.base import VisaResource
from app.vna_models import VnaSweepSettings

#: Name of the VNA trace that carries the measured S-parameter.
TRACE_NAME = "Trc1"

#: Read-only queries used by :meth:`RohdeSchwarzVna.diagnostics`.
DIAGNOSTIC_QUERIES = (
    "SYST:ERR:ALL?",
    "INIT1:CONT?",
    "TRIG1:SEQ:SOUR?",
    "SENS1:SWE:TIME?",
    "SENS1:SWE:POIN?",
    "SENS1:BAND?",
    "SENS1:FREQ:STAR?",
    "SENS1:FREQ:STOP?",
    "SENS1:SWE:COUN?",
    "CALC1:PAR:CAT?",
    "SYST:DISP:UPD?",
    "OUTP1?",
)


class RohdeSchwarzVna:
    """R&S VNA, channel 1, one trace."""

    def __init__(self, resource: VisaResource) -> None:
        """Wrap an open VISA resource."""
        self._resource = resource

    def identify(self) -> str:
        """Return the ``*IDN?`` string."""
        return self._resource.query("*IDN?").strip()

    def diagnostics(self) -> dict[str, str]:
        """Read the channel-1 state and the error queue, changing nothing.

        Every entry is a query, so this is safe to call at any time. Reading
        ``SYST:ERR:ALL?`` empties the VNA's error queue.
        """
        return {
            query: self._resource.query(query).strip() for query in DIAGNOSTIC_QUERIES
        }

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
        if TRACE_NAME in self._trace_names():
            # Reassign the measured quantity of the existing trace.
            write(f"CALC1:PAR:MEAS '{TRACE_NAME}', '{sweep.s_parameter}'")
        else:
            # Create the trace and show it in diagram 1.
            write(f"CALC1:PAR:SDEF '{TRACE_NAME}', '{sweep.s_parameter}'")
            write(f"DISP:WIND1:TRAC1:FEED '{TRACE_NAME}'")
        write("TRIG1:SEQ:SOUR IMM")  # free run: INIT1:IMM starts the sweep
        write("INIT1:CONT OFF")  # sweep only when triggered

    def _trace_names(self) -> set[str]:
        """Return the names of the traces defined in channel 1.

        The ZNB replies to ``CALC1:PAR:CAT?`` with one quoted string of
        alternating names and parameters, e.g. ``'Trc1,S21,Trc2,S11'``.
        """
        reply = self._resource.query("CALC1:PAR:CAT?").strip().strip("'\"")
        fields = [part.strip() for part in reply.split(",")]
        return {name for name in fields[0::2] if name}

    def set_output(self, enabled: bool) -> None:
        """Turn the port-1 RF output on or off."""
        self._resource.write("OUTP1 ON" if enabled else "OUTP1 OFF")

    def output_enabled(self) -> bool:
        """Return whether the port-1 RF output is on (``OUTP1?``)."""
        return self._resource.query("OUTP1?").strip() == "1"

    def abort(self) -> None:
        """Abort a pending operation with a VISA device clear.

        A VNA still waiting on a sweep ignores further commands; after a
        timeout it silently dropped ``OUTP1 OFF``. The device clear aborts
        the wait and empties the I/O buffers. It changes no setting.
        """
        self._resource.clear()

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
