"""Simulated SR830 (magnet), gaussmeter and VNA giving a synthetic FMR dip.

The VNA's transmission (S21) is a cable-like background times
``1 - depth * L(f)``, where ``L`` is a complex Lorentzian centred on the
in-plane Kittel frequency for the present field. Dividing by a background
taken at zero field leaves ``1 - depth`` on resonance. Each S-parameter has
its own, distinguishable response (:data:`_RESPONSES`): the reflections are
about ten times smaller than the transmissions, and the sample is
non-reciprocal (the S12 dip is shallower than the S21 dip). Used by tests,
``make verify`` and ``FMR_INSTRUMENTS=simulated``; nothing here opens a VISA
session.
"""

import cmath
import math
import random
from dataclasses import dataclass, field

from app.instruments.base import VnaLab
from app.models import LockInSettings
from app.vna_models import SParameter, VnaCalibration, VnaSweepSettings
from app.vna_processing import (
    field_for_aux_voltage,
    frequency_axis_hz,
    gaussmeter_raw_for_field,
)

#: g muB / h for g = 1, in GHz per Oe (CODATA: 1.39962449 MHz/G).
_GHZ_PER_OE_PER_G = 1.39962449e-3

#: Per S-parameter: (background scale, extra delay in ns, resonance factor).
#: The response is ``1 + factor * depth * L``: a dip in transmission (factor
#: < 0) and a rise in reflection (factor > 0). S12's dip is 80 % of S21's.
_RESPONSES: dict[SParameter, tuple[float, float, float]] = {
    "S21": (1.0, 0.0, -1.0),
    "S12": (1.0, 0.0, -0.8),
    "S11": (0.1, 1.0, 0.5),
    "S22": (0.09, 1.2, 0.4),
}


@dataclass
class SimulatedVnaSample:
    """Sample parameters for the synthetic resonance."""

    g_factor: float = 2.0
    meff_emu_cc: float = 140.0
    linewidth_hwhm_ghz: float = 0.05
    depth: float = 0.2
    noise: float = 1e-5


@dataclass
class _VnaState:
    calibration: VnaCalibration
    sample: SimulatedVnaSample
    rng: random.Random
    magnet_channel: int = 1
    aux_v: list[float] = field(default_factory=lambda: [0.0, 0.0, 0.0, 0.0])
    sweep: VnaSweepSettings = field(default_factory=VnaSweepSettings)
    rf_on: bool = False
    continuous: bool = True
    captures: int = 0
    #: Captures that also ran the reverse sweep (S12 or S22 ticked).
    reverse_sweeps: int = 0
    fail_on_capture: int | None = None
    #: Capture number that times out and leaves the VNA busy, as a real ZNB
    #: does when its trigger never fires (tests).
    stuck_on_capture: int | None = None
    #: True while busy: commands are silently ignored until ``abort``.
    busy: bool = False
    #: The output never turns off (tests of the shutdown check).
    ignores_output_off: bool = False
    #: Fractional gain change per capture, like a slowly drifting setup.
    gain_drift_per_capture: float = 0.0
    #: Field the magnet gives beyond Aux Out x Oe/V, as seen by the gaussmeter.
    remanence_oe: float = 0.0
    #: Every gaussmeter reading raises (tests).
    field_meter_fails: bool = False
    #: Field (Oe) at each capture, in order (tests).
    captured_at_oe: list[float] = field(default_factory=list)
    commands: list[str] = field(default_factory=list)

    def field_oe(self) -> float:
        return field_for_aux_voltage(
            self.aux_v[self.magnet_channel - 1], self.calibration
        )


def kittel_frequency_ghz(field_oe: float, sample: SimulatedVnaSample) -> float:
    """In-plane Kittel frequency (GHz) for the simulated sample, 0 if none."""
    h = abs(field_oe)
    product = h * (h + 4 * math.pi * sample.meff_emu_cc)
    if product <= 0:
        return 0.0
    return sample.g_factor * _GHZ_PER_OE_PER_G * math.sqrt(product)


class SimulatedMagnetLockIn:
    """Simulated SR830 used only for its Aux Out (the magnet)."""

    def __init__(self, state: _VnaState) -> None:
        """Attach to the shared simulated state."""
        self._state = state

    def identify(self) -> str:
        """Return a simulated identification string."""
        return "Simulated,SR830,0,1.0"

    def configure(self, settings: LockInSettings) -> None:
        """Accept settings (unused in VNA mode)."""
        del settings

    def auto_reserve(self) -> None:
        """Do nothing: VNA mode never reads the lock-in signal."""

    def auto_phase(self) -> None:
        """Do nothing: VNA mode never reads the lock-in signal."""

    def set_sine_amplitude(self, volts_rms: float) -> None:
        """Accept a sine amplitude (unused in VNA mode)."""
        del volts_rms

    def set_aux_output(self, channel: int, volts: float) -> None:
        """Set a simulated Aux Out."""
        self._state.commands.append(f"AUXV {channel},{volts:.3f}")
        self._state.aux_v[channel - 1] = volts

    def read_aux_output(self, channel: int) -> float:
        """Return a simulated Aux Out."""
        return self._state.aux_v[channel - 1]

    def read_signal(self) -> tuple[float, float]:
        """Return zeros: VNA mode never reads the lock-in signal."""
        return 0.0, 0.0


