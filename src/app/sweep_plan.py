"""Place each frequency's lock-in sweep and cut it at the magnet's limits."""

import math

from app.calibration import (
    aux_voltage_to_field_oe,
    centred_field_range,
    estimate_resonance_field_oe,
    field_to_aux_voltage,
    sweep_voltages,
)
from app.models import SR830_AUX_RESOLUTION_V, Limits, RunSettings, SweepPlan
from app.storage import sweep_relative_path

_MV_DECIMALS = 3
_EPS = 1e-9


def aux_step_v(settings: RunSettings) -> float:
    """Return the Aux Out step for ``settings.field_step_oe``, in whole mV."""
    step = abs(field_to_aux_voltage(settings.field_step_oe, settings.calibration))
    return max(round(step, _MV_DECIMALS), SR830_AUX_RESOLUTION_V)


def reachable_aux_v(settings: RunSettings, limits: Limits) -> float:
    """Return the largest Aux Out magnitude a lock-in sweep may use (whole mV).

    That is the stricter of the Aux Out limit and the chosen supply's maximum
    field, rounded down to a whole mV so the nominal field stays inside it.
    """
    cal = settings.calibration
    max_field = limits.magnet.supply(cal.magnet_supply).max_field_oe
    field_v = max_field / cal.field_per_volt_oe
    whole_mv = math.floor(field_v / SR830_AUX_RESOLUTION_V + _EPS)
    return round(min(limits.max_aux_voltage_v, whole_mv * SR830_AUX_RESOLUTION_V), 3)


def _limit_text(settings: RunSettings, limits: Limits) -> str:
    """Name the limit that binds, e.g. '9741 Oe single-supply maximum'."""
    cal = settings.calibration
    max_field = limits.magnet.supply(cal.magnet_supply).max_field_oe
    if limits.max_aux_voltage_v * cal.field_per_volt_oe < max_field:
        reach = limits.max_aux_voltage_v * cal.field_per_volt_oe
        return f"{limits.max_aux_voltage_v} V Aux Out limit ({reach:.0f} Oe)"
    return f"{max_field:.0f} Oe {cal.magnet_supply}-supply maximum"


def _clamp(volts: float, bound: float) -> float:
    """Limit ``volts`` to ``[-bound, bound]``."""
    return max(-bound, min(bound, volts))


def plan_sweeps(
    settings: RunSettings, limits: Limits
) -> tuple[list[SweepPlan], list[str], list[str]]:
    """Return each frequency's sweep plan, the problems and the warnings.

    The window is either ``Hres ± range/2`` around the Kittel estimate
    (swept from the top down) or ``field_start_oe`` to ``field_stop_oe``
    (swept from start to stop). Each end is rounded to the SR830's 1 mV and
    then cut at :func:`reachable_aux_v`, so a lock-in run never asks for
    more than the limit; each cut is reported as a warning. A sweep that
    lies wholly beyond the limit is a problem. A resonance estimate beyond
    the limit only warns, since the estimate may be wrong.

    Returns:
        The plans, a message per frequency that has no plan, and warnings.
    """
    cal = settings.calibration
    step_v = aux_step_v(settings)
    bound_v = reachable_aux_v(settings, limits)
    reach_oe = bound_v * cal.field_per_volt_oe
    limit = _limit_text(settings, limits)
    plans: list[SweepPlan] = []
    errors: list[str] = []
    warnings: list[str] = []
    for frequency in settings.frequencies_ghz:
        label = f"{frequency} GHz"
        centre = estimate_resonance_field_oe(
            frequency,
            settings.resonance.g_factor,
            settings.resonance.meff_emu_cc,
            settings.orientation,
        )
        if settings.field_mode == "start_stop":
            begin_oe, end_oe = settings.field_start_oe, settings.field_stop_oe
        elif centre is None:
            errors.append(
                f"{label}: the Kittel model has no positive resonance "
                "field for these g and Meff values"
            )
            continue
        else:
            begin_oe, end_oe = centred_field_range(centre, settings.field_range_oe)
        asked_begin_v = round(field_to_aux_voltage(begin_oe, cal), _MV_DECIMALS)
        asked_end_v = round(field_to_aux_voltage(end_oe, cal), _MV_DECIMALS)
        begin_v = _clamp(asked_begin_v, bound_v)
        end_v = _clamp(asked_end_v, bound_v)
        cut = begin_v != asked_begin_v or end_v != asked_end_v
        if begin_v == end_v:
            errors.append(
                f"{label}: the whole sweep ({begin_oe:.0f} to {end_oe:.0f} Oe) is "
                f"beyond the {limit}"
                if cut
                else f"{label}: the field range is under 1 mV of Aux Out"
            )
            continue
        begin_field = aux_voltage_to_field_oe(begin_v, cal)
        end_field = aux_voltage_to_field_oe(end_v, cal)
        if cut:
            warnings.append(
                f"{label}: sweep cut to {begin_field:.0f} → {end_field:.0f} Oe "
                f"(asked {begin_oe:.0f} → {end_oe:.0f} Oe); the field will not "
                f"exceed the {limit}."
            )
        if centre is not None and centre > reach_oe + _EPS:
            warnings.append(
                f"{label}: the resonance guess {centre:.0f} Oe is above the "
                f"{limit}; the sweep cannot reach it (the guess may be wrong)."
            )
        plans.append(
            SweepPlan(
                frequency_ghz=frequency,
                resonance_field_oe=centre,
                requested_begin_field_oe=begin_oe,
                requested_end_field_oe=end_oe,
                cut=cut,
                begin_field_oe=begin_field,
                end_field_oe=end_field,
                begin_v=begin_v,
                end_v=end_v,
                step_v=step_v,
                points=len(sweep_voltages(begin_v, end_v, step_v)),
                file_name=sweep_relative_path(settings, frequency),
            )
        )
    return plans, errors, warnings
