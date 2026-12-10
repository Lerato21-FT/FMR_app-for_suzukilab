"""The gaussmeter in VNA mode, calibration in file names, expected vs measured.

Asked 2026-12-02:

- VNA runs read the Lake Shore 425 once at each field (and each background),
  after the settle wait and before the VNA sweep. The reading is corrected
  with the gaussmeter calibration ``H = scale * raw + offset``, as in
  lock-in mode, and saved with the raw reading and the Aux Out voltage.
- VNA file names carry the calibration (Oe/V, scale, offset) and the
  measured field.
- Both pages show the expected field (Aux Out x Oe/V) next to the measured
  one. Lock-in files keep their three columns.
"""

import csv
from pathlib import Path

import pytest

from app.calibration import aux_voltage_to_field_oe
from app.instruments.simulated import create_simulated_lab
from app.instruments.simulated_vna import create_simulated_vna_lab
from app.measurement import MeasurementRunner
from app.models import Limits, RunSettings, RunState, SweepState
from app.run_guard import RunGuard
from app.storage import SweepStore, sweep_file_name
from app.vna_measurement import VnaRunner
from app.vna_models import VnaLimits, VnaRunSettings
from app.vna_processing import plan_field_steps
from app.vna_storage import (
    BACKGROUND_HEADER,
    TRACE_HEADER,
    VnaTraceStore,
    background_relative_path,
    calibration_tag,
    trace_relative_path,
)

WEB = Path(__file__).resolve().parents[2] / "src" / "web"

#: The simulated magnet gives this much more than Aux Out x Oe/V.
REMANENCE_OE = 7.0


def settings(**changes: object) -> VnaRunSettings:
    base: dict[str, object] = {
        "sweep": {"start_ghz": 4.0, "stop_ghz": 8.0, "points": 201},
        "field_start_oe": 700.0,
        "field_stop_oe": 800.0,
        "field_step_oe": 100.0,
        "background_wait_ms": 0,
        "settle_wait_ms": 0,
        "ramp_wait_ms": 0,
    }
    base.update(changes)
    return VnaRunSettings(**base)


def make_runner(sim, tmp_path) -> VnaRunner:
    return VnaRunner(
        lambda: sim.lab,
        VnaTraceStore(tmp_path),
        VnaLimits(),
        RunGuard(),
        lambda _s: None,
    )


def read_csv(path):
    with path.open(newline="") as handle:
        return list(csv.DictReader(handle))


# File names -------------------------------------------------------------------


def test_calibration_tag_reads_like_the_conversion_formulas():
    s = settings(calibration={"field_per_volt_oe": 984.0, "aux_output_inverted": False})
    assert calibration_tag(s) == "984OeV-1.544x-11.956Oe"
    inverted = settings(
        calibration={
            "field_per_volt_oe": 996.3,
            "aux_output_inverted": True,
            "gaussmeter_scale": 1.0,
            "gaussmeter_offset_oe": 2.5,
        }
    )
    assert calibration_tag(inverted) == "-996.3OeV-1x+2.5Oe"


def test_names_carry_the_measured_field_and_the_calibration():
    s = settings(
        sweep={
            "points": 8001,
            "if_bandwidth_hz": 1000,
            "power_dbm": 5.0,
            "averages": 16,
        },
        save_folder="lerato",
        file_prefix="vna_LFO48",
        calibration={"field_per_volt_oe": 984.0, "aux_output_inverted": False},
    )
    assert trace_relative_path(s, 1, 1499.6, 1503.24, s_parameter="S21") == (
        "lerato/vna_LFO48-001-+1499.6Oe-S21-sample+1503.2Oe-984OeV-1.544x-11.956Oe-"
        "+5.0dBm-1000Hz-16avg-8001pts.csv"
    )
    assert background_relative_path(s, 3, -0.31, s_parameter="S21") == (
        "lerato/vna_LFO48-003-background-S21-sample-0000.3Oe-984OeV-1.544x-11.956Oe-"
        "+5.0dBm-1000Hz-16avg-8001pts.csv"
    )


def test_planned_names_mark_the_field_as_not_yet_measured():
    steps, _ = plan_field_steps(settings())
    assert "-sample?Oe-" in steps[0].file_name
    assert "-sample?Oe-" in steps[0].background_file_name


