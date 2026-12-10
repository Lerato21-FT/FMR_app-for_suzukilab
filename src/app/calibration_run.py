"""Run a field calibration: a centre pass (or a saved one), then a below pass.

Both passes go through the same Aux Out voltages with the same magnetic
history: ramp to the largest field first and wait (saturate), then step
through the fields in order, reading the probe after each settle wait, then
ramp back to 0 V. Before each pass the run waits for the user to put the
probe in place and press Continue. The fit is done when the below pass is in.

Safety: the run holds the shared run guard from start to end (so no lock-in
or VNA run can start, even while it waits for the user), every voltage and
field is checked against the limits before anything is sent, the
modulation is off throughout, and the magnet is ramped to 0 V however the
run ends. The RF source and the VNA are never opened.
"""

import logging
import math
import threading
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime

from app.calibration_models import (
    CalibrationPreview,
    CalibrationState,
    CalibrationStatus,
    FieldCalibration,
    FieldCalibrationSettings,
    FieldPass,
    FieldPassPoint,
    LivePoint,
    ProbePosition,
)
from app.calibration_storage import CalibrationStore
from app.field_fit import fit_calibration
from app.instruments.base import FieldLab
from app.instruments.magnet import AuxOutMagnet
from app.models import SR830_AUX_RESOLUTION_V, SR830_MIN_SINE_V, Limits
from app.run_guard import RunGuard

logger = logging.getLogger(__name__)

CALIBRATION_MODE = "calibration"
_MAX_KEPT_RUNS = 5
_MAX_POINTS = 2000
_POLL_S = 0.05
_EPS = 1e-9

INSTRUCTIONS: dict[ProbePosition, str] = {
    "center": "Put the Hall probe at the sample position (the centre), then "
    "press Continue.",
    "below": "Put the Hall probe at its measurement position below the sample, "
    "then press Continue.",
}


class CalibrationSettingsError(ValueError):
    """The calibration settings break a limit or name no usable centre pass."""

    def __init__(self, errors: list[str]) -> None:
        """Keep every problem so the API can report them together."""
        super().__init__("; ".join(errors))
        self.errors = errors


class CalibrationConflictError(RuntimeError):
    """Continue was pressed when the run was not waiting for the probe."""


def _fields(start: float, stop: float, step: float) -> list[float]:
    """Fields from ``start`` to ``stop`` inclusive, ``step`` apart.

    When the span is not a whole number of steps, the last step is shorter
    and lands on ``stop``.
    """
    span = stop - start
    sign = 1.0 if span >= 0 else -1.0
    count = math.floor(abs(span) / step + _EPS)
    fields = [start + sign * i * step for i in range(count + 1)]
    if abs(fields[-1] - stop) > _EPS:
        fields.append(stop)
    return fields


def plan_voltages(
    settings: FieldCalibrationSettings, limits: Limits
) -> tuple[list[float], list[str]]:
    """Return the pass's Aux Out voltages (whole mV) and any limit problems.

    A voltage whose rounding would put its nominal field just past the
    supply's maximum is moved 1 mV toward zero, so the default stop (the
    maximum itself) stays inside the limit.
    """
    supply = limits.magnet.supply(settings.magnet_supply)
    per_volt = supply.field_per_volt_oe
    sign = -1.0 if settings.aux_output_inverted else 1.0
    stop = (
        supply.max_field_oe
        if settings.field_stop_oe is None
        else settings.field_stop_oe
    )
    errors: list[str] = []
    if abs(stop - settings.field_start_oe) < _EPS:
        return [], ["field_start_oe and field_stop_oe must differ"]
    voltages: list[float] = []
    for field in _fields(settings.field_start_oe, stop, settings.field_step_oe):
        if abs(field) > supply.max_field_oe + _EPS:
            errors.append(
                f"field {field:.0f} Oe exceeds the {supply.max_field_oe:.0f} Oe "
                f"limit ({settings.magnet_supply} supply)"
            )
            continue
        volts = round(sign * field / per_volt, 3)
        if abs(volts) * per_volt > supply.max_field_oe:
            volts = round(volts - math.copysign(SR830_AUX_RESOLUTION_V, volts), 3)
        if abs(volts) > limits.max_aux_voltage_v:
            errors.append(
                f"field {field:.0f} Oe needs Aux Out {volts} V, beyond the "
                f"{limits.max_aux_voltage_v} V limit"
            )
            continue
        if not voltages or voltages[-1] != volts:
            voltages.append(volts)
    if len(voltages) < 2:
        errors.append("a calibration needs at least two different fields")
    if len(voltages) > _MAX_POINTS:
        errors.append(f"{len(voltages)} points is more than the {_MAX_POINTS} allowed")
    if settings.ramp_step_v > limits.max_ramp_step_v:
        errors.append(
            f"ramp_step_v exceeds the {limits.max_ramp_step_v} V per step limit"
        )
    return voltages, errors


