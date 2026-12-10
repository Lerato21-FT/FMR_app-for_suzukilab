"""VNA routes: defaults, preview, a full simulated run over HTTP, and errors."""

import time
from dataclasses import replace

from fastapi.testclient import TestClient

from app.api import create_app
from app.config import AppConfig
from app.instruments.simulated import create_simulated_lab
from app.instruments.simulated_vna import create_simulated_vna_lab

FAST = {
    "sweep": {"start_ghz": 4.0, "stop_ghz": 8.0, "points": 401},
    "field_start_oe": 700.0,
    "field_stop_oe": 800.0,
    "field_step_oe": 100.0,
    "background_wait_ms": 0,
    "settle_wait_ms": 0,
    "ramp_wait_ms": 0,
}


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
    return TestClient(app), vna_sim


def wait_for(client, run_id):
    deadline = time.monotonic() + 30
    while True:
        status = client.get(f"/api/vna/runs/{run_id}").json()
        if status["state"] != "running" or time.monotonic() > deadline:
            return status
        time.sleep(0.02)


def test_defaults_report_the_vna_limits_and_settings(tmp_path):
    client, _ = make_client(tmp_path)
    body = client.get("/api/vna/defaults").json()
    assert body["limits"]["max_points"] == 80_000
    assert body["limits"]["max_power_dbm"] == 5.0
    assert body["limits"]["max_aux_voltage_v"] == 10.0
    assert body["settings"]["calibration"]["field_per_volt_oe"] == 996.3
    assert body["instrument_mode"] == "simulated"


def test_preview_lists_fields_voltages_and_limit_errors(tmp_path):
    client, _ = make_client(tmp_path)
    body = client.post("/api/vna/preview", json=FAST).json()
    # Single supply, inverted: -700/996.3 = -0.7026, -800/996.3 = -0.8030.
    assert [s["aux_voltage_v"] for s in body["steps"]] == [-0.703, -0.803]
    assert body["limit_errors"] == []
    unsafe = {**FAST, "field_stop_oe": 11000.0}  # 11.04 V at 996.3 Oe/V
    body = client.post("/api/vna/preview", json=unsafe).json()
    assert any("Aux Out" in e for e in body["limit_errors"])


def test_a_simulated_run_over_http_saves_files_and_serves_traces(tmp_path):
    client, sim = make_client(tmp_path)
    response = client.post("/api/vna/runs", json=FAST)
    assert response.status_code == 201
    status = wait_for(client, response.json()["run_id"])
    assert status["state"] == "finished", status["error"]
    assert (tmp_path / status["traces"][0]["file_name"]).exists()

    trace = client.get(
        f"/api/vna/runs/{status['run_id']}/traces/0", params={"max_points": 50}
    ).json()
    assert len(trace["frequency_ghz"]) <= 50
    assert trace["total_points"] == 401
    assert client.get("/api/vna/runs/latest").json()["run_id"] == status["run_id"]
    assert sim.state.rf_on is False


def test_bad_requests_are_rejected(tmp_path):
    client, _ = make_client(tmp_path)
    unsafe = {**FAST, "sweep": {**FAST["sweep"], "power_dbm": 20.0}}
    assert client.post("/api/vna/runs", json=unsafe).status_code == 422
    reversed_sweep = {**FAST, "sweep": {"start_ghz": 9.0, "stop_ghz": 8.0}}
    assert client.post("/api/vna/runs", json=reversed_sweep).status_code == 422
    bad_param = {**FAST, "sweep": {**FAST["sweep"], "s_parameter": "S21; *RST"}}
    assert client.post("/api/vna/runs", json=bad_param).status_code == 422
    escape = {**FAST, "save_folder": "../outside"}
    assert client.post("/api/vna/runs", json=escape).status_code == 422
    assert client.get("/api/vna/runs/nope").status_code == 404
    run_id = client.post("/api/vna/runs", json=FAST).json()["run_id"]
    wait_for(client, run_id)
    assert client.get(f"/api/vna/runs/{run_id}/traces/99").status_code == 404
    assert (
        client.get(
            f"/api/vna/runs/{run_id}/traces/0", params={"max_points": 0}
        ).status_code
        == 422
    )


def test_a_lock_in_run_is_refused_while_a_vna_run_is_active(tmp_path):
    client, _ = make_client(tmp_path)
    app = client.app
    app.state.vna_runner._guard.claim("VNA")  # simulate an active VNA run
    lockin = {
        "frequencies_ghz": [10.0],
        "step_wait_ms": 1,
        "lockin": {"time_constant_index": 0},
    }
    response = client.post("/api/runs", json=lockin)
    assert response.status_code == 409
    assert "VNA" in response.json()["detail"]
