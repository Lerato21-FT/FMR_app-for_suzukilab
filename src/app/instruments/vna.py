"""Rohde & Schwarz VNA driver (ZNB/ZNA family) over HiSLIP.

The SCPI follows ``Sequences/Lerato/FMR_VNA old magnet/instruments.py``,
with these differences:

- ``configure`` never turns the RF output on; the run engine does that
  explicitly with :meth:`set_output`, and always turns it off again.
- Several S-parameters can be measured at once, one per trace. The app owns
  the traces ``Trc1``-``Trc4``: the ticked S-parameters go on ``Trc1``,
  ``Trc2``, ... in the order S21, S11, S12, S22, and unused app traces are
  deleted (``CALC1:PAR:DEL``) so a leftover S12 or S22 trace cannot add a
  reverse sweep. Traces with other names are left alone. One trigger sweeps
  every trace (forward, then reverse if S12 or S22 is ticked); each trace
  is then read by name with ``CALC1:DATA:TRAC? '<name>', SDAT``.
- Each S-parameter is set with ``CALC1:PAR:MEAS`` on an existing trace, or
  ``CALC1:PAR:SDEF`` when the trace is missing. The script's
  ``CALC1:PAR:MOD`` is not a ZNB command: the lab's ZNB rejected it with
  error -158 "String data not allowed".
- ``configure`` sets the trigger source to free run (``TRIG1:SEQ:SOUR IMM``).
  The lab's ZNB43 was left on MAN, so every triggered sweep waited for the
  front-panel key and ``*OPC?`` timed out (2026-12-02).
- ``configure`` sets VNA averaging: one trigger runs ``averages`` sweeps
  (``SENS1:SWE:COUN``) and the VNA averages them (``SENS1:AVER``).
  ``capture`` clears the average first and stretches the VISA timeout to
  cover every averaged sweep.
- The trace is read with ``query`` and parsed here. Besides ``write`` and
  ``query``, the driver uses the session's ``timeout`` and ``clear`` (device
  clear, in :meth:`RohdeSchwarzVna.abort`).
"""

from app.instruments.base import VisaSession
from app.vna_models import SParameter, VnaSweepSettings

#: Names of the VNA traces the app owns, one per measured S-parameter.
TRACE_NAMES = ("Trc1", "Trc2", "Trc3", "Trc4")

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


#: Shortest VISA timeout for a capture (ms); longer averaged sweeps get more.
MIN_CAPTURE_TIMEOUT_MS = 200_000


def capture_timeout_ms(sweep: VnaSweepSettings) -> int:
    """Return a VISA timeout that comfortably covers one averaged capture.

    The estimate is points / IF bandwidth per sweep, times the number of
    averaged sweeps, times two with the reverse sweep; the timeout allows
    three times that plus a minute, and never less than
    :data:`MIN_CAPTURE_TIMEOUT_MS`.
    """
    expected_s = (
        sweep.points / sweep.if_bandwidth_hz * sweep.averages * sweep.sweep_passes
    )
    return max(MIN_CAPTURE_TIMEOUT_MS, round((3 * expected_s + 60) * 1000))


class RohdeSchwarzVna:
    """R&S VNA, channel 1, one trace per measured S-parameter."""

    def __init__(self, resource: VisaSession) -> None:
        """Wrap an open VISA session."""
        self._resource = resource
        self._capture_timeout_ms = MIN_CAPTURE_TIMEOUT_MS
        #: S-parameter -> trace name, set by :meth:`configure`.
        self._traces: dict[SParameter, str] = {}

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
        """Set the sweep, IF bandwidth, power and S-parameters; single-sweep mode.

        The S-parameters come from a fixed set (``VnaSweepSettings``), so no
        free text reaches the SCPI strings.
        """
        write = self._resource.write
        write("SYST:DISPLAY:UPDATE ON")  # live display; slightly slower sweeps
        write(f"SENS1:FREQ:STAR {sweep.start_ghz * 1e9:.0f}")
        write(f"SENS1:FREQ:STOP {sweep.stop_ghz * 1e9:.0f}")
        write(f"SENS1:SWE:POIN {sweep.points:d}")
        write(f"SENS1:BAND {sweep.if_bandwidth_hz:g}")
        write(f"SOUR1:POW {sweep.power_dbm:.2f}")
        existing = self._trace_names()
        traces = dict(zip(sweep.s_parameters, TRACE_NAMES, strict=False))
        for number, (s_parameter, name) in enumerate(traces.items(), start=1):
            if name in existing:
                # Reassign the measured quantity of the existing trace.
                write(f"CALC1:PAR:MEAS '{name}', '{s_parameter}'")
            else:
                # Create the trace and show it in diagram 1.
                write(f"CALC1:PAR:SDEF '{name}', '{s_parameter}'")
                write(f"DISP:WIND1:TRAC{number}:FEED '{name}'")
        for name in TRACE_NAMES[len(traces) :]:
            if name in existing:
                # A leftover S12/S22 trace would add a reverse sweep.
                write(f"CALC1:PAR:DEL '{name}'")
        self._traces = traces
        # Averaging: one trigger runs `averages` sweeps, which the VNA averages.
        write(f"SENS1:AVER:COUN {sweep.averages:d}")
        write("SENS1:AVER ON" if sweep.averages > 1 else "SENS1:AVER OFF")
        write(f"SENS1:SWE:COUN {sweep.averages:d}")
        write("TRIG1:SEQ:SOUR IMM")  # free run: INIT1:IMM starts the sweep
        write("INIT1:CONT OFF")  # sweep only when triggered
        self._capture_timeout_ms = capture_timeout_ms(sweep)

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

    def capture(self) -> dict[SParameter, list[complex]]:
        """Trigger one (averaged) sweep, wait until it completes, read every trace.

        The average is cleared first, so no two fields share sweeps, and the
        VISA timeout is set to cover all the averaged sweeps (forward and,
        with S12 or S22, reverse). All traces come from the same trigger.

        Returns:
            The complex trace of each S-parameter set by :meth:`configure`.

        Raises:
            RuntimeError: if :meth:`configure` has not been called.
            ValueError: if a reply is not an even number of numbers.
        """
        if not self._traces:
            raise RuntimeError("configure the VNA before capturing")
        self._resource.timeout = self._capture_timeout_ms
        self._resource.write("SENS1:AVER:CLE")
        self._resource.query("INIT1:IMM; *OPC?")
        return {s: self._read_trace(name) for s, name in self._traces.items()}

    def _read_trace(self, name: str) -> list[complex]:
        """Read one trace's unformatted complex data (``SDAT``) by name.

        Raises:
            ValueError: if the reply is not an even number of numbers.
        """
        reply = self._resource.query(f"CALC1:DATA:TRAC? '{name}', SDAT").strip()
        values = [float(part) for part in reply.split(",") if part.strip()]
        if len(values) % 2:
            raise ValueError(
                f"VNA returned {len(values)} values; expected real/imaginary pairs"
            )
        return [
            complex(re, im) for re, im in zip(values[0::2], values[1::2], strict=True)
        ]

    def stop_sweeping(self) -> None:
        """Leave the VNA idle: continuous sweeping off (``INIT1:CONT OFF``).

        The front panel then holds the last trace until someone presses
        Continuous or Single. The trigger source is left as it is (free run
        after ``configure``).
        """
        self._resource.write("INIT1:CONT OFF")
