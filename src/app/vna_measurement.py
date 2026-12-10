"""The VNA run engine: backgrounds, one sweep per field, always shut down safely.

A run:

1. saves ``<prefix>-settings.json`` (settings, instrument identities, app
   version), configures the VNA (including averaging) and turns its output on;
2. with ``background_mode="once"``, ramps to the background field and
   captures and saves one background;
3. for each field: with ``background_mode="each_field"`` (the default),
   first ramps to the background field and captures and saves a fresh
   background; then ramps to the field, waits, reads the gaussmeter,
   captures, divides by the
   background, divides that by the previous field's normalized trace (the
   field difference), and saves the trace. Every background is also
   preceded by one gaussmeter reading; a failed reading fails the run
   before the sweep, so nothing is saved without its field;

   Each capture is one trigger that returns every ticked S-parameter
   (S21/S11 from the forward sweep, S12/S22 from the reverse sweep). Each
   S-parameter is divided by its own background and compared with its own
   previous field, and saved in its own file;
4. however it ends (finished, stopped or failed), aborts any pending VNA
   operation, turns the output off and checks it, turns continuous
   sweeping off (the VNA is left idle), and ramps the field to zero.

Only one run, lock-in or VNA, is active at a time (:class:`RunGuard`).
"""

import logging
import math
import threading
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime

from app.instruments.base import VectorNetworkAnalyzer, VnaLab
from app.instruments.magnet import AuxOutMagnet
from app.magnet import (
    NonlinearConfirmationError,
    SupplyResolutionError,
    resolve_supply,
)
from app.models import RunState, SweepState
from app.run_guard import RunConflictError, RunGuard
from app.version import app_version
from app.vna_models import (
    MAX_TRACE_PREVIEW_POINTS,
    SParameter,
    VnaFieldStep,
    VnaLimits,
    VnaRunSettings,
    VnaRunStatus,
    VnaTrace,
    VnaTraceSummary,
)
from app.vna_processing import (
    amplitude_db,
    aux_voltage_for_field,
    check_vna_limits,
    decimation_indices,
    field_difference_db,
    field_for_aux_voltage,
    frequency_axis_hz,
    gaussmeter_field_oe,
    normalize,
    plan_field_steps,
    vna_field_warnings,
)
from app.vna_storage import (
    BACKGROUND_HEADER,
    TRACE_HEADER,
    VnaTraceStore,
    background_relative_paths,
    settings_relative_path,
    trace_relative_paths,
)

__all__ = [
    "RunConflictError",
    "VnaRunSettingsError",
    "VnaRunner",
    "check_vna_limits",
]

logger = logging.getLogger(__name__)

#: Mode name used with the shared :class:`RunGuard`.
VNA_MODE = "VNA"
_MAX_KEPT_RUNS = 20

#: One complex trace per S-parameter, as :meth:`VectorNetworkAnalyzer.capture`
#: returns them.
Traces = dict[SParameter, list[complex]]


class VnaRunSettingsError(ValueError):
    """Raised when settings break a safety limit or would overwrite a file."""

    def __init__(self, errors: list[str]) -> None:
        """Keep every problem so the API can report them together."""
        super().__init__("; ".join(errors))
        self.errors = errors


class _Stopped(Exception):  # noqa: N818 - control flow, not an error
    """Raised when Stop is pressed before the first measurement."""


