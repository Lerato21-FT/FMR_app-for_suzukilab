"""The VNA run engine against simulated instruments.

Covers saved data, the known simulated resonance, limits, safe shutdown,
and that a lock-in run and a VNA run can never be active together.
"""

import csv
import math
import threading

import pytest

from app.instruments.simulated import create_simulated_lab
from app.instruments.simulated_vna import SimulatedVnaSample, create_simulated_vna_lab
from app.measurement import MeasurementRunner, RunConflictError
from app.models import Limits, RunSettings, RunState, SweepState
from app.run_guard import RunGuard
from app.storage import SweepStore
from app.vna_measurement import VnaRunner, VnaRunSettingsError, check_vna_limits
from app.vna_models import VnaLimits, VnaRunSettings
from app.vna_storage import VnaTraceStore


def fast_settings(**changes):
    base = {
        "sweep": {"start_ghz": 4.0, "stop_ghz": 8.0, "points": 801},
        "field_start_oe": 700.0,
        "field_stop_oe": 900.0,
        "field_step_oe": 100.0,
        "background_wait_ms": 0,
        "settle_wait_ms": 0,
        "ramp_wait_ms": 0,
    }
    base.update(changes)
    return VnaRunSettings(**base)


def make_runner(tmp_path, sim=None, guard=None, sleep=lambda _s: None):
    sim = sim or create_simulated_vna_lab()
    runner = VnaRunner(
        lambda: sim.lab,
        VnaTraceStore(tmp_path),
        VnaLimits(),
        guard or RunGuard(),
        sleep,
    )
    return runner, sim


def assert_safe(sim):
    assert sim.state.rf_on is False
    assert sim.state.aux_v[0] == 0.0
    assert sim.state.continuous is False  # idle after a run (2026-12-03)


def read_csv(path):
    with path.open(newline="") as handle:
        return list(csv.DictReader(handle))


def test_run_saves_background_and_one_file_per_field(tmp_path):
    runner, sim = make_runner(tmp_path)
    status = runner.wait(runner.start(fast_settings()).run_id, timeout_s=30)

    assert status.state is RunState.FINISHED, status.error
    assert status.shutdown_errors == []
    assert [t.state for t in status.traces] == [SweepState.COMPLETE] * 3
    assert status.background_saved
    background = read_csv(tmp_path / status.background_file_name)
    assert len(background) == 801
    assert list(background[0])[:4] == [
        "Frequency_Hz",
        "Field_Nominal_Oe",
        "Raw_Real",
        "Raw_Imag",
    ]
    rows = read_csv(tmp_path / status.traces[0].file_name)
    assert len(rows) == 801
    assert list(rows[0]) == [
        "Frequency_Hz",
        "Field_Nominal_Oe",
        "Norm_Amp_dB",
        "Imag_Part",
        "Real_Part",
        "Raw_Real",
        "Raw_Imag",
        "Diff_Amp_dB",
        "Aux_Out_V",
        "Field_Probe_Oe",
        "Field_Sample_Oe",
        "Remanence_Sample_Oe",
    ]
    assert float(rows[0]["Frequency_Hz"]) == 4.0e9
    assert float(rows[-1]["Frequency_Hz"]) == 8.0e9
    assert_safe(sim)


def test_saved_trace_shows_the_simulated_resonance_at_the_kittel_frequency(tmp_path):
    sample = SimulatedVnaSample(g_factor=2.0, meff_emu_cc=140.0, depth=0.2)
    sim = create_simulated_vna_lab(sample=sample)
    runner, _ = make_runner(tmp_path, sim=sim)
    settings = fast_settings(field_start_oe=984.0, field_stop_oe=984.0)
    status = runner.wait(runner.start(settings).run_id, timeout_s=30)
    rows = read_csv(tmp_path / status.traces[0].file_name)

    # Independent Kittel value: f = (g muB/h) sqrt(H (H + 4 pi Meff)),
    # g muB/h = 1.399624 MHz/Oe for g = 2 (CODATA), H = 1.0 V * 984 Oe/V.
    h = 984.0
    expected_ghz = 2.0 * 1.399624e-3 * math.sqrt(h * (h + 4 * math.pi * 140.0))
    deepest = min(rows, key=lambda r: float(r["Norm_Amp_dB"]))
    assert float(deepest["Frequency_Hz"]) / 1e9 == pytest.approx(expected_ghz, abs=0.01)
    # On resonance the normalized transmission is 1 - depth = 0.8.
    assert float(deepest["Norm_Amp_dB"]) == pytest.approx(
        20 * math.log10(0.8), abs=0.05
    )


