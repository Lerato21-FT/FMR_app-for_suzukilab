"""Typed interfaces that real and simulated instruments implement."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from app.models import LockInSettings
from app.vna_models import SParameter, VnaSweepSettings


class VisaResource(Protocol):
    """The subset of a PyVISA message-based resource the drivers use."""

    def write(self, message: str) -> object:
        """Send one command."""
        ...

    def query(self, message: str) -> str:
        """Send one command and return the instrument's reply."""
        ...

    def clear(self) -> None:
        """Send a VISA device clear (aborts a pending operation)."""
        ...

    def close(self) -> None:
        """Release the VISA session."""
        ...


class VisaSession(VisaResource, Protocol):
    """An open PyVISA message-based session whose settings can be changed."""

    timeout: float | None
    read_termination: str | None
    write_termination: str | None


class SerialSession(VisaSession, Protocol):
    """An open PyVISA serial session (the Lake Shore's virtual COM port)."""

    baud_rate: int
    data_bits: int
    parity: object
    stop_bits: object


class VisaResourceManager(Protocol):
    """The subset of ``pyvisa.ResourceManager`` the hardware checks use."""

    def open_resource(self, resource_name: str) -> VisaSession:
        """Open a session to the instrument at ``resource_name``."""
        ...

    def close(self) -> None:
        """Close the VISA library session."""
        ...


class LockIn(Protocol):
    """Lock-in amplifier with a sine output and auxiliary outputs."""

    def identify(self) -> str:
        """Return the identification string."""
        ...

    def configure(self, settings: LockInSettings) -> None:
        """Apply reference, input, filter, reserve and sensitivity settings.

        Leaves the modulation off.
        """
        ...

    def auto_reserve(self) -> None:
        """Run Auto Reserve and return once it has finished."""
        ...

    def auto_phase(self) -> None:
        """Run auto-phase and return once it has finished."""
        ...

    def set_sine_amplitude(self, volts_rms: float) -> None:
        """Set the sine output (modulation drive) amplitude."""
        ...

    def set_aux_output(self, channel: int, volts: float) -> None:
        """Set an auxiliary output voltage."""
        ...

    def read_aux_output(self, channel: int) -> float:
        """Return the current auxiliary output voltage."""
        ...

    def read_signal(self) -> tuple[float, float]:
        """Return ``(X in V, theta in degrees)``."""
        ...


class FieldMeter(Protocol):
    """Gaussmeter returning uncorrected field readings."""

    def identify(self) -> str:
        """Return the identification string."""
        ...

    def read_field(self) -> float:
        """Return one raw field reading."""
        ...


class RFSource(Protocol):
    """Microwave source used in CW mode."""

    def identify(self) -> str:
        """Return the identification string."""
        ...

    def set_cw_frequency(self, hertz: float) -> None:
        """Set the CW output frequency."""
        ...

    def set_power(self, dbm: float) -> None:
        """Set the output power level."""
        ...

    def set_output(self, enabled: bool) -> None:
        """Turn the RF output on or off."""
        ...


@dataclass
class Lab:
    """The set of instruments one run uses."""

    lockin: LockIn
    field_meter: FieldMeter
    rf_source: RFSource
    magnet_aux_channel: int
    close: Callable[[], None]


class VectorNetworkAnalyzer(Protocol):
    """VNA measuring one or more S-parameters over a frequency sweep."""

    def identify(self) -> str:
        """Return the identification string."""
        ...

    def configure(self, sweep: VnaSweepSettings) -> None:
        """Apply the frequency sweep, IF bandwidth, power and S-parameters."""
        ...

    def set_output(self, enabled: bool) -> None:
        """Turn the RF output on or off."""
        ...

    def output_enabled(self) -> bool:
        """Return whether the RF output is on, as the VNA reports it."""
        ...

    def abort(self) -> None:
        """Abort a pending operation (such as a sweep that never completes)."""
        ...

    def capture(self) -> dict[SParameter, list[complex]]:
        """Trigger one sweep, wait for it, and return each S-parameter's trace."""
        ...

    def stop_sweeping(self) -> None:
        """Leave the VNA idle, with continuous sweeping off."""
        ...


@dataclass
class FieldLab:
    """The instruments a field calibration uses: the SR830 and the gaussmeter.

    No RF source or VNA, so a calibration works whichever setup is connected.
    ``set_probe_position`` exists only in simulation, where it stands in for
    the user moving the probe; on hardware it is None.
    """

    lockin: LockIn
    field_meter: FieldMeter
    magnet_aux_channel: int
    close: Callable[[], None]
    set_probe_position: Callable[[str], None] | None = None


@dataclass
class VnaLab:
    """The instruments one VNA run uses: the SR830 (magnet), gaussmeter and VNA."""

    lockin: LockIn
    vna: VectorNetworkAnalyzer
    field_meter: FieldMeter
    magnet_aux_channel: int
    close: Callable[[], None]
