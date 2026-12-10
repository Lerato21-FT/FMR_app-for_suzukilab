"""Magnet supply choice, per-supply field limits and the linear-regime warning.

Single Kepco supply: 996.3 Oe/V, at most 9741 Oe. Two supplies: 1984.4 Oe/V,
at most 15905 Oe. Aux Out up to 10 V. Both come from ``.env`` and apply to
lock-in and VNA runs. Above 5000 Oe the gaussmeter-to-sample calibration is
not linear, so a run that goes there needs ``confirm_nonlinear``.
"""

import time
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from app.api import create_app
from app.calibration import estimate_resonance_field_oe
from app.config import AppConfig, ConfigError
from app.instruments.simulated import create_simulated_lab
from app.instruments.simulated_vna import create_simulated_vna_lab
from app.models import Orientation

LOCKIN_FAST = {
    "frequencies_ghz": [10.0],
    "field_step_oe": 20.0,
    "step_wait_ms": 1,
    "lockin": {"time_constant_index": 0},
    "ramp_wait_ms": 0,
    "saturate_wait_ms": 0,
    "zero_wait_ms": 0,
}

VNA_FAST = {
    "sweep": {"start_ghz": 4.0, "stop_ghz": 8.0, "points": 101},
    "field_step_oe": 100.0,
    "background_wait_ms": 0,
    "settle_wait_ms": 0,
    "ramp_wait_ms": 0,
}

HRES_10GHZ = estimate_resonance_field_oe(10.0, 2.0, 140.0, Orientation.IN_PLANE)


def lockin_settings(top_field_oe: float, supply: str = "single", **extra) -> dict:
    """Lock-in settings whose 10 GHz sweep starts at ``top_field_oe``."""
    assert HRES_10GHZ is not None
    return {
        **LOCKIN_FAST,
        "field_range_oe": 2 * (top_field_oe - HRES_10GHZ),
        "calibration": {"magnet_supply": supply},
        **extra,
    }


def vna_settings(top_field_oe: float, supply: str = "single", **extra) -> dict:
    """VNA settings with two fields, the highest at ``top_field_oe``."""
    return {
        **VNA_FAST,
        "field_start_oe": top_field_oe - 100.0,
        "field_stop_oe": top_field_oe,
        "calibration": {"magnet_supply": supply},
        **extra,
    }


@pytest.fixture
def client(tmp_path):
    config = replace(AppConfig.from_env({}), data_dir=tmp_path)
    lockin_sim = create_simulated_lab()
    vna_sim = create_simulated_vna_lab()
    app = create_app(
        config,
        lab_factory=lambda: lockin_sim.lab,
        vna_lab_factory=lambda: vna_sim.lab,
        sleep=lambda _s: None,
    )
    with TestClient(app) as test_client:
        yield test_client


def wait_until_done(client, path):
    deadline = time.monotonic() + 30
    while True:
        body = client.get(path).json()
        if body["state"] != "running" or time.monotonic() > deadline:
            return body
        time.sleep(0.02)


# ---------- configuration (.env) -------------------------------------------


def test_env_defaults_are_the_labview_supply_values():
    config = AppConfig.from_env({})
    for limits in (config.limits, config.vna_limits):
        assert limits.max_aux_voltage_v == 10.0
        assert limits.magnet.single.field_per_volt_oe == 996.3
        assert limits.magnet.single.max_field_oe == 9741
        assert limits.magnet.double.field_per_volt_oe == 1984.4
        assert limits.magnet.double.max_field_oe == 15905
        assert limits.magnet.linear_field_limit_oe == 5000


def test_env_values_override_the_defaults():
    config = AppConfig.from_env(
        {
            "FMR_MAX_AUX_VOLTAGE_V": "8",
            "FMR_SINGLE_SUPPLY_OE_PER_V": "990",
            "FMR_SINGLE_SUPPLY_MAX_FIELD_OE": "9000",
            "FMR_DOUBLE_SUPPLY_OE_PER_V": "1980",
            "FMR_DOUBLE_SUPPLY_MAX_FIELD_OE": "15000",
            "FMR_LINEAR_FIELD_LIMIT_OE": "4500",
        }
    )
    magnet = config.vna_limits.magnet
    assert config.vna_limits.max_aux_voltage_v == 8.0
    assert (magnet.single.field_per_volt_oe, magnet.single.max_field_oe) == (990, 9000)
    assert (magnet.double.field_per_volt_oe, magnet.double.max_field_oe) == (
        1980,
        15000,
    )
    assert magnet.linear_field_limit_oe == 4500


@pytest.mark.parametrize("old", ["FMR_MAX_FIELD_OE", "FMR_VNA_MAX_AUX_VOLTAGE_V"])
def test_removed_settings_are_refused_not_ignored(old):
    with pytest.raises(ConfigError, match=old):
        AppConfig.from_env({old: "5"})


