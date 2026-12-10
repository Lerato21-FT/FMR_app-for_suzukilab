"""VNA noise reduction: averaging, a background per field, field difference.

On 2026-12-02 the lab could not see an FMR dip: the normalized traces were
flat to +-0.05 dB, with noise of about 0.007 dB and a drift that grew during
the run. These tests pin the four changes made in response:

1. VNA averaging (N sweeps per trigger, cleared before every field);
2. a fresh background at the background field before every field (default);
3. ``Diff_Amp_dB`` = 20 log10 |N_i / N_(i-1)|, each field's normalized trace
   divided by the previous field's, computed in the backend;
4. a ``<prefix>-settings.json`` file next to the data.
"""

import csv
import json
import math
import statistics

import pytest

from app.config import AppConfig
from app.instruments.simulated_vna import (
    SimulatedVnaSample,
    create_simulated_vna_lab,
    kittel_frequency_ghz,
)
from app.instruments.vna import RohdeSchwarzVna
from app.models import RunState
from app.run_guard import RunGuard
from app.vna_measurement import VnaRunner
from app.vna_models import VnaLimits, VnaRunSettings, VnaSweepSettings
from app.vna_processing import (
    check_vna_limits,
    field_difference_db,
    preview_vna_run,
)
from app.vna_storage import TRACE_HEADER, VnaTraceStore


class LoggingResource:
    """Fake VISA session that records writes and queries in one ordered log."""

    def __init__(self, replies: dict[str, str] | None = None) -> None:
        self.log: list[str] = []
        self.replies = dict(replies or {})
        self.timeout = 200_000

    def write(self, message: str) -> None:
        self.log.append(message)

    def query(self, message: str) -> str:
        self.log.append(message)
        return self.replies.get(message, "1")

    def clear(self) -> None:
        self.log.append("<device clear>")

    def close(self) -> None:
        pass