# A run -------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["each_field", "once"])
def test_each_file_saves_the_gaussmeter_reading_taken_before_the_sweep(tmp_path, mode):
    sim = create_simulated_vna_lab()
    sim.state.remanence_oe = REMANENCE_OE
    s = settings(background_mode=mode)
    runner = make_runner(sim, tmp_path)
    status = runner.wait(runner.start(s).run_id, timeout_s=30)
    assert status.state is RunState.FINISHED, status.error

    # Every capture is preceded by exactly one gaussmeter reading; the first
    # and last readings are the remanence at 0 V (before and after the run).
    events = [c for c in sim.state.commands if c in ("read_field", "capture")]
    middle = events[1:-1]
    assert events[0] == events[-1] == "read_field"
    assert middle == ["read_field", "capture"] * (len(middle) // 2)

    cal = s.calibration
    for trace in status.traces:
        assert trace.state is SweepState.COMPLETE
        expected = trace.field_oe + REMANENCE_OE
        assert trace.sample_field_oe == pytest.approx(expected, abs=0.5)
        # The saved name is the real one, with the measured field in it.
        assert f"sample{trace.sample_field_oe:+07.1f}Oe" in trace.file_name
        rows = read_csv(tmp_path / trace.file_name)
        assert list(rows[0]) == list(TRACE_HEADER)
        for row in rows[:3]:
            assert float(row["Field_Nominal_Oe"]) == pytest.approx(trace.field_oe)
            assert float(row["Aux_Out_V"]) == pytest.approx(trace.aux_voltage_v)
            meas = float(row["Field_Sample_Oe"])
            raw = float(row["Field_Probe_Oe"])
            assert meas == pytest.approx(trace.sample_field_oe)
            assert meas == pytest.approx(
                cal.gaussmeter_scale * raw + cal.gaussmeter_offset_oe
            )
        background = read_csv(tmp_path / trace.background_file_name)
        assert list(background[0]) == list(BACKGROUND_HEADER)
        assert float(background[0]["Field_Sample_Oe"]) == pytest.approx(
            REMANENCE_OE, abs=0.5
        )
    assert status.background_sample_field_oe == pytest.approx(REMANENCE_OE, abs=0.5)
    assert "sample?" not in status.background_file_name
    assert (tmp_path / status.background_file_name).exists()


def test_a_second_run_with_the_same_prefix_is_refused(tmp_path):
    sim = create_simulated_vna_lab()
    runner = make_runner(sim, tmp_path)
    runner.wait(runner.start(settings()).run_id, timeout_s=30)
    with pytest.raises(ValueError, match="already exists"):
        runner.start(settings())


def test_a_gaussmeter_failure_stops_the_run_safely(tmp_path):
    sim = create_simulated_vna_lab()
    sim.state.field_meter_fails = True
    runner = make_runner(sim, tmp_path)
    status = runner.wait(runner.start(settings()).run_id, timeout_s=30)
    assert status.state is RunState.FAILED
    assert "gaussmeter" in (status.error or "")
    assert sim.state.captures == 0  # never swept without a field reading
    assert sim.state.rf_on is False
    assert sim.state.aux_v[0] == 0.0


def test_the_settings_file_and_identify_include_the_gaussmeter(tmp_path):
    sim = create_simulated_vna_lab()
    runner = make_runner(sim, tmp_path)
    assert "MODEL425" in runner.identify()["field_meter"]
    status = runner.wait(runner.start(settings()).run_id, timeout_s=30)
    text = (tmp_path / status.settings_file_name).read_text()
    assert "MODEL425" in text
    assert '"gaussmeter_scale": 1.544' in text


# Lock-in -----------------------------------------------------------------------


def test_lockin_points_carry_the_expected_field_and_files_keep_their_columns(tmp_path):
    sim = create_simulated_lab()
    runner = MeasurementRunner(
        lambda: sim.lab, SweepStore(tmp_path), Limits(), lambda _s: None
    )
    s = RunSettings(
        frequencies_ghz=[10.0],
        field_range_oe=40.0,
        field_step_oe=10.0,
        step_wait_ms=1,
        lockin={"time_constant_index": 0},
        ramp_wait_ms=0,
        saturate_wait_ms=0,
        zero_wait_ms=0,
    )
    run_id = runner.start(s).run_id
    runner.wait(run_id, timeout_s=30)
    points = runner.status(run_id).points
    assert points
    for p in points:
        assert p.expected_field_oe == pytest.approx(
            aux_voltage_to_field_oe(p.aux_voltage_v, s.calibration)
        )
    lines = (tmp_path / sweep_file_name(s, 10.0)).read_text().splitlines()
    assert all(len(line.split(",")) == 4 for line in lines)  # H, X, phase, remanence


# Pages -------------------------------------------------------------------------


def test_vna_page_has_gaussmeter_calibration_and_shows_measured_fields():
    page = (WEB / "vna.html").read_text(encoding="utf-8")
    assert 'name="calibration.gaussmeter_scale"' in page
    assert 'name="calibration.gaussmeter_offset_oe"' in page
    script = (WEB / "vna.js").read_text(encoding="utf-8")
    assert "sample_field_oe" in script


def test_lockin_page_shows_expected_and_measured_field():
    script = (WEB / "app.js").read_text(encoding="utf-8")
    assert "expected_field_oe" in script