class _Run:
    """Mutable state of one calibration run, guarded by ``lock``."""

    def __init__(
        self, settings: FieldCalibrationSettings, center: FieldPass | None
    ) -> None:
        self.run_id = uuid.uuid4().hex
        self.settings = settings
        self.center = center
        self.lock = threading.Lock()
        self.state: CalibrationState = "measuring"
        self.stage: ProbePosition | None = "below" if center else "center"
        self.instruction: str | None = None
        self.started_at = datetime.now(UTC)
        self.finished_at: datetime | None = None
        self.points: list[LivePoint] = []
        self.result: FieldCalibration | None = None
        self.error: str | None = None
        self.shutdown_errors: list[str] = []
        self.stop_event = threading.Event()
        self.continue_event = threading.Event()
        self.thread: threading.Thread | None = None

    def update(self, **changes: object) -> None:
        with self.lock:
            for key, value in changes.items():
                setattr(self, key, value)

    def add_point(self, position: ProbePosition, point: FieldPassPoint) -> None:
        with self.lock:
            self.points.append(
                LivePoint(
                    index=len(self.points), position=position, **point.model_dump()
                )
            )

    def snapshot(self, since: int) -> CalibrationStatus:
        with self.lock:
            return CalibrationStatus(
                run_id=self.run_id,
                state=self.state,
                stage=self.stage,
                instruction=self.instruction,
                started_at=self.started_at,
                finished_at=self.finished_at,
                points=self.points[since:],
                next_index=len(self.points),
                center_file=self.center.file_name if self.center else None,
                result=self.result,
                error=self.error,
                shutdown_errors=list(self.shutdown_errors),
                settings=self.settings,
            )