class _VnaRun:
    """Mutable state of one VNA run, guarded by ``lock``."""

    def __init__(self, settings: VnaRunSettings, steps: list[VnaFieldStep]) -> None:
        self.run_id = uuid.uuid4().hex
        self.settings = settings
        self.steps = steps
        self.lock = threading.Lock()
        self.state = RunState.RUNNING
        self.started_at = datetime.now(UTC)
        self.finished_at: datetime | None = None
        self.current_index: int | None = None
        self.background_file_names = background_relative_paths(settings)
        self.background_file_name = self.background_file_names[
            settings.sweep.s_parameters[0]
        ]
        self.background_saved = False
        self.background_sample_field_oe: float | None = None
        self.remanence_oe: float | None = None
        self.remanence_probe_oe: float | None = None
        self.final_remanence_oe: float | None = None
        self.settings_file_name = settings_relative_path(settings)
        self.traces = [
            VnaTraceSummary(
                index=s.index,
                field_oe=s.field_oe,
                aux_voltage_v=s.aux_voltage_v,
                state=SweepState.PENDING,
                file_name=s.file_name,
                background_file_name=s.background_file_name,
                file_names=s.file_names,
                background_file_names=s.background_file_names,
                saved=False,
            )
            for s in steps
        ]
        self.previews: dict[int, dict[SParameter, VnaTrace]] = {}
        self.error: str | None = None
        self.shutdown_errors: list[str] = []
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None

    def snapshot(self) -> VnaRunStatus:
        with self.lock:
            return VnaRunStatus(
                run_id=self.run_id,
                state=self.state,
                started_at=self.started_at,
                finished_at=self.finished_at,
                current_index=self.current_index,
                background_file_name=self.background_file_name,
                background_file_names=dict(self.background_file_names),
                background_saved=self.background_saved,
                background_sample_field_oe=self.background_sample_field_oe,
                settings_file_name=self.settings_file_name,
                traces=[t.model_copy() for t in self.traces],
                error=self.error,
                shutdown_errors=list(self.shutdown_errors),
                settings=self.settings,
                remanence_oe=self.remanence_oe,
                remanence_probe_oe=self.remanence_probe_oe,
                final_remanence_oe=self.final_remanence_oe,
            )

    def set_trace(self, index: int, **changes: object) -> None:
        with self.lock:
            self.traces[index] = self.traces[index].model_copy(update=changes)


