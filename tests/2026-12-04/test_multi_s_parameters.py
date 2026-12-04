"""Several S-parameters from one VNA run, one file per S-parameter (2026-12-04).

The user ticks any of S21, S11, S12, S22. S21 and S11 come from one forward
sweep (port 1 drives); S12 and S22 need the VNA's reverse sweep (port 2
drives), so ticking either one roughly doubles the sweep time. Every
S-parameter is normalized by its own background and has its own field
difference, and is saved in its own file. The S-parameter comes right after
the field in the file name.
"""

import csv
import math
import time
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api import create_app
from app.config import AppConfig
from app.instruments.simulated import create_simulated_lab
from app.instruments.simulated_vna import create_simulated_vna_lab
from app.instruments.vna import RohdeSchwarzVna
from app.models import RunState, SweepState
from app.run_guard import RunGuard
from app.vna_measurement import VnaRunner
from app.vna_models import VnaLimits, VnaRunSettings, VnaSweepSettings
from app.vna_processing import plan_field_steps, preview_vna_run
from app.vna_storage import VnaTraceStore


def fast_settings(s_parameters, **changes):
    base = {
        "sweep": {
            "start_ghz": 4.0,
            "stop_ghz": 8.0,
            "points": 401,
            "s_parameters": s_parameters,
        },
        "field_start_oe": 1500.0,
        "field_stop_oe": 1600.0,
        "field_step_oe": 100.0,
        "background_wait_ms": 0,
        "settle_wait_ms": 0,
        "ramp_wait_ms": 0,
    }
    base.update(changes)
    return VnaRunSettings(**base)


def run_to_end(tmp_path, settings):
    sim = create_simulated_vna_lab()
    runner = VnaRunner(
        lambda: sim.lab,
        VnaTraceStore(tmp_path),
        VnaLimits(),
        RunGuard(),
        lambda _s: None,
    )
    status = runner.wait(runner.start(settings).run_id, timeout_s=30)
    assert status.state is RunState.FINISHED, status.error
    assert status.shutdown_errors == []
    return status, sim, runner


def read_csv(path):
    with path.open(newline="") as handle:
        return list(csv.DictReader(handle))


def raw_magnitudes(rows):
    return [abs(complex(float(r["Raw_Real"]), float(r["Raw_Imag"]))) for r in rows]


# 1. Settings ----------------------------------------------------------------


def test_the_default_is_the_forward_pair_s21_and_s11():
    assert VnaSweepSettings().s_parameters == ["S21", "S11"]


def test_s_parameters_are_put_in_a_fixed_order_forward_first():
    sweep = VnaSweepSettings(s_parameters=["S22", "S11", "S12", "S21"])
    assert sweep.s_parameters == ["S21", "S11", "S12", "S22"]


@pytest.mark.parametrize(
    "bad", [[], ["S21", "S21"], ["S31"], ["S21; *RST"], "S21"], ids=repr
)
def test_bad_s_parameter_lists_are_refused(bad):
    with pytest.raises(ValidationError):
        VnaSweepSettings(s_parameters=bad)


def test_reverse_sweep_is_needed_only_for_s12_or_s22():
    assert not VnaSweepSettings(s_parameters=["S21", "S11"]).needs_reverse_sweep
    assert VnaSweepSettings(s_parameters=["S12"]).needs_reverse_sweep
    assert VnaSweepSettings(s_parameters=["S21", "S22"]).needs_reverse_sweep


# 2. Driver ------------------------------------------------------------------


class FakeResource:
    def __init__(self, replies=None):
        self.writes: list[str] = []
        self.queries: list[str] = []
        self.replies = dict(replies or {})
        self.timeout = 0

    def write(self, message):
        self.writes.append(message)

    def query(self, message):
        self.queries.append(message)
        return self.replies.get(message, "1")

    def clear(self):
        pass

    def close(self):
        pass


def test_configure_puts_one_s_parameter_on_each_app_trace():
    # What the lab's ZNB43 had on 2026-12-04: two traces, both S21.
    resource = FakeResource({"CALC1:PAR:CAT?": "'Trc2,S21,Trc1,S21'"})
    RohdeSchwarzVna(resource).configure(VnaSweepSettings(s_parameters=["S21", "S11"]))
    assert "CALC1:PAR:MEAS 'Trc1', 'S21'" in resource.writes
    assert "CALC1:PAR:MEAS 'Trc2', 'S11'" in resource.writes
    assert not any("PAR:DEL" in w for w in resource.writes)


def test_configure_creates_and_shows_missing_traces():
    resource = FakeResource({"CALC1:PAR:CAT?": "'Trc1,S21'"})
    RohdeSchwarzVna(resource).configure(
        VnaSweepSettings(s_parameters=["S21", "S11", "S12", "S22"])
    )
    for n, name in enumerate(["S11", "S12", "S22"], start=2):
        assert f"CALC1:PAR:SDEF 'Trc{n}', '{name}'" in resource.writes
        assert f"DISP:WIND1:TRAC{n}:FEED 'Trc{n}'" in resource.writes


