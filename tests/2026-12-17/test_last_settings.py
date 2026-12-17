"""The pages start from the settings of the last run that started.

- Saved when a run starts (lock-in, VNA or field calibration), one file each,
  under ``FMR_STATE_DIR/<instrument mode>/`` (``make run`` sets ``.state``,
  inside the repository). Without ``FMR_STATE_DIR`` nothing is saved.
- A refused run is not saved; the 5000 Oe "Continue" answer never is.
- On load the file is validated again; a broken file falls back to the
  built-in defaults with a note. The Oe/V always comes from ``.env``.
- The defaults endpoints also return the built-in settings (for "Reset").
"""

import json
import time
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api import create_app
from app.config import AppConfig, ConfigError
from app.instruments.simulated import create_simulated_lab, simulated_field_lab
from app.instruments.simulated_vna import create_simulated_vna_lab
from app.models import RunSettings

LOCKIN = {
    "frequencies_ghz": [9.0],
    "field_range_oe": 200.0,
    "field_step_oe": 50.0,
    "step_wait_ms": 1,
    "ramp_wait_ms": 0,
    "saturate_wait_ms": 0,
    "zero_wait_ms": 0,
    "lockin": {"time_constant_index": 0},
    "resonance": {"g_factor": 2.1, "meff_emu_cc": 155.0},
    "calibration": {"gaussmeter_scale": 1.6, "gaussmeter_offset_oe": -10.5},
    "save_folder": "sample-A",
    "file_prefix": "run",
}
VNA = {
    "sweep": {"start_ghz": 4.0, "stop_ghz": 8.0, "points": 401},
    "field_start_oe": 600.0,
    "field_stop_oe": 800.0,
    "field_step_oe": 100.0,
    "background_wait_ms": 0,
    "settle_wait_ms": 0,
    "ramp_wait_ms": 0,
}
CALIBRATION = {
    "field_step_oe": 500.0,
    "settle_wait_ms": 0,
    "saturate_wait_ms": 0,
    "ramp_wait_ms": 0,
    "ramp_step_v": 0.1,
    "center_source": "measure",
}


def make_client(tmp_path: Path, state_dir: Path | None, env=None) -> TestClient:
    config = replace(
        AppConfig.from_env(env or {}), data_dir=tmp_path / "data", state_dir=state_dir
    )
    (tmp_path / "data").mkdir(exist_ok=True)
    lab = create_simulated_lab()
    vna = create_simulated_vna_lab()
    app = create_app(
        config,
        lab_factory=lambda: lab.lab,
        vna_lab_factory=lambda: vna.lab,
        calibration_lab_factory=lambda: simulated_field_lab(lab),
        sleep=lambda _s: None,
    )
    return TestClient(app)


def finish(client: TestClient, path: str, run_id: str) -> None:
    deadline = time.monotonic() + 30
    while client.get(f"{path}/{run_id}").json()["state"] in (
        "running",
        "awaiting_probe",
    ):
        assert time.monotonic() < deadline
        time.sleep(0.02)


def start_lockin(client: TestClient, settings: dict) -> None:
    started = client.post("/api/runs", json=settings)
    assert started.status_code == 201, started.text
    finish(client, "/api/runs", started.json()["run_id"])


# ---------- configuration --------------------------------------------------


def test_state_dir_is_off_unless_set(tmp_path):
    assert AppConfig.from_env({}, root=tmp_path).state_dir is None


def test_state_dir_is_resolved_inside_the_repository(tmp_path):
    config = AppConfig.from_env({"FMR_STATE_DIR": ".state"}, root=tmp_path)
    assert config.state_dir == (tmp_path / ".state").resolve()


@pytest.mark.parametrize("value", ["../elsewhere", "C:/Users/Public/state"])
def test_state_dir_outside_the_repository_is_refused(tmp_path, value):
    with pytest.raises(ConfigError, match="FMR_STATE_DIR"):
        AppConfig.from_env({"FMR_STATE_DIR": value}, root=tmp_path / "repo")


# ---------- lock-in --------------------------------------------------------