def settings(**changes: object) -> VnaRunSettings:
    base: dict[str, object] = {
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


def run(sim, tmp_path, run_settings: VnaRunSettings):
    runner = VnaRunner(
        lambda: sim.lab,
        VnaTraceStore(tmp_path),
        VnaLimits(),
        RunGuard(),
        lambda _s: None,
    )
    status = runner.wait(runner.start(run_settings).run_id, timeout_s=30)
    assert status.state is RunState.FINISHED, status.error
    return runner, status


def read_csv(path):
    with path.open(newline="") as handle:
        return list(csv.DictReader(handle))


# 1. Averaging ---------------------------------------------------------------


def test_averaging_sweeps_n_times_per_trigger_and_clears_before_each_capture():
    resource = LoggingResource({"CALC1:PAR:CAT?": "'Trc1,S21'"})
    vna = RohdeSchwarzVna(resource)
    vna.configure(VnaSweepSettings(averages=16))
    assert "SENS1:AVER:COUN 16" in resource.log
    assert "SENS1:SWE:COUN 16" in resource.log
    assert "SENS1:AVER ON" in resource.log

    resource.log.clear()
    resource.replies["CALC1:DATA:TRAC? 'Trc1', SDAT"] = "1,0,1,0"
    resource.replies["CALC1:DATA:TRAC? 'Trc2', SDAT"] = "1,0,1,0"
    vna.capture()
    assert resource.log.index("SENS1:AVER:CLE") < resource.log.index("INIT1:IMM; *OPC?")


def test_one_average_turns_averaging_off():
    resource = LoggingResource({"CALC1:PAR:CAT?": "'Trc1,S21'"})
    RohdeSchwarzVna(resource).configure(VnaSweepSettings(averages=1))
    assert "SENS1:AVER OFF" in resource.log
    assert "SENS1:SWE:COUN 1" in resource.log
    assert "SENS1:AVER ON" not in resource.log


def test_capture_timeout_grows_with_the_averaged_sweep_time():
    resource = LoggingResource({"CALC1:PAR:CAT?": "'Trc1,S21'"})
    vna = RohdeSchwarzVna(resource)
    # 8001 points at 100 Hz is about 80 s per sweep; 16 sweeps about 21 min.
    vna.configure(VnaSweepSettings(points=8001, if_bandwidth_hz=100, averages=16))
    resource.replies["CALC1:DATA:TRAC? 'Trc1', SDAT"] = "1,0"
    resource.replies["CALC1:DATA:TRAC? 'Trc2', SDAT"] = "1,0"
    vna.capture()
    assert resource.timeout >= 16 * 8001 / 100 * 1000


def test_averages_above_the_limit_are_refused():
    limits = VnaLimits(max_averages=100)
    errors = check_vna_limits(settings(sweep={"averages": 101}), limits)
    assert any("averages" in error for error in errors)
    assert check_vna_limits(settings(sweep={"averages": 100}), limits) == []


def test_the_averages_limit_comes_from_env():
    config = AppConfig.from_env({"FMR_VNA_MAX_AVERAGES": "250"})
    assert config.vna_limits.max_averages == 250
    assert AppConfig.from_env({}).vna_limits.max_averages == 1000


def test_averaging_lowers_the_simulated_noise(tmp_path):
    def off_resonance_noise(averages: int, folder: str) -> float:
        sample = SimulatedVnaSample(noise=1e-3)
        sim = create_simulated_vna_lab(sample=sample, seed=3)
        chosen = settings(
            sweep={
                "start_ghz": 4.0,
                "stop_ghz": 8.0,
                "points": 801,
                "averages": averages,
            },
            field_start_oe=2400.0,
            field_stop_oe=2400.0,  # resonance near 16 GHz, outside the span
            save_folder=folder,
        )
        _, status = run(sim, tmp_path, chosen)
        rows = read_csv(tmp_path / status.traces[0].file_name)
        return statistics.pstdev(float(r["Norm_Amp_dB"]) for r in rows)

    assert off_resonance_noise(16, "n16") < off_resonance_noise(1, "n1") / 2.5


# 2. A background before every field -------------------------------------------


def test_default_takes_a_zero_field_background_before_every_field(tmp_path):
    sim = create_simulated_vna_lab()
    chosen = settings()
    assert chosen.background_mode == "each_field"
    _, status = run(sim, tmp_path, chosen)

    fields = [t.field_oe for t in status.traces]
    expected = [value for field in fields for value in (0.0, field)]
    assert sim.state.captured_at_oe == pytest.approx(expected, abs=0.5)
    names = [t.background_file_name for t in status.traces]
    assert len(set(names)) == len(fields)
    for name in names:
        assert len(read_csv(tmp_path / name)) == 801
    assert status.background_file_name == names[0]


def test_once_mode_takes_a_single_background_at_the_start(tmp_path):
    sim = create_simulated_vna_lab()
    _, status = run(sim, tmp_path, settings(background_mode="once"))
    fields = [t.field_oe for t in status.traces]
    assert sim.state.captured_at_oe == pytest.approx([0.0, *fields], abs=0.5)
    assert {t.background_file_name for t in status.traces} == {
        status.background_file_name
    }


def test_preview_counts_backgrounds_and_averages():
    each = preview_vna_run(settings(sweep={"points": 801, "averages": 4}), VnaLimits())
    once = preview_vna_run(
        settings(sweep={"points": 801, "averages": 4}, background_mode="once"),
        VnaLimits(),
    )
    sweep_s = 801 / 10_000 * 4
    assert each.estimated_sweep_seconds == pytest.approx(sweep_s)
    # Three fields: six sweeps with a background per field, four with one.
    assert each.estimated_run_seconds == pytest.approx(6 * sweep_s)
    assert once.estimated_run_seconds == pytest.approx(4 * sweep_s)
    assert [s.background_file_name for s in each.steps] == [
        f"vna-{i:03d}-background-S21-sample?Oe--996.3OeV-1.544x-11.956Oe-"
        "-10.0dBm-10000Hz-4avg-801pts.csv"
        for i in range(3)
    ]


# 3. Field difference -------------------------------------------------------------


def test_field_difference_is_the_ratio_of_neighbouring_normalized_traces():
    current = [0.5 + 0j, 2j, 1 + 1j]
    previous = [1 + 0j, 1j, 1 + 1j]
    assert field_difference_db(current, previous) == pytest.approx(
        [20 * math.log10(0.5), 20 * math.log10(2), 0.0]
    )


def test_saved_difference_cancels_drift_and_keeps_the_moving_dip(tmp_path):
    sample = SimulatedVnaSample(depth=0.05, noise=1e-5)
    sim = create_simulated_vna_lab(sample=sample)
    sim.state.gain_drift_per_capture = 0.01  # the setup drifts 1 % per sweep
    chosen = settings(
        sweep={"start_ghz": 4.0, "stop_ghz": 12.0, "points": 1601},
        field_start_oe=500.0,
        field_stop_oe=1000.0,
        field_step_oe=250.0,
        background_mode="once",
    )
    runner, status = run(sim, tmp_path, chosen)

    assert "Diff_Amp_dB" in TRACE_HEADER
    first = read_csv(tmp_path / status.traces[0].file_name)
    assert all(math.isnan(float(r["Diff_Amp_dB"])) for r in first)

    last_trace = status.traces[-1]
    rows = read_csv(tmp_path / last_trace.file_name)
    previous = read_csv(tmp_path / status.traces[-2].file_name)
    # The column is 20 log10 |N_i / N_(i-1)| of the saved normalized values.
    for row, before in list(zip(rows, previous, strict=True))[::200]:
        n_now = complex(float(row["Real_Part"]), float(row["Imag_Part"]))
        n_before = complex(float(before["Real_Part"]), float(before["Imag_Part"]))
        assert float(row["Diff_Amp_dB"]) == pytest.approx(
            20 * math.log10(abs(n_now / n_before)), abs=1e-9
        )

    # Drift: the normalized level has moved, the difference has not.
    norm = [float(r["Norm_Amp_dB"]) for r in rows]
    diff = [float(r["Diff_Amp_dB"]) for r in rows]
    assert abs(statistics.median(norm)) > 2 * abs(statistics.median(diff))

    # The dip of the difference sits at the last field's Kittel frequency.
    deepest = min(rows, key=lambda r: float(r["Diff_Amp_dB"]))
    expected = kittel_frequency_ghz(last_trace.field_oe, sample)
    assert float(deepest["Frequency_Hz"]) / 1e9 == pytest.approx(expected, abs=0.02)

    preview = runner.trace(status.run_id, len(status.traces) - 1, max_points=4000)
    assert preview.difference_db is not None
    assert len(preview.difference_db) == len(preview.frequency_ghz)
    assert runner.trace(status.run_id, 0, max_points=100).difference_db is None


# 4. Settings saved with the data ----------------------------------------------------


def test_run_settings_and_instruments_are_saved_next_to_the_data(tmp_path):
    sim = create_simulated_vna_lab()
    chosen = settings(sweep={"points": 801, "power_dbm": 3.0, "averages": 8})
    _, status = run(sim, tmp_path, chosen)

    saved = json.loads((tmp_path / status.settings_file_name).read_text())
    assert saved["settings"]["sweep"]["power_dbm"] == 3.0
    assert saved["settings"]["sweep"]["averages"] == 8
    assert saved["settings"]["background_mode"] == "each_field"
    assert saved["instruments"]["vna"].startswith("Simulated")
    assert saved["instruments"]["lockin"].startswith("Simulated")
    assert saved["run_id"] == status.run_id
    assert saved["started_at"]
    assert saved["app_version"]
