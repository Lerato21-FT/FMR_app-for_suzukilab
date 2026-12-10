"""Field calibration: centre and below passes, the linear fit, saving, the pages.

One Hall probe is moved between the sample position (centre) and its
measurement position below the sample, so a calibration is two passes over
the same Aux Out voltages, paired by voltage. The fit is
``field at the sample = scale x probe reading below + offset`` over the points
with |centre field| <= 5000 Oe. The simulated probe reads the true field at
the centre, and below it the reading that 1.544 x raw - 11.956 Oe maps back
to the true field, bending away from that line above 5000 Oe.
"""

import json
import time
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api import create_app
from app.calibration_models import FieldPass, FieldPassPoint
from app.config import AppConfig
from app.field_fit import fit_calibration, fit_line
from app.instruments.simulated import create_simulated_lab, simulated_field_lab

WEB = Path(__file__).resolve().parents[2] / "src" / "web"

FAST = {
    "field_step_oe": 500.0,
    "settle_wait_ms": 0,
    "saturate_wait_ms": 0,
    "ramp_wait_ms": 0,
    "ramp_step_v": 0.1,  # the largest step the limits allow
}


@pytest.fixture
def lab():
    return create_simulated_lab()


@pytest.fixture
def client(tmp_path, lab):
    config = replace(AppConfig.from_env({}), data_dir=tmp_path)
    app = create_app(
        config,
        lab_factory=lambda: lab.lab,
        calibration_lab_factory=lambda: simulated_field_lab(lab),
        sleep=lambda _s: None,
    )
    with TestClient(app) as test_client:
        yield test_client


def status_until(client, run_id, wanted, timeout_s=30):
    deadline = time.monotonic() + timeout_s
    while True:
        status = client.get(f"/api/calibration/runs/{run_id}").json()
        if status["state"] in wanted:
            return status
        assert status["state"] in ("measuring", "awaiting_probe"), status
        assert time.monotonic() < deadline, status
        time.sleep(0.02)


def calibrate(client, **settings):
    """Run a calibration to the end, pressing Continue at each probe move."""
    started = client.post("/api/calibration/runs", json={**FAST, **settings})
    assert started.status_code == 201, started.text
    run_id = started.json()["run_id"]
    while True:
        status = status_until(client, run_id, {"awaiting_probe", "finished", "failed"})
        if status["state"] != "awaiting_probe":
            return status
        assert (
            client.post(f"/api/calibration/runs/{run_id}/continue").status_code == 202
        )


def make_pass(position, centre_fields, below_of):
    points = [
        FieldPassPoint(
            aux_voltage_v=-h / 996.3,
            nominal_field_oe=h,
            probe_field_oe=below_of(h) if position == "below" else h,
        )
        for h in centre_fields
    ]
    return FieldPass(
        position=position,
        magnet_supply="single",
        aux_output_inverted=True,
        field_per_volt_oe=996.3,
        measured_at="2026-12-10T12:00:00+00:00",
        points=points,
        file_name=f"calibrations/{position}-single-test.json",
    )


# ---------- the fit --------------------------------------------------------


def test_fit_line_recovers_an_exact_line():
    fit = fit_line([0.0, 1.0, 2.0, 3.0], [1.0, 3.0, 5.0, 7.0])
    assert fit.slope == pytest.approx(2.0)
    assert fit.intercept == pytest.approx(1.0)
    assert fit.r_squared == pytest.approx(1.0)
    assert fit.points_used == 4


def test_fit_line_needs_two_distinct_x_values():
    with pytest.raises(ValueError):
        fit_line([1.0], [2.0])
    with pytest.raises(ValueError):
        fit_line([1.0, 1.0], [2.0, 3.0])


