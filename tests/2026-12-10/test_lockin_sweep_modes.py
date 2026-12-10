"""Lock-in sweeps: cut at the magnet limit, field and frequency entry modes.

- A lock-in sweep that asks for more than the supply's maximum field (or the
  Aux Out limit) is cut there, with a warning, instead of being refused.
  A sweep entirely beyond the limit is refused; a resonance guess beyond it
  only warns (the guess may be wrong).
- The field window is either centred on the Kittel guess (range) or given
  as start and stop fields, swept from start to stop.
- Frequencies are either a list or start, stop and step (either direction,
  stop included).

Expected numbers are worked out by hand: single supply 996.3 Oe/V and 9741 Oe
gives 9741 / 996.3 = 9.7772 V, so 9.777 V (whole mV, inside the limit);
double supply 1984.4 Oe/V and 15905 Oe gives 8.0150 V.
"""

import time
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from app.api import create_app
from app.calibration import estimate_resonance_field_oe
from app.config import AppConfig
from app.instruments.simulated import create_simulated_lab
from app.models import Limits, Orientation, RunSettings
from app.sweep_plan import plan_sweeps

FAST = {
    "frequencies_ghz": [10.0],
    "field_step_oe": 20.0,
    "step_wait_ms": 1,
    "lockin": {"time_constant_index": 0},
    "ramp_wait_ms": 0,
    "saturate_wait_ms": 0,
    "zero_wait_ms": 0,
}

HRES_10GHZ = estimate_resonance_field_oe(10.0, 2.0, 140.0, Orientation.IN_PLANE)


def centred(top_field_oe: float, supply: str = "single", **extra) -> dict:
    """Centred settings whose 10 GHz sweep would start at ``top_field_oe``."""
    assert HRES_10GHZ is not None
    return {
        **FAST,
        "field_range_oe": 2 * (top_field_oe - HRES_10GHZ),
        "calibration": {"magnet_supply": supply},
        **extra,
    }


def start_stop(start: float, stop: float, supply: str = "single", **extra) -> dict:
    """Settings that sweep from ``start`` to ``stop`` Oe at every frequency."""
    return {
        **FAST,
        "field_mode": "start_stop",
        "field_start_oe": start,
        "field_stop_oe": stop,
        "calibration": {"magnet_supply": supply},
        **extra,
    }


@pytest.fixture
def client(tmp_path):
    config = replace(AppConfig.from_env({}), data_dir=tmp_path)
    sim = create_simulated_lab()
    app = create_app(config, lab_factory=lambda: sim.lab, sleep=lambda _s: None)
    with TestClient(app) as test_client:
        yield test_client


def preview(client, settings: dict) -> dict:
    response = client.post("/api/preview", json=settings)
    assert response.status_code == 200, response.text
    return response.json()


# ---------- cutting at the limit -------------------------------------------


def test_a_sweep_above_the_single_supply_maximum_is_cut_not_refused(client):
    body = preview(client, centred(12000.0))
    assert body["limit_errors"] == []
    sweep = body["sweeps"][0]
    assert sweep["begin_v"] == -9.777  # inverted output
    assert sweep["begin_field_oe"] == pytest.approx(9.777 * 996.3)
    assert sweep["begin_field_oe"] <= 9741
    assert sweep["requested_begin_field_oe"] == pytest.approx(12000.0, abs=1.0)
    assert sweep["cut"] is True
    assert any("cut" in w and "9741 Oe" in w for w in body["warnings"])


def test_a_sweep_inside_the_limit_is_not_cut(client):
    body = preview(client, centred(3000.0))
    assert body["sweeps"][0]["cut"] is False
    assert not any("cut" in w for w in body["warnings"])


def test_the_double_supply_cuts_at_15905_oe(client):
    sweep = preview(client, centred(17000.0, "double"))["sweeps"][0]
    assert sweep["begin_v"] == -8.015
    assert sweep["begin_field_oe"] <= 15905


def test_the_aux_out_limit_cuts_when_it_is_stricter():
    # 5 V x 996.3 Oe/V = 4981.5 Oe, below the 9741 Oe field limit.
    settings = RunSettings.model_validate(centred(6000.0))
    plans, errors, _ = plan_sweeps(settings, Limits(max_aux_voltage_v=5.0))
    assert errors == []
    assert plans[0].begin_v == -5.0
    assert plans[0].cut


def test_the_negative_end_is_cut_too(client):
    sweep = preview(client, start_stop(0.0, -12000.0))["sweeps"][0]
    assert sweep["end_v"] == 9.777  # inverted: negative field, positive volts
    assert sweep["end_field_oe"] == pytest.approx(-9.777 * 996.3)


def test_a_sweep_entirely_beyond_the_limit_is_refused(client):
    body = preview(client, start_stop(10000.0, 11000.0))
    assert any("9741 Oe" in e for e in body["limit_errors"])
    assert (
        client.post(
            "/api/runs", json=start_stop(10000.0, 11000.0, confirm_nonlinear=True)
        ).status_code
        == 422
    )


