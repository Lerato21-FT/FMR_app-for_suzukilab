"""VNA processing: field <-> Aux Out, field plan, normalization and dB.

Expected values are worked out by hand here, not with the code under test.
"""

import math

import pytest

from app.vna_models import VnaCalibration, VnaRunSettings
from app.vna_processing import (
    amplitude_db,
    aux_voltage_for_field,
    decimation_indices,
    field_for_aux_voltage,
    frequency_axis_hz,
    normalize,
    plan_field_steps,
)

#: The old VNA script's conversion: 984 Oe/V, positive volts, positive field.
SCRIPT_CAL = {"field_per_volt_oe": 984.0, "aux_output_inverted": False}


def test_aux_voltage_uses_984_oe_per_volt_and_1_mv_steps():
    cal = VnaCalibration(**SCRIPT_CAL)
    assert aux_voltage_for_field(688.8, cal) == 0.7
    assert aux_voltage_for_field(1000.0, cal) == 1.016  # 1000/984 = 1.01626
    assert field_for_aux_voltage(0.7, cal) == pytest.approx(688.8)


def test_inverted_aux_output_flips_the_sign():
    cal = VnaCalibration(field_per_volt_oe=996.3, aux_output_inverted=True)
    assert aux_voltage_for_field(996.3, cal) == -1.0
    assert field_for_aux_voltage(-1.0, cal) == pytest.approx(996.3)


def test_field_plan_includes_both_ends_and_reports_nominal_fields():
    settings = VnaRunSettings(
        field_start_oe=700.0,
        field_stop_oe=800.0,
        field_step_oe=40.0,
        calibration=SCRIPT_CAL,
    )
    steps, errors = plan_field_steps(settings)
    assert errors == []
    # 700, 740, 780, then a short last step onto 800.
    assert [s.aux_voltage_v for s in steps] == [0.711, 0.752, 0.793, 0.813]
    assert steps[0].field_oe == pytest.approx(0.711 * 984)
    assert [s.index for s in steps] == [0, 1, 2, 3]


def test_field_plan_runs_downward_when_stop_is_below_start():
    settings = VnaRunSettings(
        field_start_oe=800.0,
        field_stop_oe=700.0,
        field_step_oe=50.0,
        calibration=SCRIPT_CAL,
    )
    steps, _ = plan_field_steps(settings)
    assert [s.aux_voltage_v for s in steps] == [0.813, 0.762, 0.711]


def test_normalize_divides_by_the_background_point_by_point():
    raw = [2 + 2j, 1j, -3 + 0j]
    background = [1 + 1j, 1 + 0j, 0 + 3j]
    # (2+2j)/(1+1j) = 2; 1j/1 = 1j; -3/(3j) = 1j
    assert normalize(raw, background) == [2 + 0j, 1j, 1j]


def test_normalize_rejects_mismatched_or_zero_background():
    with pytest.raises(ValueError, match="same number"):
        normalize([1 + 0j], [1 + 0j, 1 + 0j])
    with pytest.raises(ValueError, match="zero"):
        normalize([1 + 0j], [0j])


def test_amplitude_db_is_20_log10_of_the_magnitude():
    values = [1 + 0j, 0.1 + 0j, 3 + 4j]
    expected = [0.0, -20.0, 20 * math.log10(5)]
    assert amplitude_db(values) == pytest.approx(expected)
    with pytest.raises(ValueError, match="zero"):
        amplitude_db([0j])


def test_frequency_axis_is_linear_and_includes_both_ends():
    axis = frequency_axis_hz(5.0e9, 6.0e9, 5)
    assert axis == pytest.approx([5.0e9, 5.25e9, 5.5e9, 5.75e9, 6.0e9])


def test_decimation_keeps_at_most_max_points_with_an_even_stride():
    assert decimation_indices(10, 20) == list(range(10))
    assert decimation_indices(10, 4) == [0, 3, 6, 9]
    assert len(decimation_indices(80_000, 2000)) <= 2000