def test_trace_preview_is_decimated_and_matches_the_saved_values(tmp_path):
    runner, _ = make_runner(tmp_path)
    status = runner.wait(runner.start(fast_settings()).run_id, timeout_s=30)
    trace = runner.trace(status.run_id, 1, max_points=100)
    assert trace.total_points == 801
    assert len(trace.frequency_ghz) <= 100
    rows = read_csv(tmp_path / status.traces[1].file_name)
    assert trace.amplitude_db[0] == pytest.approx(float(rows[0]["Norm_Amp_dB"]))
    assert trace.imag[0] == pytest.approx(float(rows[0]["Imag_Part"]))


def test_limits_reject_unsafe_settings_before_any_command(tmp_path):
    runner, sim = make_runner(tmp_path)
    settings = fast_settings(
        field_stop_oe=11000.0, sweep={"points": 90_000, "power_dbm": 10.0}
    )
    errors = check_vna_limits(settings, VnaLimits())
    assert any("Aux Out" in e for e in errors)
    assert any("points" in e for e in errors)
    assert any("dBm" in e for e in errors)
    with pytest.raises(VnaRunSettingsError):
        runner.start(settings)
    assert sim.state.commands == []


def test_failure_mid_run_still_turns_rf_off_and_ramps_to_zero(tmp_path):
    sim = create_simulated_vna_lab()
    sim.state.fail_on_capture = 3  # background, first field, then fail
    runner, _ = make_runner(tmp_path, sim=sim)
    status = runner.wait(runner.start(fast_settings()).run_id, timeout_s=30)

    assert status.state is RunState.FAILED
    assert "simulated capture failure" in status.error
    assert status.traces[0].state is SweepState.COMPLETE
    assert status.traces[1].state is SweepState.FAILED
    assert_safe(sim)


def test_stop_ends_the_run_safely(tmp_path):
    sim = create_simulated_vna_lab()
    started = threading.Event()
    release = threading.Event()

    def sleep(_seconds):
        started.set()
        release.wait(5)

    runner, _ = make_runner(tmp_path, sim=sim, sleep=sleep)
    run_id = runner.start(fast_settings(settle_wait_ms=10)).run_id
    assert started.wait(5)
    runner.stop(run_id)
    release.set()
    status = runner.wait(run_id, timeout_s=30)
    assert status.state is RunState.STOPPED
    assert_safe(sim)


def test_existing_files_are_never_overwritten(tmp_path):
    runner, _ = make_runner(tmp_path)
    runner.wait(runner.start(fast_settings()).run_id, timeout_s=30)
    with pytest.raises(VnaRunSettingsError, match="already exists"):
        runner.start(fast_settings())


def test_vna_and_lock_in_runs_cannot_be_active_together(tmp_path):
    guard = RunGuard()
    release = threading.Event()
    vna_runner, _ = make_runner(
        tmp_path / "vna", guard=guard, sleep=lambda _s: release.wait(5)
    )
    lockin_sim = create_simulated_lab()
    lockin_runner = MeasurementRunner(
        lambda: lockin_sim.lab,
        SweepStore(tmp_path / "lockin"),
        Limits(),
        lambda _s: None,
        guard=guard,
    )
    lockin_settings = RunSettings(
        frequencies_ghz=[10.0],
        field_range_oe=20.0,
        field_step_oe=2.0,
        step_wait_ms=1,
        lockin={"time_constant_index": 0},
        ramp_wait_ms=0,
        saturate_wait_ms=0,
        zero_wait_ms=0,
    )

    vna_id = vna_runner.start(fast_settings(settle_wait_ms=10)).run_id
    with pytest.raises(RunConflictError, match="VNA"):
        lockin_runner.start(lockin_settings)
    release.set()
    vna_runner.wait(vna_id, timeout_s=30)

    lockin_id = lockin_runner.start(lockin_settings).run_id
    lockin_runner.wait(lockin_id, timeout_s=30)
    assert guard.owner is None