class CalibrationRunner:
    """Starts calibrations in a background thread and reports their status."""

    def __init__(
        self,
        lab_factory: Callable[[], FieldLab],
        store: CalibrationStore,
        limits: Limits,
        guard: RunGuard,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """Keep the collaborators; no instrument is opened until a run starts."""
        self._lab_factory = lab_factory
        self._store = store
        self.limits = limits
        self._guard = guard
        self._sleep = sleep
        self._lock = threading.Lock()
        self._runs: dict[str, _Run] = {}
        self._order: list[str] = []

    @property
    def store(self) -> CalibrationStore:
        """Where calibrations are saved."""
        return self._store

    # Planning -------------------------------------------------------------

    def _center_pass(
        self, settings: FieldCalibrationSettings
    ) -> tuple[FieldPass | None, list[str]]:
        """Return the centre pass to load (load mode), or the reason there is none."""
        if settings.center_source == "measure":
            return None, []
        supply = settings.magnet_supply
        name = settings.center_file
        if not name:
            centers = self._store.saved(supply).centers
            if not centers:
                return None, [
                    f"no saved centre pass for the {supply} supply; measure one"
                ]
            name = centers[0].file_name.split("/")[-1]
        try:
            center = self._store.load_pass(name)
        except FileNotFoundError:
            return None, [f"centre pass {name} not found"]
        except ValueError as exc:
            return None, [f"centre pass {name} cannot be read: {exc}"]
        errors = []
        if center.magnet_supply != supply:
            errors.append(
                f"centre pass {name} was measured with the {center.magnet_supply} "
                f"supply, not the {supply} supply"
            )
        if center.aux_output_inverted != settings.aux_output_inverted:
            errors.append(
                f"centre pass {name} was measured with the Aux Out "
                f"{'inverted' if center.aux_output_inverted else 'not inverted'}"
            )
        return center, errors

    def _plan(
        self, settings: FieldCalibrationSettings
    ) -> tuple[list[float], FieldPass | None, list[str]]:
        """Return the voltages, the loaded centre pass and every problem."""
        center, errors = self._center_pass(settings)
        if center is None:
            voltages, plan_errors = plan_voltages(settings, self.limits)
            return voltages, None, errors + plan_errors
        # The below pass repeats the loaded pass's voltages; check them again
        # against today's limits.
        voltages = [p.aux_voltage_v for p in center.points]
        supply = self.limits.magnet.supply(settings.magnet_supply)
        max_v = self.limits.max_aux_voltage_v
        for volts in voltages:
            if abs(volts) > max_v:
                errors.append(f"Aux Out {volts} V exceeds the {max_v} V limit")
            if abs(volts) * supply.field_per_volt_oe > supply.max_field_oe + _EPS:
                errors.append(
                    f"Aux Out {volts} V exceeds the {supply.max_field_oe:.0f} Oe "
                    f"limit ({settings.magnet_supply} supply)"
                )
        return voltages, center, errors

    def preview(self, settings: FieldCalibrationSettings) -> CalibrationPreview:
        """Return the planned voltages, fields, time and limit problems."""
        voltages, center, errors = self._plan(settings)
        supply = self.limits.magnet.supply(settings.magnet_supply)
        sign = -1.0 if settings.aux_output_inverted else 1.0
        ramp_steps = sum(
            math.ceil(abs(b - a) / settings.ramp_step_v - _EPS)
            for a, b in zip([0.0, *voltages], [*voltages, 0.0], strict=True)
        )
        seconds = (
            len(voltages) * settings.settle_wait_ms / 1000
            + settings.saturate_wait_ms / 1000
            + 2 * ramp_steps * settings.ramp_wait_ms / 1000
        )
        return CalibrationPreview(
            aux_voltages_v=voltages,
            nominal_fields_oe=[sign * v * supply.field_per_volt_oe for v in voltages],
            center_file=center.file_name if center else None,
            fit_limit_oe=self.limits.magnet.linear_field_limit_oe,
            estimated_pass_seconds=seconds,
            limit_errors=errors,
        )

    # Control --------------------------------------------------------------

    def start(self, settings: FieldCalibrationSettings) -> CalibrationStatus:
        """Validate ``settings`` and start a calibration in a background thread.

        Raises:
            CalibrationSettingsError: if a limit is broken or no centre pass
                can be loaded.
            RunConflictError: if any run (lock-in, VNA or calibration) is active.
        """
        voltages, center, errors = self._plan(settings)
        if errors:
            raise CalibrationSettingsError(errors)
        with self._lock:
            self._guard.claim(CALIBRATION_MODE)
            try:
                run = _Run(settings, center)
                self._runs[run.run_id] = run
                self._order.append(run.run_id)
                while len(self._order) > _MAX_KEPT_RUNS:
                    del self._runs[self._order.pop(0)]
                run.thread = threading.Thread(
                    target=self._execute,
                    args=(run, voltages),
                    name=f"calibration-{run.run_id[:8]}",
                )
                run.thread.start()
            except Exception:
                self._guard.release(CALIBRATION_MODE)
                raise
        return run.snapshot(0)

    def _get(self, run_id: str) -> _Run:
        with self._lock:
            return self._runs[run_id]

    def proceed(self, run_id: str) -> None:
        """Tell the run the probe is in place.

        Raises:
            KeyError: if the run is unknown.
            CalibrationConflictError: if the run is not waiting for the probe.
        """
        run = self._get(run_id)
        with run.lock:
            if run.state != "awaiting_probe":
                raise CalibrationConflictError(
                    f"the calibration is {run.state}, not waiting for the probe"
                )
        run.continue_event.set()

    def stop(self, run_id: str) -> None:
        """Ask the run to stop; it ramps the magnet to 0 V first.

        Raises:
            KeyError: if the run is unknown.
        """
        self._get(run_id).stop_event.set()

    def status(self, run_id: str, since: int = 0) -> CalibrationStatus:
        """Return the run's status and the readings after index ``since``.

        Raises:
            KeyError: if the run is unknown.
        """
        return self._get(run_id).snapshot(since)

    def latest_run_id(self) -> str | None:
        """The most recent run, or None."""
        with self._lock:
            return self._order[-1] if self._order else None

    # The run thread -------------------------------------------------------

    def _execute(self, run: _Run, voltages: list[float]) -> None:
        settings = run.settings
        lab: FieldLab | None = None
        magnet: AuxOutMagnet | None = None
        state: CalibrationState = "finished"
        try:
            lab = self._lab_factory()
            magnet = AuxOutMagnet(lab.lockin, lab.magnet_aux_channel)
            lab.lockin.set_sine_amplitude(SR830_MIN_SINE_V)  # modulation off
            center = run.center
            if center is None:
                center = self._measure(run, lab, magnet, "center", voltages)
                if center is None:
                    state = "stopped"
                    return
                self._store.save_pass(center)
                run.update(center=center)
            below = self._measure(run, lab, magnet, "below", voltages)
            if below is None:
                state = "stopped"
                return
            self._store.save_pass(below)
            now = datetime.now(UTC)
            result = fit_calibration(
                center,
                below,
                self.limits.magnet.linear_field_limit_oe,
                file_name=self._store.calibration_name(settings.magnet_supply, now),
                created_at=now,
            )
            self._store.save_calibration(result)
            run.update(result=result)
        except Exception as exc:
            logger.exception("calibration %s failed", run.run_id)
            state = "failed"
            run.update(error=f"{type(exc).__name__}: {exc}")
        finally:
            self._shut_down(run, lab, magnet)
            run.update(
                state=state,
                instruction=None,
                finished_at=datetime.now(UTC),
            )
            self._guard.release(CALIBRATION_MODE)

    def _await_probe(self, run: _Run, position: ProbePosition) -> bool:
        """Wait for Continue (True) or Stop (False); the magnet is at 0 V."""
        run.update(
            state="awaiting_probe", stage=position, instruction=INSTRUCTIONS[position]
        )
        while not run.stop_event.is_set():
            if run.continue_event.wait(_POLL_S):
                run.continue_event.clear()
                run.update(state="measuring", instruction=None)
                return True
        return False

    def _measure(
        self,
        run: _Run,
        lab: FieldLab,
        magnet: AuxOutMagnet,
        position: ProbePosition,
        voltages: list[float],
    ) -> FieldPass | None:
        """Measure one pass; None if the run was stopped."""
        if not self._await_probe(run, position):
            return None
        if lab.set_probe_position is not None:
            lab.set_probe_position(position)  # simulation only
        settings = run.settings
        per_volt = self.limits.magnet.supply(settings.magnet_supply).field_per_volt_oe
        sign = -1.0 if settings.aux_output_inverted else 1.0

        def ramp(target: float) -> bool:
            return magnet.ramp_to(
                target,
                settings.ramp_step_v,
                settings.ramp_wait_ms / 1000,
                self._sleep,
                should_abort=run.stop_event.is_set,
            )

        # Same history for both passes: saturate at the largest field first.
        if not ramp(max(voltages, key=abs)):
            return None
        self._sleep(settings.saturate_wait_ms / 1000)
        points: list[FieldPassPoint] = []
        for volts in voltages:
            if not ramp(volts):
                return None
            self._sleep(settings.settle_wait_ms / 1000)
            point = FieldPassPoint(
                aux_voltage_v=volts,
                nominal_field_oe=sign * volts * per_volt,
                probe_field_oe=lab.field_meter.read_field(),
            )
            points.append(point)
            run.add_point(position, point)
        if not ramp(0.0):
            return None
        measured_at = datetime.now(UTC)
        return FieldPass(
            position=position,
            magnet_supply=settings.magnet_supply,
            aux_output_inverted=settings.aux_output_inverted,
            field_per_volt_oe=per_volt,
            measured_at=measured_at,
            points=points,
            file_name=self._store.pass_name(
                position, settings.magnet_supply, measured_at
            ),
        )

    def _shut_down(
        self, run: _Run, lab: FieldLab | None, magnet: AuxOutMagnet | None
    ) -> None:
        """Ramp to 0 V, modulation off, close; record (never hide) failures."""
        settings = run.settings
        steps: list[tuple[str, Callable[[], object]]] = []
        if magnet is not None:
            steps.append(
                (
                    "ramp the magnet to 0 V",
                    lambda: magnet.ramp_to(
                        0.0,
                        settings.ramp_step_v,
                        settings.ramp_wait_ms / 1000,
                        self._sleep,
                    ),
                )
            )
        if lab is not None:
            steps.append(
                (
                    "turn the modulation off",
                    lambda: lab.lockin.set_sine_amplitude(SR830_MIN_SINE_V),
                )
            )
            steps.append(("close the instruments", lab.close))
        for what, step in steps:
            try:
                step()
            except Exception as exc:
                logger.exception("calibration %s: could not %s", run.run_id, what)
                with run.lock:
                    run.shutdown_errors.append(f"could not {what}: {exc}")
