"""Remanence: the field at the sample with Aux Out at 0 V, read before RF.

Asked 2026-12-03: the magnet keeps 20-40 Oe at 0 V. It is a real field, so
nothing is subtracted; it is recorded. Lock-in runs read it before every
frequency's sweep, VNA runs once at the start. The value (after the
gaussmeter calibration, i.e. at the sample) goes in an extra last column
repeated on every row, and both pages show it. A second reading after the
final ramp-down is shown on the page only.
"""

import csv
import json
from pathlib import Path

import pytest

from app.instruments.simulated import create_simulated_lab
from app.instruments.simulated_vna import create_simulated_vna_lab
from app.measurement import MeasurementRunner
from app.models import Limits, RunSettings, RunState
from app.run_guard import RunGuard
from app.storage import SweepStore
from app.vna_measurement import VnaRunner
from app.vna_models import VnaLimits, VnaRunSettings
from app.vna_storage import BACKGROUND_HEADER, TRACE_HEADER, VnaTraceStore

REMANENCE_OE = 23.0
WEB = Path(__file__).resolve().parents[2] / "src" / "web"


def lockin_settings() -> RunSettings:
    return RunSettings(
        frequencies_ghz=[8.0, 10.0],
        field_range_oe=40.0,
        field_step_oe=10.0,
        step_wait_ms=1,
        lockin={"time_constant_index": 0},
        ramp_wait_ms=0,
        saturate_wait_ms=0,
        zero_wait_ms=0,
    )


def vna_settings(**changes: object) -> VnaRunSettings:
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


# Lock-in -------------------------------------------------------------------------


def run_lockin(tmp_path, sim):
    runner = MeasurementRunner(
        lambda: sim.lab, SweepStore(tmp_path), Limits(), lambda _s: None, RunGuard()
    )
    return runner.wait(runner.start(lockin_settings()).run_id, timeout_s=30)


def test_lockin_reads_remanence_before_each_sweep_and_saves_a_fourth_column(tmp_path):
    sim = create_simulated_lab()
    sim.state.remanence_oe = REMANENCE_OE
    rf_on_at_reading: list[bool] = []
    meter = sim.lab.field_meter
    original = meter.read_field

    def watched() -> float:
        if sim.state.aux_v[0] == 0.0:
            rf_on_at_reading.append(sim.state.rf_on)
        return original()

    meter.read_field = watched
    status = run_lockin(tmp_path, sim)
    assert status.state is RunState.FINISHED, status.error

    cal = status.settings.calibration
    for sweep in status.sweeps:
        assert sweep.remanence_oe == pytest.approx(REMANENCE_OE, abs=0.5)
        assert sweep.remanence_oe == pytest.approx(
            cal.gaussmeter_scale * sweep.remanence_probe_oe + cal.gaussmeter_offset_oe
        )
        rows = (tmp_path / sweep.file_name).read_text().splitlines()
        columns = [row.split("\t") for row in rows]
        assert all(len(c) == 4 for c in columns)
        values = {c[3] for c in columns}
        assert len(values) == 1
        assert float(values.pop()) == pytest.approx(sweep.remanence_oe, rel=1e-6)
    # Read with RF off, before each of the two sweeps (and once at the end).
    assert rf_on_at_reading[:2] == [False, False]
    assert status.final_remanence_oe == pytest.approx(REMANENCE_OE, abs=0.5)


def test_lockin_remanence_failure_fails_before_rf(tmp_path):
    sim = create_simulated_lab()

    def broken() -> float:
        raise ConnectionError("serial timeout")

    sim.lab.field_meter.read_field = broken
    status = run_lockin(tmp_path, sim)

    assert status.state is RunState.FAILED
    assert "remanence" in status.error
    assert not sim.state.rf_on and sim.state.rf_hz == 0.0  # RF never set up
    assert list(tmp_path.rglob("*.csv")) == []


# VNA -----------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["each_field", "once"])
def test_vna_reads_remanence_once_before_rf_and_saves_a_column(tmp_path, mode):
    sim = create_simulated_vna_lab()
    sim.state.remanence_oe = REMANENCE_OE
    runner = VnaRunner(
        lambda: sim.lab, VnaTraceStore(tmp_path), VnaLimits(), RunGuard(), lambda _s: 0
    )
    status = runner.wait(
        runner.start(vna_settings(background_mode=mode)).run_id, timeout_s=30
    )
    assert status.state is RunState.FINISHED, status.error

    assert TRACE_HEADER[-1] == "Remanence_Sample_Oe"
    assert BACKGROUND_HEADER[-1] == "Remanence_Sample_Oe"
    commands = sim.state.commands
    assert commands.index("read_field") < commands.index("output True")
    assert status.remanence_oe == pytest.approx(REMANENCE_OE, abs=0.5)
    assert status.remanence_probe_oe is not None
    assert status.final_remanence_oe == pytest.approx(REMANENCE_OE, abs=0.5)
    names = [t.file_name for t in status.traces] + [
        t.background_file_name for t in status.traces
    ]
    for name in names:
        with (tmp_path / name).open(newline="") as handle:
            values = {row["Remanence_Sample_Oe"] for row in csv.DictReader(handle)}
        assert len(values) == 1
        assert float(values.pop()) == pytest.approx(status.remanence_oe)
    saved = json.loads((tmp_path / status.settings_file_name).read_text())
    assert saved["remanence_oe"] == pytest.approx(status.remanence_oe)


def test_vna_remanence_failure_fails_before_rf(tmp_path):
    sim = create_simulated_vna_lab()
    sim.state.field_meter_fails = True
    runner = VnaRunner(
        lambda: sim.lab, VnaTraceStore(tmp_path), VnaLimits(), RunGuard(), lambda _s: 0
    )
    status = runner.wait(runner.start(vna_settings()).run_id, timeout_s=30)

    assert status.state is RunState.FAILED
    assert "remanence" in status.error
    assert "output True" not in sim.state.commands


# Pages ---------------------------------------------------------------------------


def test_both_pages_show_the_remanence():
    for script in ("app.js", "vna.js"):
        text = (WEB / script).read_text(encoding="utf-8")
        assert "remanence_oe" in text and "final_remanence_oe" in text