def test_a_restart_starts_from_the_last_lockin_run(tmp_path):
    state = tmp_path / "state"
    with make_client(tmp_path, state) as client:
        start_lockin(client, LOCKIN)
    assert (state / "simulated" / "last-lockin.json").is_file()

    with make_client(tmp_path, state) as client:
        body = client.get("/api/settings/defaults").json()
    s = body["settings"]
    assert body["settings_source"] == "last_run"
    assert s["resonance"] == {"g_factor": 2.1, "meff_emu_cc": 155.0}
    assert s["calibration"]["gaussmeter_scale"] == 1.6
    assert s["calibration"]["gaussmeter_offset_oe"] == -10.5
    assert s["save_folder"] == "sample-A"
    assert s["lockin"]["time_constant_index"] == 0
    assert body["built_in_settings"] == RunSettings().model_dump(mode="json")


def test_without_a_state_dir_nothing_is_saved_and_defaults_are_built_in(tmp_path):
    with make_client(tmp_path, None) as client:
        start_lockin(client, LOCKIN)
        body = client.get("/api/settings/defaults").json()
    assert body["settings_source"] == "defaults"
    assert body["settings"] == RunSettings().model_dump(mode="json")
    assert not any(tmp_path.rglob("last-*.json"))


def test_a_refused_run_is_not_saved(tmp_path):
    state = tmp_path / "state"
    unsafe = {**LOCKIN, "rf_power_dbm": 25.0}  # above the 20 dBm limit
    with make_client(tmp_path, state) as client:
        assert client.post("/api/runs", json=unsafe).status_code == 422
    assert not (state / "simulated" / "last-lockin.json").exists()


def test_the_continue_answer_is_never_remembered(tmp_path):
    state = tmp_path / "state"
    with make_client(tmp_path, state) as client:
        start_lockin(client, {**LOCKIN, "confirm_nonlinear": True})
    saved = json.loads((state / "simulated" / "last-lockin.json").read_text())
    assert saved["confirm_nonlinear"] is False


def test_a_broken_file_falls_back_to_the_built_in_defaults(tmp_path):
    folder = tmp_path / "state" / "simulated"
    folder.mkdir(parents=True)
    (folder / "last-lockin.json").write_text('{"field_step_oe": -5}')
    with make_client(tmp_path, tmp_path / "state") as client:
        body = client.get("/api/settings/defaults").json()
    assert body["settings_source"] == "defaults"
    assert body["settings"] == RunSettings().model_dump(mode="json")
    assert "could not be used" in body["settings_note"]


def test_the_oe_per_volt_always_comes_from_env(tmp_path):
    state = tmp_path / "state"
    with make_client(tmp_path, state) as client:
        start_lockin(client, LOCKIN)
    env = {"FMR_SINGLE_SUPPLY_OE_PER_V": "990.0"}
    with make_client(tmp_path, state, env) as client:
        s = client.get("/api/settings/defaults").json()["settings"]
        assert s["calibration"]["field_per_volt_oe"] == 990.0
        assert s["resonance"]["g_factor"] == 2.1
        assert client.post("/api/preview", json=s).status_code == 200


# ---------- VNA and calibration ---------------------------------------------


def test_a_restart_starts_from_the_last_vna_run(tmp_path):
    state = tmp_path / "state"
    with make_client(tmp_path, state) as client:
        started = client.post("/api/vna/runs", json=VNA)
        assert started.status_code == 201, started.text
        finish(client, "/api/vna/runs", started.json()["run_id"])
    with make_client(tmp_path, state) as client:
        body = client.get("/api/vna/defaults").json()
    assert body["settings_source"] == "last_run"
    assert body["settings"]["field_start_oe"] == 600.0
    assert body["settings"]["sweep"]["points"] == 401
    assert body["built_in_settings"]["field_start_oe"] == 700.0


def test_a_restart_starts_from_the_last_calibration(tmp_path):
    state = tmp_path / "state"
    with make_client(tmp_path, state) as client:
        started = client.post("/api/calibration/runs", json=CALIBRATION)
        assert started.status_code == 201, started.text
        client.post(f"/api/calibration/runs/{started.json()['run_id']}/stop")
    with make_client(tmp_path, state) as client:
        body = client.get("/api/calibration/defaults").json()
    assert body["settings_source"] == "last_run"
    assert body["settings"]["field_step_oe"] == 500.0
    assert body["settings"]["center_source"] == "measure"
    assert body["built_in_settings"]["field_step_oe"] == 250.0