def test_a_resonance_guess_beyond_the_limit_only_warns(client):
    # 30 GHz in plane, g = 2, Meff = 140 emu/cc: Hres is about 9870 Oe.
    hres = estimate_resonance_field_oe(30.0, 2.0, 140.0, Orientation.IN_PLANE)
    assert hres is not None and hres > 9741
    body = preview(
        client, {**FAST, "frequencies_ghz": [30.0], "field_range_oe": 1000.0}
    )
    assert body["limit_errors"] == []
    assert any("30.0 GHz" in w and "cannot reach" in w for w in body["warnings"])


def test_a_cut_run_never_sets_more_than_the_limit(client):
    started = client.post("/api/runs", json=centred(10500.0, confirm_nonlinear=True))
    assert started.status_code == 201, started.text
    run_id = started.json()["run_id"]
    deadline = time.monotonic() + 30
    while (status := client.get(f"/api/runs/{run_id}").json())["state"] == "running":
        assert time.monotonic() < deadline
        time.sleep(0.02)
    assert status["state"] == "finished"
    volts = [p["aux_voltage_v"] for p in status["points"]]
    assert volts[0] == -9.777
    assert max(abs(v) for v in volts) <= 9.777


# ---------- start and stop fields ------------------------------------------


def test_start_stop_sweeps_from_start_to_stop_as_entered(client):
    up = preview(client, start_stop(1000.0, 3000.0, field_step_oe=100.0))["sweeps"][0]
    assert up["begin_field_oe"] == pytest.approx(1000.0, abs=1.0)
    assert up["end_field_oe"] == pytest.approx(3000.0, abs=1.0)
    # 100 Oe rounds to a 0.100 V step (99.6 Oe): 2.007 V is 20 whole steps
    # and a short last step onto 3000 Oe, so 22 points.
    assert up["points"] == 22
    assert up["resonance_field_oe"] == pytest.approx(HRES_10GHZ)  # for reference
    down = preview(client, start_stop(3000.0, 1000.0))["sweeps"][0]
    assert down["begin_field_oe"] > down["end_field_oe"]


def test_start_stop_uses_the_same_window_at_every_frequency(client):
    sweeps = preview(client, start_stop(500.0, 2500.0, frequencies_ghz=[5.0, 10.0]))[
        "sweeps"
    ]
    assert [round(s["begin_field_oe"]) for s in sweeps] == [500, 500]
    assert [round(s["end_field_oe"]) for s in sweeps] == [2500, 2500]


def test_start_stop_needs_different_fields_and_a_step_inside_them(client):
    assert (
        client.post("/api/preview", json=start_stop(1000.0, 1000.0)).status_code == 422
    )
    too_coarse = start_stop(1000.0, 1050.0, field_step_oe=100.0)
    assert client.post("/api/preview", json=too_coarse).status_code == 422


# ---------- frequency range ------------------------------------------------


def frequencies(client, **mode) -> list[float]:
    body = preview(client, {**FAST, "field_range_oe": 200.0, **mode})
    return [s["frequency_ghz"] for s in body["sweeps"]]


def test_a_frequency_range_includes_start_and_stop(client):
    mode = {"frequency_mode": "range", "frequency_start_ghz": 2.0}
    assert frequencies(
        client, **mode, frequency_stop_ghz=6.0, frequency_step_ghz=1.0
    ) == [2.0, 3.0, 4.0, 5.0, 6.0]
    # A step that does not divide the span ends with a shorter step onto stop.
    assert frequencies(
        client, **mode, frequency_stop_ghz=6.0, frequency_step_ghz=1.5
    ) == [2.0, 3.5, 5.0, 6.0]


def test_a_frequency_range_may_run_downward(client):
    assert frequencies(
        client,
        frequency_mode="range",
        frequency_start_ghz=6.0,
        frequency_stop_ghz=4.0,
        frequency_step_ghz=0.5,
    ) == [6.0, 5.5, 5.0, 4.5, 4.0]


def test_a_frequency_range_has_no_rounding_noise(client):
    got = frequencies(
        client,
        frequency_mode="range",
        frequency_start_ghz=8.0,
        frequency_stop_ghz=8.3,
        frequency_step_ghz=0.1,
    )
    assert got == [8.0, 8.1, 8.2, 8.3]


@pytest.mark.parametrize(
    "bad",
    [
        {
            "frequency_start_ghz": 1.0,
            "frequency_stop_ghz": 30.0,
            "frequency_step_ghz": 0.1,
        },
        {
            "frequency_start_ghz": 5.0,
            "frequency_stop_ghz": 5.0,
            "frequency_step_ghz": 1.0,
        },
        {
            "frequency_start_ghz": 5.0,
            "frequency_stop_ghz": 6.0,
            "frequency_step_ghz": 0.0,
        },
    ],
)
def test_bad_frequency_ranges_are_refused(client, bad):
    settings = {**FAST, "field_range_oe": 200.0, "frequency_mode": "range", **bad}
    assert client.post("/api/preview", json=settings).status_code == 422


def test_the_list_mode_still_works(client):
    assert frequencies(client, frequencies_ghz=[12.0, 9.0]) == [12.0, 9.0]