def test_calibration_fit_uses_only_fields_up_to_the_linear_limit():
    scale, offset = 1.6, -20.0

    def below_of(h):  # linear up to 5000 Oe, bending above
        raw = (h - offset) / scale
        return raw * (1.1 if abs(h) > 5000 else 1.0)

    fields = [-5000, -2500, 0, 2500, 5000, 7500, 9500]
    result = fit_calibration(
        make_pass("center", fields, below_of),
        make_pass("below", fields, below_of),
        linear_limit_oe=5000,
    )
    assert result.gaussmeter_scale == pytest.approx(scale)
    assert result.gaussmeter_offset_oe == pytest.approx(offset)
    assert result.points_used == 5
    assert [p.used_in_fit for p in result.points] == [True] * 5 + [False] * 2
    assert result.points[0].residual_oe == pytest.approx(0.0, abs=1e-6)
    assert result.points[-1].residual_oe != pytest.approx(0.0, abs=1.0)
    # The check of the magnet conversion: centre field per Aux Out volt.
    assert result.measured_field_per_volt_oe == pytest.approx(996.3)
    # The line to draw comes from the backend, across the fitted range.
    (x0, y0), (x1, y1) = result.fit_line_oe
    assert y0 == pytest.approx(scale * x0 + offset)
    assert y1 == pytest.approx(scale * x1 + offset)


def test_passes_with_different_voltages_cannot_be_paired():
    centre = make_pass("center", [0, 1000, 2000], lambda h: h)
    below = make_pass("below", [0, 1000, 3000], lambda h: h)
    with pytest.raises(ValueError, match="voltage"):
        fit_calibration(centre, below, linear_limit_oe=5000)


# ---------- the plan -------------------------------------------------------


def test_preview_runs_from_minus_5000_oe_to_the_supply_maximum(client):
    body = client.post(
        "/api/calibration/preview",
        json={"field_step_oe": 250, "center_source": "measure"},
    ).json()
    assert body["limit_errors"] == []
    volts = body["aux_voltages_v"]
    assert volts[0] == 5.019  # -5000 Oe, inverted: 5000 / 996.3 = 5.0186 V
    assert volts[-1] == -9.777  # 9741 Oe: 9.7772 V, rounded down to stay inside
    # -5000 to 9500 Oe in 250 Oe steps (59 fields), then 9741 Oe.
    assert len(volts) == 60
    assert body["fit_limit_oe"] == 5000


def test_preview_uses_the_double_supply(client):
    body = client.post(
        "/api/calibration/preview",
        json={
            "magnet_supply": "double",
            "field_step_oe": 1000,
            "center_source": "measure",
        },
    ).json()
    assert body["aux_voltages_v"][-1] == -8.015  # 15905 / 1984.4 = 8.0150 V


def test_a_stop_field_beyond_the_supply_maximum_is_refused(client):
    settings = {**FAST, "field_stop_oe": 12000.0, "center_source": "measure"}
    body = client.post("/api/calibration/preview", json=settings).json()
    assert any("9741 Oe" in e for e in body["limit_errors"])
    assert client.post("/api/calibration/runs", json=settings).status_code == 422


# ---------- running --------------------------------------------------------


def test_measuring_both_passes_recovers_the_probe_calibration(client, lab, tmp_path):
    status = calibrate(client, center_source="measure")
    assert status["state"] == "finished", status["error"]
    result = status["result"]
    assert result["magnet_supply"] == "single"
    assert result["gaussmeter_scale"] == pytest.approx(1.544, abs=0.002)
    assert result["gaussmeter_offset_oe"] == pytest.approx(-11.956, abs=0.5)
    assert result["r_squared"] > 0.9999
    # Both passes reached the centre and below positions, and every point
    # came back for the live plot.
    positions = {p["position"] for p in status["points"]}
    assert positions == {"center", "below"}
    # Saved: both passes (JSON and CSV) and the calibration, under the data folder.
    names = sorted(p.name for p in (tmp_path / "calibrations").iterdir())
    assert sum(n.startswith("center-single-") for n in names) == 2
    assert sum(n.startswith("below-single-") for n in names) == 2
    assert sum(n.startswith("calibration-single-") for n in names) == 1
    # Safe at the end: magnet at 0 V and the modulation off.
    assert lab.state.aux_v[0] == 0.0
    assert lab.state.rf_on is False