def test_configure_deletes_unused_app_traces_so_no_reverse_sweep_runs():
    """A leftover Trc2 = S22 would make every sweep run port 2 as well."""
    resource = FakeResource({"CALC1:PAR:CAT?": "'Trc1,S21,Trc2,S22,Mine,S11'"})
    RohdeSchwarzVna(resource).configure(VnaSweepSettings(s_parameters=["S21"]))
    assert "CALC1:PAR:DEL 'Trc2'" in resource.writes
    assert not any("'Mine'" in w for w in resource.writes)  # not the app's


def test_capture_triggers_once_and_reads_each_trace_by_name():
    resource = FakeResource(
        {
            "CALC1:PAR:CAT?": "'Trc1,S21'",
            "CALC1:DATA:TRAC? 'Trc1', SDAT": "1,2,3,4",
            "CALC1:DATA:TRAC? 'Trc2', SDAT": "-1,0.5,0,-2",
        }
    )
    vna = RohdeSchwarzVna(resource)
    vna.configure(VnaSweepSettings(s_parameters=["S11", "S21"]))
    resource.queries.clear()
    traces = vna.capture()
    assert traces == {"S21": [1 + 2j, 3 + 4j], "S11": [-1 + 0.5j, -2j]}
    assert resource.queries.count("INIT1:IMM; *OPC?") == 1


def test_capture_timeout_doubles_for_the_reverse_sweep():
    resource = FakeResource({"CALC1:PAR:CAT?": "'Trc1,S21'"})
    vna = RohdeSchwarzVna(resource)
    slow = {"points": 8001, "if_bandwidth_hz": 10, "averages": 1}
    resource.replies["CALC1:DATA:TRAC? 'Trc1', SDAT"] = "1,0"
    vna.configure(VnaSweepSettings(s_parameters=["S21"], **slow))
    vna.capture()
    forward = resource.timeout
    resource.replies["CALC1:DATA:TRAC? 'Trc2', SDAT"] = "1,0"
    vna.configure(VnaSweepSettings(s_parameters=["S21", "S12"], **slow))
    vna.capture()
    assert resource.timeout > 1.9 * forward


# 3. Run engine and files -----------------------------------------------------


def test_the_pair_saves_two_files_per_field_from_one_sweep(tmp_path):
    status, sim, _ = run_to_end(tmp_path, fast_settings(["S21", "S11"]))
    fields = len(status.traces)
    # One background and one field sweep per field, whatever is ticked.
    assert sim.state.captures == 2 * fields
    assert sim.state.reverse_sweeps == 0
    for trace in status.traces:
        assert trace.state is SweepState.COMPLETE
        assert set(trace.file_names) == {"S21", "S11"}
        assert set(trace.background_file_names) == {"S21", "S11"}
        for name in [*trace.file_names.values(), *trace.background_file_names.values()]:
            assert len(read_csv(tmp_path / name)) == 401
        assert trace.file_name == trace.file_names["S21"]  # first ticked
    csvs = sorted(p.name for p in tmp_path.glob("*.csv"))
    assert len(csvs) == 4 * fields


def test_the_s_parameter_follows_the_field_in_the_file_name(tmp_path):
    status, _, _ = run_to_end(tmp_path, fast_settings(["S21", "S11"]))
    trace = status.traces[0]
    assert f"-{trace.field_oe:+07.1f}Oe-S11-sample" in trace.file_names["S11"]
    assert "-000-background-S11-sample" in trace.background_file_names["S11"]


def test_each_file_holds_its_own_s_parameter(tmp_path):
    """The simulated S11 is about 10x smaller than S21; a mix-up shows."""
    status, _, _ = run_to_end(tmp_path, fast_settings(["S21", "S11"]))
    trace = status.traces[0]
    s21 = raw_magnitudes(read_csv(tmp_path / trace.file_names["S21"]))
    s11 = raw_magnitudes(read_csv(tmp_path / trace.file_names["S11"]))
    assert min(s21) > 0.25
    assert max(s11) < 0.1


def test_each_s_parameter_is_normalized_by_its_own_background(tmp_path):
    """Far from resonance S/S_bg is 1 (0 dB) only with the matching background.

    With S11 divided by the S21 background it would sit near -20 dB.
    """
    status, _, _ = run_to_end(tmp_path, fast_settings(["S21", "S11"]))
    for name in status.traces[0].file_names.values():
        rows = read_csv(tmp_path / name)
        # 4 GHz is far below the 1500 Oe resonance (about 6.2 GHz).
        assert float(rows[0]["Norm_Amp_dB"]) == pytest.approx(0.0, abs=0.05)