class SimulatedVnaFieldMeter:
    """Simulated Lake Shore 425 in the VNA magnet, returning raw readings."""

    def __init__(self, state: _VnaState) -> None:
        """Attach to the shared simulated state."""
        self._state = state

    def identify(self) -> str:
        """Return a simulated identification string."""
        return "Simulated,MODEL425,0,1.0"

    def read_field(self) -> float:
        """Return the raw reading that the calibration maps to the true field.

        Raises:
            ConnectionError: when ``field_meter_fails`` is set (tests).
        """
        state = self._state
        state.commands.append("read_field")
        if state.field_meter_fails:
            raise ConnectionError("simulated gaussmeter does not answer")
        true_field = state.field_oe() + state.remanence_oe + state.rng.gauss(0, 0.05)
        return gaussmeter_raw_for_field(true_field, state.calibration)


class SimulatedVna:
    """Simulated R&S VNA."""

    def __init__(self, state: _VnaState) -> None:
        """Attach to the shared simulated state."""
        self._state = state

    def identify(self) -> str:
        """Return a simulated identification string."""
        return "Simulated,ZNB,0,1.0"

    def configure(self, sweep: VnaSweepSettings) -> None:
        """Store the sweep and switch to single-sweep mode."""
        self._state.commands.append("configure")
        self._state.sweep = sweep
        self._state.continuous = False

    def set_output(self, enabled: bool) -> None:
        """Turn the simulated RF output on or off."""
        state = self._state
        state.commands.append(f"output {enabled}")
        if state.busy or (state.ignores_output_off and not enabled):
            return  # dropped silently, like the real VNA
        state.rf_on = enabled

    def output_enabled(self) -> bool:
        """Return the simulated RF output state."""
        self._state.commands.append("output check")
        return self._state.rf_on

    def abort(self) -> None:
        """Clear the busy state, like a VISA device clear."""
        self._state.commands.append("abort")
        self._state.busy = False

    def capture(self) -> dict[SParameter, list[complex]]:
        """Return each ticked S-parameter: background x response, plus noise.

        Raises:
            RuntimeError: on the capture numbered ``fail_on_capture`` (tests).
            TimeoutError: on the capture numbered ``stuck_on_capture``, which
                also leaves the VNA busy (tests).
        """
        state = self._state
        state.captures += 1
        state.commands.append("capture")
        if state.fail_on_capture == state.captures:
            raise RuntimeError("simulated capture failure")
        if state.stuck_on_capture == state.captures:
            state.busy = True
            raise TimeoutError("simulated VISA timeout: the sweep never completed")
        sweep = state.sweep
        if sweep.needs_reverse_sweep:
            state.reverse_sweeps += 1
        axis = frequency_axis_hz(
            sweep.start_ghz * 1e9, sweep.stop_ghz * 1e9, sweep.points
        )
        sample = state.sample
        state.captured_at_oe.append(state.field_oe())
        f_res = kittel_frequency_ghz(state.field_oe(), sample)
        width = sample.linewidth_hwhm_ghz
        gain = 1.0 + state.gain_drift_per_capture * (state.captures - 1)
        # Averaging N sweeps divides the noise amplitude by sqrt(N).
        sigma = sample.noise / math.sqrt(sweep.averages)
        traces: dict[SParameter, list[complex]] = {}
        for s_parameter in sweep.s_parameters:
            scale, delay_ns, factor = _RESPONSES[s_parameter]
            trace = []
            for hz in axis:
                ghz = hz / 1e9
                # Cable-like background: falling magnitude and a 2 ns delay.
                background = (
                    scale
                    * gain
                    * (0.5 - 0.01 * ghz)
                    * cmath.exp(-2j * math.pi * ghz * (2.0 + delay_ns))
                )
                response = 1.0
                if state.rf_on and f_res > 0:
                    lorentzian = width / (width + 1j * (ghz - f_res))
                    response = 1.0 + factor * sample.depth * lorentzian
                noise = complex(state.rng.gauss(0, sigma), state.rng.gauss(0, sigma))
                if not state.rf_on:
                    background = 0.0
                trace.append(background * response + noise)
            traces[s_parameter] = trace
        return traces

    def stop_sweeping(self) -> None:
        """Turn continuous sweeping off (ignored while busy, like the ZNB)."""
        self._state.commands.append("stop sweeping")
        if not self._state.busy:
            self._state.continuous = False


@dataclass
class SimulatedVnaLab:
    """A simulated VNA lab plus direct access to its state for tests."""

    lab: VnaLab
    state: _VnaState


def create_simulated_vna_lab(
    calibration: VnaCalibration | None = None,
    sample: SimulatedVnaSample | None = None,
    magnet_aux_channel: int = 1,
    seed: int = 1,
) -> SimulatedVnaLab:
    """Build a simulated SR830 and VNA sharing one state.

    ``calibration`` should match the run's ``VnaCalibration`` so the
    simulated field equals the field the run asks for.
    """
    state = _VnaState(
        calibration=calibration or VnaCalibration(),
        sample=sample or SimulatedVnaSample(),
        rng=random.Random(seed),  # noqa: S311 - simulation noise, not security
        magnet_channel=magnet_aux_channel,
    )
    lab = VnaLab(
        lockin=SimulatedMagnetLockIn(state),
        vna=SimulatedVna(state),
        field_meter=SimulatedVnaFieldMeter(state),
        magnet_aux_channel=magnet_aux_channel,
        close=lambda: None,
    )
    return SimulatedVnaLab(lab=lab, state=state)
