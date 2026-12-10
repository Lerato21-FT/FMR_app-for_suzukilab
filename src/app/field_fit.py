"""The straight-line fit behind the field calibration.

Ordinary least squares written out directly (no new dependency): for points
``(x, y)``, ``slope = Sxy / Sxx`` and ``intercept = mean(y) - slope mean(x)``,
with ``R² = 1 - SS_res / SS_tot``.
"""

from collections.abc import Sequence
from datetime import UTC, datetime

from app.calibration_models import (
    CalibrationPoint,
    FieldCalibration,
    FieldPass,
    LineFit,
)

#: Paired readings must share their Aux Out voltage to this precision (V).
_SAME_VOLTAGE_V = 5e-4
_EPS = 1e-12


def fit_line(x: Sequence[float], y: Sequence[float]) -> LineFit:
    """Fit ``y = slope x + intercept`` by least squares.

    Raises:
        ValueError: if the sequences differ in length, or there are fewer
            than two distinct ``x`` values.
    """
    if len(x) != len(y):
        raise ValueError("x and y must have the same length")
    n = len(x)
    if n < 2:
        raise ValueError("a line fit needs at least two points")
    mean_x = sum(x) / n
    mean_y = sum(y) / n
    sxx = sum((xi - mean_x) ** 2 for xi in x)
    if sxx < _EPS:
        raise ValueError("a line fit needs at least two different x values")
    sxy = sum((xi - mean_x) * (yi - mean_y) for xi, yi in zip(x, y, strict=True))
    slope = sxy / sxx
    intercept = mean_y - slope * mean_x
    ss_res = sum(
        (yi - (slope * xi + intercept)) ** 2 for xi, yi in zip(x, y, strict=True)
    )
    ss_tot = sum((yi - mean_y) ** 2 for yi in y)
    r_squared = 1.0 if ss_tot < _EPS else 1.0 - ss_res / ss_tot
    return LineFit(slope=slope, intercept=intercept, r_squared=r_squared, points_used=n)


def fit_calibration(
    center: FieldPass,
    below: FieldPass,
    linear_limit_oe: float,
    file_name: str = "",
    created_at: datetime | None = None,
) -> FieldCalibration:
    """Pair the passes by Aux Out voltage and fit centre = scale x below + offset.

    Only points with ``|centre field| <= linear_limit_oe`` are fitted (above
    it the relation is not linear); every point is returned with its
    residual, so the plot shows where the line stops fitting. The centre
    field per Aux Out volt over the same points is reported as a check of
    the magnet conversion.

    Raises:
        ValueError: if the passes have different voltages or supplies, or
            fewer than two fitted points remain.
    """
    if center.magnet_supply != below.magnet_supply:
        raise ValueError(
            f"the centre pass used the {center.magnet_supply} supply and the "
            f"below pass the {below.magnet_supply} supply"
        )
    if len(center.points) != len(below.points) or any(
        abs(c.aux_voltage_v - b.aux_voltage_v) > _SAME_VOLTAGE_V
        for c, b in zip(center.points, below.points, strict=False)
    ):
        raise ValueError(
            "the centre and below passes do not share the same Aux Out voltages"
        )
    pairs = list(zip(center.points, below.points, strict=True))
    used = [(c, b) for c, b in pairs if abs(c.probe_field_oe) <= linear_limit_oe]
    if len(used) < 2:
        raise ValueError(
            f"fewer than two points have |centre field| <= {linear_limit_oe:.0f} Oe"
        )
    fit = fit_line(
        [b.probe_field_oe for _, b in used], [c.probe_field_oe for c, _ in used]
    )
    sign = -1.0 if center.aux_output_inverted else 1.0
    magnet = fit_line(
        [sign * c.aux_voltage_v for c, _ in used], [c.probe_field_oe for c, _ in used]
    )
    below_used = [b.probe_field_oe for _, b in used]
    ends = (min(below_used), max(below_used))
    return FieldCalibration(
        file_name=file_name,
        magnet_supply=center.magnet_supply,
        created_at=created_at or datetime.now(UTC),
        center_file=center.file_name,
        below_file=below.file_name,
        fit_limit_oe=linear_limit_oe,
        gaussmeter_scale=fit.slope,
        gaussmeter_offset_oe=fit.intercept,
        r_squared=fit.r_squared,
        points_used=fit.points_used,
        measured_field_per_volt_oe=magnet.slope,
        fit_line_oe=[(x, fit.slope * x + fit.intercept) for x in ends],
        points=[
            CalibrationPoint(
                aux_voltage_v=c.aux_voltage_v,
                nominal_field_oe=c.nominal_field_oe,
                center_field_oe=c.probe_field_oe,
                below_field_oe=b.probe_field_oe,
                used_in_fit=abs(c.probe_field_oe) <= linear_limit_oe,
                residual_oe=c.probe_field_oe
                - (fit.slope * b.probe_field_oe + fit.intercept),
            )
            for c, b in pairs
        ],
    )