class VnaRunner:
    """Starts VNA runs, tracks their status, and serializes access to the lab."""

    def __init__(
        self,
        lab_factory: Callable[[], VnaLab],
        store: VnaTraceStore,
        limits: VnaLimits,
        guard: RunGuard,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """Create a runner; the lab is opened lazily on first use."""
        self._lab_factory = lab_factory
        self._lab: VnaLab | None = None
        self._store = store
        self._limits = limits
        self._guard = guard
        self._sleep = sleep
        self._lock = threading.Lock()
        self._runs: dict[str, _VnaRun] = {}
        self._order: list[str] = []

    @property
    def limits(self) -> VnaLimits:
        """The active VNA safety limits."""
        return self._limits

    def _get_lab(self) -> VnaLab:
        if self._lab is None:
            self._lab = self._lab_factory()
        return self._lab

    def identify(self) -> dict[str, str]:
        """Return identification strings for the SR830, gaussmeter and VNA.

        Raises:
            RunConflictError: if any run is active.
            Exception: whatever the instrument layer raises.
        """
        with self._lock:
            owner = self._guard.owner
            if owner is not None:
                raise RunConflictError(f"instruments are busy with a {owner} run")
            lab = self._get_lab()
            return {
                "lockin": lab.lockin.identify(),
                "field_meter": lab.field_meter.identify(),
                "vna": lab.vna.identify(),
            }

    def start(self, settings: VnaRunSettings) -> VnaRunStatus:
        """Validate ``settings`` and start a run in a background thread.

        Raises:
            VnaRunSettingsError: if a limit is broken or the settings file
                (written first by every run with this prefix and folder)
                already exists. Trace names hold the sample field, so they
                are known only when saved; the store never overwrites them.
            NonlinearConfirmationError: if a field is above the linear
                field limit and ``settings.confirm_nonlinear`` is false.
            RunConflictError: if any run (lock-in or VNA) is active.
        """
        try:
            settings = resolve_supply(settings, self._limits.magnet)
        except SupplyResolutionError as exc:
            raise VnaRunSettingsError(exc.errors) from exc
        errors = check_vna_limits(settings, self._limits)
        steps, _ = plan_field_steps(settings)
        if not steps:
            errors.append("the field plan is empty")
        errors.extend(
            f"{name} already exists (choose another prefix or folder)"
            for name in self._store.existing([settings_relative_path(settings)])
        )
        if errors:
            raise VnaRunSettingsError(errors)
        warnings = vna_field_warnings(settings, self._limits)
        if warnings and not settings.confirm_nonlinear:
            raise NonlinearConfirmationError(warnings)
        with self._lock:
            self._guard.claim(VNA_MODE)
            try:
                lab = self._get_lab()
                run = _VnaRun(settings, steps)
                self._runs[run.run_id] = run
                self._order.append(run.run_id)
                while len(self._order) > _MAX_KEPT_RUNS:
                    del self._runs[self._order.pop(0)]
                run.thread = threading.Thread(
                    target=self._execute, args=(run, lab), name=f"vna-{run.run_id[:8]}"
                )
                run.thread.start()
            except Exception:
                self._guard.release(VNA_MODE)
                raise
        return run.snapshot()

    def status(self, run_id: str) -> VnaRunStatus:
        """Return a run's status.

        Raises:
            KeyError: if the run is unknown.
        """
        return self._runs[run_id].snapshot()

    def latest_run_id(self) -> str | None:
        """Return the most recent run's ID, if any."""
        with self._lock:
            return self._order[-1] if self._order else None

    def stop(self, run_id: str) -> None:
        """Ask the run to stop; it then shuts down safely.

        Raises:
            KeyError: if the run is unknown.
        """
        self._runs[run_id].stop_event.set()

    def wait(self, run_id: str, timeout_s: float | None = None) -> VnaRunStatus:
        """Block until the run's thread ends (for tests and the smoke check)."""
        run = self._runs[run_id]
        if run.thread is not None:
            run.thread.join(timeout_s)
        return run.snapshot()

    def trace(
        self,
        run_id: str,
        index: int,
        max_points: int,
        s_parameter: SParameter | None = None,
    ) -> VnaTrace:
        """Return a measured trace, decimated to at most ``max_points``.

        ``s_parameter`` defaults to the run's first S-parameter.

        Raises:
            KeyError: if the run or the trace is unknown, not yet measured,
                or the S-parameter was not measured in this run.
            ValueError: if ``max_points`` is outside 1..MAX_TRACE_PREVIEW_POINTS.
        """
        if not 1 <= max_points <= MAX_TRACE_PREVIEW_POINTS:
            raise ValueError(f"max_points must be 1-{MAX_TRACE_PREVIEW_POINTS}")
        run = self._runs[run_id]
        wanted = s_parameter or run.settings.sweep.s_parameters[0]
        with run.lock:
            preview = run.previews[index][wanted]
        keep = decimation_indices(len(preview.frequency_ghz), max_points)
        difference = preview.difference_db
        return preview.model_copy(
            update={
                "frequency_ghz": [preview.frequency_ghz[i] for i in keep],
                "amplitude_db": [preview.amplitude_db[i] for i in keep],
                "real": [preview.real[i] for i in keep],
                "imag": [preview.imag[i] for i in keep],
                "difference_db": (
                    None if difference is None else [difference[i] for i in keep]
                ),
            }
        )

    # The run thread -----------------------------------------------------

    def _execute(self, run: _VnaRun, lab: VnaLab) -> None:
        settings = run.settings
        magnet: AuxOutMagnet | None = None
        final_state = RunState.FINISHED
        try:
            magnet = AuxOutMagnet(lab.lockin, lab.magnet_aux_channel)
            if not self._read_start_remanence(run, lab, magnet):
                raise _Stopped
            self._save_settings(run, lab)
            lab.vna.configure(settings.sweep)
            lab.vna.set_output(True)
            axis = frequency_axis_hz(
                settings.sweep.start_ghz * 1e9,
                settings.sweep.stop_ghz * 1e9,
                settings.sweep.points,
            )
            self._measure_all(run, lab, magnet, axis)
            if run.stop_event.is_set():
                final_state = RunState.STOPPED
        except _Stopped:
            final_state = RunState.STOPPED
        except Exception as exc:
            logger.exception("VNA run %s failed", run.run_id)
            final_state = RunState.FAILED
            with run.lock:
                run.error = f"{type(exc).__name__}: {exc}"
            if run.current_index is not None:
                run.set_trace(run.current_index, state=SweepState.FAILED)
        finally:
            shutdown_errors = self._safe_shutdown(lab, magnet, settings)
            if magnet is not None and not shutdown_errors:
                try:
                    self._sleep(settings.settle_wait_ms / 1000)
                    _, final = self._read_remanence(lab, settings)
                    with run.lock:
                        run.final_remanence_oe = final
                except Exception as exc:
                    logger.exception("final remanence reading failed")
                    shutdown_errors.append(f"{type(exc).__name__}: {exc}")
            with run.lock:
                run.shutdown_errors = shutdown_errors
                if shutdown_errors:
                    final_state = RunState.FAILED
                run.state = final_state
                run.finished_at = datetime.now(UTC)
                run.current_index = None
            self._guard.release(VNA_MODE)

    def _ramp(self, run: _VnaRun, magnet: AuxOutMagnet, volts: float) -> bool:
        settings = run.settings
        return magnet.ramp_to(
            volts,
            settings.ramp_step_v,
            settings.ramp_wait_ms / 1000,
            self._sleep,
            should_abort=run.stop_event.is_set,
        )

    def _read_start_remanence(
        self, run: _VnaRun, lab: VnaLab, magnet: AuxOutMagnet
    ) -> bool:
        """Ramp to 0 V, settle and read the remanence (RF is still off).

        Returns False if the run was stopped first.
        """
        if not self._ramp(run, magnet, 0.0):
            return False
        self._sleep(run.settings.settle_wait_ms / 1000)
        probe, remanence = self._read_remanence(lab, run.settings)
        with run.lock:
            run.remanence_probe_oe = probe
            run.remanence_oe = remanence
        return True

    @classmethod
    def _read_remanence(
        cls, lab: VnaLab, settings: VnaRunSettings
    ) -> tuple[float, float]:
        """Return the probe reading at 0 V and the field at the sample (Oe).

        Raises:
            RuntimeError: if the gaussmeter cannot be read.
        """
        try:
            return cls._read_field(lab, settings)
        except RuntimeError as exc:
            raise RuntimeError(f"remanence reading failed ({exc})") from exc

    def _save_settings(self, run: _VnaRun, lab: VnaLab) -> None:
        """Write the run's settings, instrument identities and app version."""
        self._store.write_json(
            run.settings_file_name,
            {
                "run_id": run.run_id,
                "started_at": run.started_at.isoformat(),
                "app_version": app_version(),
                "instruments": {
                    "vna": lab.vna.identify(),
                    "lockin": lab.lockin.identify(),
                    "field_meter": lab.field_meter.identify(),
                },
                "remanence_oe": run.remanence_oe,
                "remanence_probe_oe": run.remanence_probe_oe,
                "settings": run.settings.model_dump(mode="json"),
            },
        )

    def _measure_all(
        self, run: _VnaRun, lab: VnaLab, magnet: AuxOutMagnet, axis: list[float]
    ) -> None:
        """Take the backgrounds and one trace per field, until done or stopped."""
        each_field = run.settings.background_mode == "each_field"
        background: Traces | None = None
        background_names: dict[SParameter, str] = {}
        if not each_field:
            measured = self._measure_background(run, lab, magnet, axis, 0)
            if measured is None:
                return
            background, background_names = measured
        previous: Traces | None = None
        for step in run.steps:
            if run.stop_event.is_set():
                return
            with run.lock:
                run.current_index = step.index
            run.set_trace(step.index, state=SweepState.MEASURING)
            if each_field:
                measured = self._measure_background(run, lab, magnet, axis, step.index)
                if measured is None:
                    run.set_trace(step.index, state=SweepState.STOPPED)
                    return
                background, background_names = measured
            if background is None:  # set above in either mode
                raise RuntimeError("no background trace to normalize by")
            first = run.settings.sweep.s_parameters[0]
            run.set_trace(
                step.index,
                background_file_name=background_names[first],
                background_file_names=dict(background_names),
            )
            normalized = self._measure_field(
                run, lab, magnet, step, axis, background, previous
            )
            if normalized is not None:
                previous = normalized

    def _measure_background(
        self,
        run: _VnaRun,
        lab: VnaLab,
        magnet: AuxOutMagnet,
        axis: list[float],
        index: int,
    ) -> tuple[Traces, dict[SParameter, str]] | None:
        """Ramp to the background field, read the field, capture and save.

        Returns each S-parameter's background and file name, or None if
        stopped.
        """
        settings = run.settings
        volts = aux_voltage_for_field(
            settings.background_field_oe, settings.calibration
        )
        if not self._ramp(run, magnet, volts):
            return None
        self._sleep(settings.background_wait_ms / 1000)
        if run.stop_event.is_set():
            return None
        probe_field_oe, sample_field_oe = self._read_field(lab, settings)
        backgrounds = _checked_capture(lab.vna, settings, axis)
        field = field_for_aux_voltage(volts, settings.calibration)
        file_names = background_relative_paths(settings, index, sample_field_oe)
        for s_parameter, background in backgrounds.items():
            self._store.write_rows(
                file_names[s_parameter],
                BACKGROUND_HEADER,
                [
                    (
                        hz,
                        field,
                        b.real,
                        b.imag,
                        volts,
                        probe_field_oe,
                        sample_field_oe,
                        run.remanence_oe,
                    )
                    for hz, b in zip(axis, background, strict=True)
                ],
            )
        with run.lock:
            if not run.background_saved:  # the status names the first one
                run.background_file_names = dict(file_names)
                run.background_file_name = file_names[settings.sweep.s_parameters[0]]
            run.background_saved = True
            run.background_sample_field_oe = sample_field_oe
        return backgrounds, file_names

    @staticmethod
    def _read_field(lab: VnaLab, settings: VnaRunSettings) -> tuple[float, float]:
        """Return the probe reading (below the sample) and the field at the sample.

        Raises:
            RuntimeError: if the gaussmeter cannot be read.
        """
        try:
            raw = lab.field_meter.read_field()
        except Exception as exc:
            raise RuntimeError(
                f"gaussmeter reading failed: {type(exc).__name__}: {exc}"
            ) from exc
        return raw, gaussmeter_field_oe(raw, settings.calibration)

    def _measure_field(
        self,
        run: _VnaRun,
        lab: VnaLab,
        magnet: AuxOutMagnet,
        step: VnaFieldStep,
        axis: list[float],
        background: Traces,
        previous: Traces | None,
    ) -> Traces | None:
        """Measure and save one field; return its normalized traces.

        ``previous`` holds the last measured field's normalized traces, for
        the field difference. Every S-parameter comes from the same capture
        and is divided by its own background and previous trace. Returns
        None if the run was stopped first.
        """
        if not self._ramp(run, magnet, step.aux_voltage_v):
            run.set_trace(step.index, state=SweepState.STOPPED)
            return None
        self._sleep(run.settings.settle_wait_ms / 1000)
        if run.stop_event.is_set():
            run.set_trace(step.index, state=SweepState.STOPPED)
            return None
        probe_field_oe, sample_field_oe = self._read_field(lab, run.settings)
        run.set_trace(
            step.index, sample_field_oe=sample_field_oe, probe_field_oe=probe_field_oe
        )
        raws = _checked_capture(lab.vna, run.settings, axis)
        file_names = trace_relative_paths(
            run.settings, step.index, step.field_oe, sample_field_oe
        )
        keep = decimation_indices(len(axis), MAX_TRACE_PREVIEW_POINTS)
        volts = step.aux_voltage_v
        normalized_all: Traces = {}
        previews: dict[SParameter, VnaTrace] = {}
        for s_parameter, raw in raws.items():
            normalized = normalize(raw, background[s_parameter])
            db = amplitude_db(normalized)
            difference = (
                None
                if previous is None
                else field_difference_db(normalized, previous[s_parameter])
            )
            diff_column = difference or [math.nan] * len(axis)
            self._store.write_rows(
                file_names[s_parameter],
                TRACE_HEADER,
                [
                    (
                        hz,
                        step.field_oe,
                        a,
                        n.imag,
                        n.real,
                        r.real,
                        r.imag,
                        d,
                        volts,
                        probe_field_oe,
                        sample_field_oe,
                        run.remanence_oe,
                    )
                    for hz, a, n, r, d in zip(
                        axis, db, normalized, raw, diff_column, strict=True
                    )
                ],
            )
            normalized_all[s_parameter] = normalized
            previews[s_parameter] = VnaTrace(
                index=step.index,
                field_oe=step.field_oe,
                s_parameter=s_parameter,
                total_points=len(axis),
                frequency_ghz=[axis[i] / 1e9 for i in keep],
                amplitude_db=[db[i] for i in keep],
                real=[normalized[i].real for i in keep],
                imag=[normalized[i].imag for i in keep],
                difference_db=(
                    None if difference is None else [difference[i] for i in keep]
                ),
            )
        with run.lock:
            run.previews[step.index] = previews
        run.set_trace(
            step.index,
            state=SweepState.COMPLETE,
            saved=True,
            file_name=file_names[run.settings.sweep.s_parameters[0]],
            file_names=file_names,
        )
        return normalized_all

    def _safe_shutdown(
        self, lab: VnaLab, magnet: AuxOutMagnet | None, settings: VnaRunSettings
    ) -> list[str]:
        """Make the VNA safe and ramp the field to zero; report failures.

        Every step runs even if an earlier one fails:

        1. abort any pending VNA operation (device clear). A VNA still waiting
           on a sweep silently drops commands, including ``OUTP1 OFF``;
        2. turn the RF output off;
        3. read the output back, retry once, and fail if it is still on;
        4. turn continuous sweeping off, so the VNA is idle between runs;
        5. ramp the field to zero.
        """
        errors: list[str] = []
        steps: list[tuple[str, Callable[[], object]]] = [
            ("VNA abort", lab.vna.abort),
            ("VNA output off", lambda: lab.vna.set_output(False)),
            ("VNA output check", lambda: _confirm_output_off(lab.vna)),
            ("VNA stop sweeping", lab.vna.stop_sweeping),
        ]
        if magnet is not None:
            steps.append(
                (
                    "field ramp-down",
                    lambda: magnet.ramp_to(
                        0.0,
                        settings.ramp_step_v,
                        settings.ramp_wait_ms / 1000,
                        self._sleep,
                    ),
                )
            )
        else:
            errors.append("field ramp-down: magnet state unknown, Aux Out not changed")
        for label, action in steps:
            try:
                action()
            except Exception as exc:
                logger.exception("VNA shutdown step %s failed", label)
                errors.append(f"{label}: {type(exc).__name__}: {exc}")
        return errors


def _checked_capture(
    vna: VectorNetworkAnalyzer, settings: VnaRunSettings, axis: list[float]
) -> Traces:
    """Capture once and check every ticked S-parameter came back, full length.

    Raises:
        ValueError: if the VNA returned other S-parameters than ticked, or a
            trace with the wrong number of points.
    """
    traces = vna.capture()
    wanted = settings.sweep.s_parameters
    if sorted(traces) != sorted(wanted):
        raise ValueError(f"VNA returned {sorted(traces)}; expected {sorted(wanted)}")
    for s_parameter, trace in traces.items():
        if len(trace) != len(axis):
            raise ValueError(
                f"VNA returned {len(trace)} points for {s_parameter}; "
                f"expected {len(axis)}"
            )
    return {s: traces[s] for s in wanted}


def _confirm_output_off(vna: VectorNetworkAnalyzer) -> None:
    """Read the RF output state; resend "off" once if it is still on.

    Raises:
        RuntimeError: if the VNA still reports its RF output on.
    """
    if not vna.output_enabled():
        return
    vna.set_output(False)
    if vna.output_enabled():
        raise RuntimeError("RF output still on after two OUTP1 OFF commands")