def test_s11_shows_the_resonance_too(tmp_path):
    status, _, _ = run_to_end(tmp_path, fast_settings(["S11"]))
    rows = read_csv(tmp_path / status.traces[0].file_names["S11"])
    assert max(abs(float(r["Norm_Amp_dB"])) for r in rows) > 0.5


def test_the_field_difference_compares_like_with_like(tmp_path):
    status, _, _ = run_to_end(tmp_path, fast_settings(["S21", "S11"]))
    for s_param in ("S21", "S11"):
        current = read_csv(tmp_path / status.traces[1].file_names[s_param])
        previous = read_csv(tmp_path / status.traces[0].file_names[s_param])
        for row_now, row_before in zip(current, previous, strict=True):
            n_now = complex(float(row_now["Real_Part"]), float(row_now["Imag_Part"]))
            n_before = complex(
                float(row_before["Real_Part"]), float(row_before["Imag_Part"])
            )
            expected = 20 * math.log10(abs(n_now / n_before))
            assert float(row_now["Diff_Amp_dB"]) == pytest.approx(expected, abs=1e-6)


def test_ticking_s12_runs_the_reverse_sweep_and_saves_it(tmp_path):
    status, sim, _ = run_to_end(tmp_path, fast_settings(["S21", "S11", "S12", "S22"]))
    assert sim.state.reverse_sweeps == sim.state.captures
    trace = status.traces[0]
    assert set(trace.file_names) == {"S21", "S11", "S12", "S22"}
    s12 = read_csv(tmp_path / trace.file_names["S12"])
    s21 = read_csv(tmp_path / trace.file_names["S21"])
    # The simulated sample is non-reciprocal: the S12 dip is shallower.
    assert min(float(r["Norm_Amp_dB"]) for r in s12) > min(
        float(r["Norm_Amp_dB"]) for r in s21
    )


def test_a_single_s_parameter_saves_a_single_file_per_field(tmp_path):
    status, _, _ = run_to_end(tmp_path, fast_settings(["S12"]))
    assert all(set(t.file_names) == {"S12"} for t in status.traces)
    assert len(list(tmp_path.glob("*.csv"))) == 2 * len(status.traces)


def test_one_background_per_run_is_also_split_by_s_parameter(tmp_path):
    status, _, _ = run_to_end(
        tmp_path, fast_settings(["S21", "S11"], background_mode="once")
    )
    names = status.background_file_names
    assert set(names) == {"S21", "S11"}
    assert "vna-background-S11-" in names["S11"]
    assert all(t.background_file_names == names for t in status.traces)


# 4. Preview and API ----------------------------------------------------------


def test_the_preview_doubles_the_sweep_time_for_the_reverse_sweep():
    limits = VnaLimits()
    forward = preview_vna_run(fast_settings(["S21", "S11"]), limits)
    both = preview_vna_run(fast_settings(["S21", "S11", "S12", "S22"]), limits)
    assert not forward.reverse_sweep and both.reverse_sweep
    assert both.estimated_sweep_seconds == pytest.approx(
        2 * forward.estimated_sweep_seconds
    )
    steps, _ = plan_field_steps(fast_settings(["S21", "S22"]))
    assert set(steps[0].file_names) == {"S21", "S22"}
    assert "-S22-sample?Oe-" in steps[0].file_names["S22"]


def make_client(tmp_path):
    config = replace(AppConfig.from_env({}), data_dir=tmp_path)
    vna_sim = create_simulated_vna_lab()
    lockin_sim = create_simulated_lab()
    app = create_app(
        config,
        lab_factory=lambda: lockin_sim.lab,
        vna_lab_factory=lambda: vna_sim.lab,
        sleep=lambda _s: None,
    )
    return TestClient(app)


def test_the_trace_endpoint_serves_each_s_parameter(tmp_path):
    client = make_client(tmp_path)
    settings = fast_settings(["S21", "S11"]).model_dump(mode="json")
    run_id = client.post("/api/vna/runs", json=settings).json()["run_id"]
    deadline = time.monotonic() + 30
    while client.get(f"/api/vna/runs/{run_id}").json()["state"] == "running":
        assert time.monotonic() < deadline
        time.sleep(0.02)

    default = client.get(f"/api/vna/runs/{run_id}/traces/0").json()
    assert default["s_parameter"] == "S21"
    s11 = client.get(f"/api/vna/runs/{run_id}/traces/0?s_parameter=S11").json()
    assert s11["s_parameter"] == "S11"
    assert s11["real"] != default["real"]
    missing = client.get(f"/api/vna/runs/{run_id}/traces/0?s_parameter=S22")
    assert missing.status_code == 404
    bad = client.get(f"/api/vna/runs/{run_id}/traces/0?s_parameter=S99")
    assert bad.status_code == 422
