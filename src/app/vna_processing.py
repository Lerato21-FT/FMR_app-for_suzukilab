"""Calculations for VNA-detected FMR.

Field <-> Aux Out conversion, the gaussmeter calibration, the field plan,
background normalization, dB amplitude and plot decimation are all
scientific or derived results, so they
live in the backend and reach the page only through the API.
"""

import math
from collections.abc import Sequence

from app.magnet import nonlinear_field_warnings, resolve_supply
from app.models import SR830_AUX_RESOLUTION_V
from app.vna_models import (
    VnaCalibration,
    VnaFieldStep,
    VnaLimits,
    VnaPreview,
    VnaRunSettings,
)
from app.vna_storage import (
    background_relative_paths,
    settings_relative_path,
    trace_relative_paths,
)

_EPS = 1e-9


def aux_voltage_for_field(field_oe: float, cal: VnaCalibration) -> float:
    """Return the Aux Out voltage for ``field_oe``, rounded to whole mV."""
    sign = -1.0 if cal.aux_output_inverted else 1.0
    volts = sign * field_oe / cal.field_per_volt_oe
    steps = round(volts / SR830_AUX_RESOLUTION_V)
    return round(steps * SR830_AUX_RESOLUTION_V, 3)


def field_for_aux_voltage(voltage_v: float, cal: VnaCalibration) -> float:
    """Return the nominal field (Oe) an Aux Out voltage produces."""
    sign = -1.0 if cal.aux_output_inverted else 1.0
    return sign * voltage_v * cal.field_per_volt_oe


def gaussmeter_field_oe(raw_reading: float, cal: VnaCalibration) -> float:
    """Apply the gaussmeter calibration: ``H = scale * raw + offset`` (Oe)."""
    return cal.gaussmeter_scale * raw_reading + cal.gaussmeter_offset_oe


def gaussmeter_raw_for_field(field_oe: float, cal: VnaCalibration) -> float:
    """Invert :func:`gaussmeter_field_oe` (used by the simulated gaussmeter)."""
    return (field_oe - cal.gaussmeter_offset_oe) / cal.gaussmeter_scale


def _requested_fields(start: float, stop: float, step: float) -> list[float]:
    """Fields from ``start`` to ``stop`` inclusive, ``step`` apart.

    When the span is not a whole number of steps, the last step is shorter
    and lands on ``stop``.
    """
    span = abs(stop - start)
    sign = 1.0 if stop >= start else -1.0
    count = math.floor(span / step + _EPS)
    fields = [start + sign * i * step for i in range(count + 1)]
    if abs(fields[-1] - stop) > _EPS:
        fields.append(stop)
    return fields


def plan_field_steps(
    settings: VnaRunSettings,
) -> tuple[list[VnaFieldStep], list[str]]:
    """Return each planned field with its Aux Out voltage and file name.

    Fields that round to the same Aux Out voltage as the previous one are
    dropped, so no trace is measured twice.

    Returns:
        The steps, and a list of problems (empty when the plan is usable).
    """
    cal = settings.calibration
    steps: list[VnaFieldStep] = []
    for requested in _requested_fields(
        settings.field_start_oe, settings.field_stop_oe, settings.field_step_oe
    ):
        volts = aux_voltage_for_field(requested, cal)
        if steps and steps[-1].aux_voltage_v == volts:
            continue
        field = field_for_aux_voltage(volts, cal)
        index = len(steps)
        file_names = trace_relative_paths(settings, index, field)
        background_names = background_relative_paths(settings, index)
        first = settings.sweep.s_parameters[0]
        steps.append(
            VnaFieldStep(
                index=index,
                field_oe=field,
                aux_voltage_v=volts,
                file_name=file_names[first],
                background_file_name=background_names[first],
                file_names=file_names,
                background_file_names=background_names,
            )
        )
    errors: list[str] = []
    if len(steps) > 10_000:
        errors.append(f"{len(steps)} fields is more than the 10000 allowed")
    return steps, errors


def _planned_fields(
    settings: VnaRunSettings, steps: list[VnaFieldStep]
) -> list[tuple[str, float, float]]:
    """Return (label, Aux Out V, nominal field) for the background and each field."""
    background_v = aux_voltage_for_field(
        settings.background_field_oe, settings.calibration
    )
    checks = [("background", background_v, settings.background_field_oe)]
    checks += [(f"field {s.index}", s.aux_voltage_v, s.field_oe) for s in steps]
    return checks


def vna_field_warnings(settings: VnaRunSettings, limits: VnaLimits) -> list[str]:
    """Warn when a planned field is above the linear field limit."""
    steps, _ = plan_field_steps(settings)
    return nonlinear_field_warnings(
        (field for _, _, field in _planned_fields(settings, steps)), limits.magnet
    )