# ---------- lock-in --------------------------------------------------------


def test_lockin_double_supply_uses_1984_4_oe_per_volt(client):
    body = client.post("/api/preview", json=lockin_settings(3000.0, "double")).json()
    sweep = body["sweeps"][0]
    # Inverted output: +3000 Oe needs -3000 / 1984.4 = -1.512 V.
    assert sweep["begin_v"] == pytest.approx(-3000.0 / 1984.4, abs=0.001)
    assert body["limit_errors"] == []


def test_lockin_can_be_uninverted(client):
    settings = lockin_settings(3000.0)
    settings["calibration"]["aux_output_inverted"] = False
    sweep = client.post("/api/preview", json=settings).json()["sweeps"][0]
    assert sweep["begin_v"] == pytest.approx(3000.0 / 996.3, abs=0.001)


def test_lockin_single_supply_cuts_fields_above_9741_oe(client):
    # Lock-in sweeps are cut at the limit, not refused (see
    # test_lockin_sweep_modes.py); VNA runs are still refused.
    body = client.post("/api/preview", json=lockin_settings(9800.0)).json()
    assert body["limit_errors"] == []
    assert body["sweeps"][0]["begin_field_oe"] <= 9741
    assert any("9741 Oe" in w for w in body["warnings"])


def test_lockin_double_supply_allows_9800_and_cuts_above_15905_oe(client):
    ok = client.post("/api/preview", json=lockin_settings(9800.0, "double")).json()
    assert ok["limit_errors"] == []
    assert ok["sweeps"][0]["cut"] is False
    cut = client.post("/api/preview", json=lockin_settings(16000.0, "double")).json()
    assert cut["sweeps"][0]["begin_field_oe"] <= 15905
    assert any("15905 Oe" in w for w in cut["warnings"])


def test_lockin_rejects_a_conversion_that_disagrees_with_env(client):
    settings = lockin_settings(3000.0)
    settings["calibration"]["field_per_volt_oe"] = 500.0
    assert client.post("/api/preview", json=settings).status_code == 422
    assert client.post("/api/runs", json=settings).status_code == 422


def test_lockin_warns_above_5000_oe_and_needs_confirmation(client):
    low = client.post("/api/preview", json=lockin_settings(4900.0)).json()
    assert low["warnings"] == []
    high = client.post("/api/preview", json=lockin_settings(5200.0)).json()
    assert high["limit_errors"] == []
    assert len(high["warnings"]) == 1
    assert "5000 Oe" in high["warnings"][0]

    refused = client.post("/api/runs", json=lockin_settings(5200.0))
    assert refused.status_code == 409
    detail = refused.json()["detail"]
    assert detail["code"] == "confirm_nonlinear"
    assert detail["warnings"] == high["warnings"]

    started = client.post(
        "/api/runs", json=lockin_settings(5200.0, confirm_nonlinear=True)
    )
    assert started.status_code == 201
    run_id = started.json()["run_id"]
    assert wait_until_done(client, f"/api/runs/{run_id}")["state"] == "finished"


# ---------- VNA ------------------------------------------------------------


def test_vna_defaults_are_single_supply_inverted_and_10_v(client):
    body = client.get("/api/vna/defaults").json()
    cal = body["settings"]["calibration"]
    assert cal["magnet_supply"] == "single"
    assert cal["field_per_volt_oe"] == 996.3
    assert cal["aux_output_inverted"] is True
    assert body["limits"]["max_aux_voltage_v"] == 10.0


def test_vna_double_supply_and_uninverted_conversion(client):
    settings = vna_settings(3000.0, "double")
    settings["calibration"]["aux_output_inverted"] = False
    steps = client.post("/api/vna/preview", json=settings).json()["steps"]
    assert steps[-1]["aux_voltage_v"] == pytest.approx(3000.0 / 1984.4, abs=0.001)


def test_vna_field_limits_follow_the_supply(client):
    single = client.post("/api/vna/preview", json=vna_settings(9800.0)).json()
    assert any("9741 Oe limit" in e for e in single["limit_errors"])
    double = client.post("/api/vna/preview", json=vna_settings(9800.0, "double")).json()
    assert double["limit_errors"] == []


def test_vna_warns_above_5000_oe_and_needs_confirmation(client):
    assert (
        client.post("/api/vna/preview", json=vna_settings(4900.0)).json()["warnings"]
        == []
    )
    refused = client.post("/api/vna/runs", json=vna_settings(5200.0))
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "confirm_nonlinear"
    started = client.post(
        "/api/vna/runs", json=vna_settings(5200.0, confirm_nonlinear=True)
    )
    assert started.status_code == 201
    run_id = started.json()["run_id"]
    assert wait_until_done(client, f"/api/vna/runs/{run_id}")["state"] == "finished"