def test_a_saved_centre_pass_is_reused_so_only_the_below_pass_is_measured(client):
    first = calibrate(client, center_source="measure")["result"]
    started = client.post(
        "/api/calibration/runs", json={**FAST, "center_source": "load"}
    )
    assert started.status_code == 201
    run_id = started.json()["run_id"]
    waiting = status_until(client, run_id, {"awaiting_probe"})
    assert waiting["stage"] == "below"  # no centre pass to measure
    client.post(f"/api/calibration/runs/{run_id}/continue")
    second = status_until(client, run_id, {"finished", "failed"})
    assert second["state"] == "finished"
    assert second["result"]["center_file"] == first["center_file"]
    assert {p["position"] for p in second["points"]} == {"below"}
    latest = client.get("/api/calibration/latest", params={"supply": "single"}).json()
    assert latest["file_name"] == second["result"]["file_name"]


def test_calibrations_are_kept_per_supply(client):
    assert (
        client.get("/api/calibration/latest", params={"supply": "double"}).status_code
        == 404
    )
    calibrate(client, center_source="measure")
    assert (
        client.get("/api/calibration/latest", params={"supply": "double"}).status_code
        == 404
    )
    # A double-supply calibration cannot load a single-supply centre pass.
    response = client.post(
        "/api/calibration/runs",
        json={**FAST, "magnet_supply": "double", "center_source": "load"},
    )
    assert response.status_code == 422
    assert "double" in json.dumps(response.json())
    saved = client.get("/api/calibration/saved", params={"supply": "single"}).json()
    assert len(saved["calibrations"]) == 1
    assert len(saved["centers"]) == 1
    assert (
        client.get("/api/calibration/saved", params={"supply": "double"}).json()[
            "calibrations"
        ]
        == []
    )


def test_any_saved_calibration_can_be_read_back(client):
    result = calibrate(client, center_source="measure")["result"]
    name = result["file_name"].split("/")[-1]
    body = client.get(f"/api/calibration/saved/{name}").json()
    assert body["gaussmeter_scale"] == result["gaussmeter_scale"]
    assert client.get("/api/calibration/saved/..%2F..%2Fsecret.json").status_code in (
        404,
        422,
    )


def test_a_calibration_blocks_measurement_runs_and_stop_releases_it(client, lab):
    started = client.post(
        "/api/calibration/runs", json={**FAST, "center_source": "measure"}
    )
    run_id = started.json()["run_id"]
    status_until(client, run_id, {"awaiting_probe"})
    lockin = {
        "frequencies_ghz": [10.0],
        "field_range_oe": 200.0,
        "field_step_oe": 5.0,
        "step_wait_ms": 1,
        "lockin": {"time_constant_index": 0},
    }
    assert client.post("/api/runs", json=lockin).status_code == 409
    assert client.post(f"/api/calibration/runs/{run_id}/stop").status_code == 202
    assert status_until(client, run_id, {"stopped"})["state"] == "stopped"
    assert lab.state.aux_v[0] == 0.0
    assert client.post("/api/runs", json=lockin).status_code == 201


# ---------- pages ----------------------------------------------------------


def test_the_calibration_page_has_every_element_its_script_uses():
    import re

    html = (WEB / "calibration.html").read_text(encoding="utf-8")
    js = (WEB / "calibration.js").read_text(encoding="utf-8")
    ids = set(re.findall(r'id="([^"]+)"', html))
    used = set(re.findall(r'getElementById\("([^"]+)"\)', js))
    used |= set(re.findall(r'Plotly\.react\("([^"]+)"', js))
    assert used and used <= ids, sorted(used - ids)


@pytest.mark.parametrize("page", ["index.html", "vna.html"])
def test_both_pages_open_the_calibration_and_pick_one(page):
    html = (WEB / page).read_text(encoding="utf-8")
    for element in ('id="open-calibration"', 'id="cal-source"', 'id="cal-info"'):
        assert element in html
    assert 'src="gaussmeter-calibration.js"' in html
    picker = (WEB / "gaussmeter-calibration.js").read_text(encoding="utf-8")
    assert "/api/calibration/saved" in picker
    assert "calibration.html" in picker