def check_vna_limits(settings: VnaRunSettings, limits: VnaLimits) -> list[str]:
    """Return every way ``settings`` breaks ``limits`` (empty when safe).

    Every planned field and the background field are checked. Limits apply
    to magnitudes, since the supply is bipolar.
    """
    steps, errors = plan_field_steps(settings)
    cal = settings.calibration
    max_field = limits.magnet.supply(cal.magnet_supply).max_field_oe
    for label, volts, field in _planned_fields(settings, steps):
        if abs(volts) > limits.max_aux_voltage_v:
            errors.append(
                f"{label}: Aux Out {volts} V exceeds the "
                f"{limits.max_aux_voltage_v} V limit"
            )
        if abs(field) > max_field:
            errors.append(
                f"{label}: {field:.0f} Oe exceeds the {max_field:.0f} Oe limit "
                f"({cal.magnet_supply} supply)"
            )
    sweep = settings.sweep
    if sweep.points > limits.max_points:
        errors.append(
            f"{sweep.points} points per sweep exceeds the {limits.max_points} limit"
        )
    if sweep.averages > limits.max_averages:
        errors.append(
            f"{sweep.averages} averages exceeds the {limits.max_averages} limit"
        )
    if sweep.power_dbm > limits.max_power_dbm:
        errors.append(
            f"VNA power {sweep.power_dbm} dBm exceeds the "
            f"{limits.max_power_dbm} dBm limit"
        )
    if settings.ramp_step_v > limits.max_ramp_step_v:
        errors.append(
            f"ramp_step_v exceeds the {limits.max_ramp_step_v} V per step limit"
        )
    return errors


def frequency_axis_hz(start_hz: float, stop_hz: float, points: int) -> list[float]:
    """Return the VNA's linear frequency axis, including both ends."""
    if points < 2:
        raise ValueError("a sweep needs at least two points")
    step = (stop_hz - start_hz) / (points - 1)
    axis = [start_hz + i * step for i in range(points)]
    axis[-1] = stop_hz
    return axis


def normalize(raw: Sequence[complex], background: Sequence[complex]) -> list[complex]:
    """Divide a trace by the background trace, point by point.

    Raises:
        ValueError: if the traces differ in length or the background has a
            zero point (the division would be undefined).
    """
    if len(raw) != len(background):
        raise ValueError(
            "the trace and the background must have the same number of points"
        )
    if any(b == 0 for b in background):
        raise ValueError("the background trace has a zero point; cannot normalize")
    return [r / b for r, b in zip(raw, background, strict=True)]


def amplitude_db(values: Sequence[complex]) -> list[float]:
    """Return ``20 log10 |z|`` for each value.

    Raises:
        ValueError: if a value is zero (its dB amplitude is undefined).
    """
    if any(v == 0 for v in values):
        raise ValueError("a normalized point is zero; its dB amplitude is undefined")
    return [20.0 * math.log10(abs(v)) for v in values]


def field_difference_db(
    current: Sequence[complex], previous: Sequence[complex]
) -> list[float]:
    """Return ``20 log10 |current / previous|`` point by point, in dB.

    ``current`` and ``previous`` are the normalized traces of neighbouring
    fields. Whatever does not change with field (slow drift, cable ripple)
    cancels; a resonance that moves with field leaves a dip at the current
    field's resonance and a peak at the previous one's.

    Raises:
        ValueError: if the traces differ in length or contain a zero.
    """
    return amplitude_db(normalize(current, previous))


def decimation_indices(total: int, max_points: int) -> list[int]:
    """Return evenly spaced indices that keep at most ``max_points`` points."""
    stride = max(1, math.ceil(total / max_points))
    return list(range(0, total, stride))


def preview_vna_run(settings: VnaRunSettings, limits: VnaLimits) -> VnaPreview:
    """Return the planned fields, timing and limit problems for the page.

    Raises:
        SupplyResolutionError: if the conversion disagrees with ``.env``.
    """
    settings = resolve_supply(settings, limits.magnet)
    steps, _ = plan_field_steps(settings)
    errors = check_vna_limits(settings, limits)
    cal = settings.calibration
    sweep = settings.sweep
    # One trigger gives every ticked S-parameter; S12 or S22 adds the
    # reverse sweep, so the VNA sweeps twice per average.
    sweep_s = sweep.points / sweep.if_bandwidth_hz * sweep.averages * sweep.sweep_passes
    background_v = aux_voltage_for_field(settings.background_field_oe, cal)
    if settings.background_mode == "each_field":
        backgrounds = len(steps)
        volts = [v for s in steps for v in (background_v, s.aux_voltage_v)]
    else:
        backgrounds = 1
        volts = [background_v] + [s.aux_voltage_v for s in steps]
    volts.append(0.0)
    ramp_steps = sum(
        math.ceil(abs(b - a) / settings.ramp_step_v - _EPS)
        for a, b in zip([0.0, *volts], volts, strict=False)
    )
    run_s = (
        backgrounds * settings.background_wait_ms / 1000
        + sweep_s * (len(steps) + backgrounds)
        + len(steps) * settings.settle_wait_ms / 1000
        + ramp_steps * settings.ramp_wait_ms / 1000
    )
    return VnaPreview(
        steps=steps,
        background_field_oe=field_for_aux_voltage(background_v, cal),
        background_aux_voltage_v=background_v,
        background_file_name=background_relative_paths(settings)[sweep.s_parameters[0]],
        settings_file_name=settings_relative_path(settings),
        frequency_step_hz=(sweep.stop_ghz - sweep.start_ghz) * 1e9 / (sweep.points - 1),
        reverse_sweep=sweep.needs_reverse_sweep,
        estimated_sweep_seconds=sweep_s,
        estimated_run_seconds=run_s,
        limit_errors=errors,
        warnings=vna_field_warnings(settings, limits),
    )
