"""Where measurement data goes, what VNA files are called, and the VNA plots.

Approved 2026-12-02: the running app may save under the base folder set as
``FMR_DATA_DIR`` in ``.env`` (e.g. ``C:/Users/suzukilab/Desktop/data``),
outside the repository. Users type their own subfolder on the page. Lock-in
and VNA runs share the base folder (no extra ``vna/`` level). Tests never
write outside the repository, so pytest's temporary folders live in
``.cache/``.
"""

import time
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api import create_app
from app.config import PROJECT_ROOT, AppConfig, ConfigError, resolve_data_dir
from app.instruments.simulated_vna import create_simulated_vna_lab
from app.vna_models import VnaRunSettings
from app.vna_storage import background_relative_path, trace_relative_path

WEB = Path(__file__).resolve().parents[2] / "src" / "web"


def test_pytest_temporary_folders_are_inside_the_repository(tmp_path):
    assert tmp_path.resolve().is_relative_to(PROJECT_ROOT)


# Base folder ----------------------------------------------------------------


def test_an_absolute_existing_folder_is_accepted_as_is(tmp_path):
    assert resolve_data_dir(str(tmp_path)) == tmp_path.resolve()


def test_an_absolute_folder_that_does_not_exist_is_refused(tmp_path):
    with pytest.raises(ConfigError, match="does not exist"):
        resolve_data_dir(str(tmp_path / "missing"))


def test_an_absolute_path_to_a_file_is_refused(tmp_path):
    file = tmp_path / "not-a-folder.txt"
    file.write_text("x")
    with pytest.raises(ConfigError, match="not a folder"):
        resolve_data_dir(str(file))


def test_a_relative_folder_must_stay_inside_the_repository(tmp_path):
    with pytest.raises(ConfigError):
        resolve_data_dir("../outside", tmp_path)


def test_the_default_base_folder_is_data_in_the_repository():
    assert AppConfig.from_env({}).data_dir == (PROJECT_ROOT / "data").resolve()


def test_vna_runs_save_in_the_shared_base_folder_without_a_vna_level(tmp_path):
    config = replace(AppConfig.from_env({}), data_dir=tmp_path)
    sim = create_simulated_vna_lab()
    app = create_app(config, vna_lab_factory=lambda: sim.lab, sleep=lambda _s: None)
    with TestClient(app) as client:
        lock_in = client.get("/api/settings/defaults").json()["data_dir"]
        vna = client.get("/api/vna/defaults").json()["data_dir"]
        shown = tmp_path.resolve().relative_to(PROJECT_ROOT).as_posix()
        assert vna == lock_in == shown  # shown repo-relative when inside
        settings = {
            "sweep": {"start_ghz": 4.0, "stop_ghz": 8.0, "points": 401},
            "field_start_oe": 700.0,
            "field_stop_oe": 700.0,
            "background_wait_ms": 0,
            "settle_wait_ms": 0,
            "ramp_wait_ms": 0,
            "save_folder": "lerato/LFO48",
        }
        run_id = client.post("/api/vna/runs", json=settings).json()["run_id"]
        deadline = time.monotonic() + 10
        while (status := client.get(f"/api/vna/runs/{run_id}").json())[
            "state"
        ] == "running" and time.monotonic() < deadline:
            time.sleep(0.02)
    assert status["state"] == "finished", status["error"]
    trace = tmp_path / status["traces"][0]["file_name"]
    assert trace.exists()
    assert trace.parent == tmp_path / "lerato" / "LFO48"
    assert not (tmp_path / "vna").exists()


# VNA file names ---------------------------------------------------------------


def _settings(**sweep: object) -> VnaRunSettings:
    base = {"points": 8001, "if_bandwidth_hz": 1000, "power_dbm": 5.0, "averages": 16}
    return VnaRunSettings(
        sweep={**base, **sweep},
        file_prefix="vna_LFO48",
        save_folder="lerato",
        calibration={"field_per_volt_oe": 984.0, "aux_output_inverted": False},
    )


def test_trace_names_carry_power_bandwidth_averages_and_points():
    assert trace_relative_path(_settings(), 1, 1499.6, 1500.04, s_parameter="S21") == (
        "lerato/vna_LFO48-001-+1499.6Oe-S21-sample+1500.0Oe-984OeV-1.544x-11.956Oe-"
        "+5.0dBm-1000Hz-16avg-8001pts.csv"
    )


def test_background_names_carry_the_same_tag():
    tags = "S21-sample+0000.2Oe-984OeV-1.544x-11.956Oe-+5.0dBm-1000Hz-16avg-8001pts"
    assert (
        background_relative_path(_settings(), 3, 0.2, s_parameter="S21")
        == f"lerato/vna_LFO48-003-background-{tags}.csv"
    )
    once = _settings().model_copy(update={"background_mode": "once"})
    assert (
        background_relative_path(once, 3, 0.2, s_parameter="S21")
        == f"lerato/vna_LFO48-background-{tags}.csv"
    )


@pytest.mark.parametrize(
    ("ifbw", "power", "text"),
    [
        (10_000, -10.0, "-10.0dBm-10000Hz"),
        (1.5, 0.0, "+0.0dBm-1.5Hz"),
        (100, -7.25, "-7.2dBm-100Hz"),
    ],
)
def test_numbers_in_names_stay_short_and_readable(ifbw, power, text):
    name = trace_relative_path(
        _settings(if_bandwidth_hz=ifbw, power_dbm=power), 0, 0.0, s_parameter="S21"
    )
    assert f"-{text}-" in name
    assert "e+" not in name


# Plots --------------------------------------------------------------------------


def test_the_vna_page_plots_imaginary_and_real_parts_on_their_own_axes():
    page = (WEB / "vna.html").read_text(encoding="utf-8")
    for plot_id in ("amplitude-plot", "imag-plot", "real-plot"):
        assert f'id="{plot_id}"' in page
    assert 'id="complex-plot"' not in page
