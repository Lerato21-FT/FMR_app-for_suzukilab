"""Lock-in settings that match the LabVIEW VI, as defaults the user can change.

The VI (``Suzuki_FMR_v06M.vi``) used the NI SR830 driver with its defaults:
Auto Reserve, auto-phase on, sync filter off, 12 dB/oct. It never set the
input itself; its Initialize reset the SR830, which leaves input A, AC
coupling, float ground and no line filters. The app sets each of these
explicitly on every run, never with ``*RST`` (that zeroes Aux Out and would
step the field).
"""

from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api import create_app
from app.config import AppConfig
from app.instruments.simulated import create_simulated_lab
from app.instruments.sr830 import SR830
from app.models import LockInSettings


class FakeResource:
    """Records writes; answers queries from ``replies`` (lists are consumed)."""

    def __init__(self, replies=None):
        self.writes = []
        self.replies = replies or {}

    def write(self, message):
        self.writes.append(message)

    def query(self, message):
        self.writes.append(message)
        reply = self.replies[message]
        return reply.pop(0) if isinstance(reply, list) else reply

    def close(self):
        pass


def no_sleep(_seconds):
    pass


# ---------- defaults and validation ----------------------------------------


def test_defaults_match_the_labview_vi():
    s = LockInSettings()
    assert s.reserve == "auto"
    assert s.input_source == "A"
    assert s.input_coupling == "AC"
    assert s.input_ground == "float"
    assert s.line_filter == "none"
    assert s.auto_phase is True


@pytest.mark.parametrize(
    "field, value",
    [
        ("reserve", "maximum"),
        ("input_source", "B"),
        ("input_coupling", "RF"),
        ("input_ground", "earth"),
        ("line_filter", "3x"),
    ],
)
def test_unknown_values_are_refused(field, value):
    with pytest.raises(ValidationError):
        LockInSettings(**{field: value})


# ---------- what the driver sends ------------------------------------------


def test_configure_sets_the_vi_input_and_filters_without_reset():
    resource = FakeResource()
    SR830(resource, sleep=no_sleep).configure(LockInSettings())
    w = resource.writes
    assert "*RST" not in w
    for command in ("ISRC 0", "ICPL 0", "IGND 0", "ILIN 0", "SYNC 0", "OFSL 1"):
        assert command in w, command
    # Auto Reserve is run later, with the modulation on; no fixed RMOD here.
    assert not any(c.startswith("RMOD") for c in w)


@pytest.mark.parametrize(
    "settings, expected",
    [
        ({"reserve": "high_reserve"}, "RMOD 0"),
        ({"reserve": "normal"}, "RMOD 1"),
        ({"reserve": "low_noise"}, "RMOD 2"),
        ({"input_source": "A-B"}, "ISRC 1"),
        ({"input_coupling": "DC"}, "ICPL 1"),
        ({"input_ground": "ground"}, "IGND 1"),
        ({"line_filter": "line"}, "ILIN 1"),
        ({"line_filter": "line_2x"}, "ILIN 2"),
        ({"line_filter": "both"}, "ILIN 3"),
    ],
)
def test_configure_sends_the_chosen_option(settings, expected):
    resource = FakeResource()
    SR830(resource, sleep=no_sleep).configure(LockInSettings(**settings))
    assert expected in resource.writes


def test_auto_reserve_and_auto_phase_wait_until_the_sr830_is_done():
    # *STB? 1 is the "no command in progress" bit: 0 while busy, 1 when done.
    resource = FakeResource({"*STB? 1": ["0", "0", "1", "0", "1"]})
    lockin = SR830(resource, sleep=no_sleep)
    lockin.auto_reserve()
    lockin.auto_phase()
    assert resource.writes == [
        "ARSV", "*STB? 1", "*STB? 1", "*STB? 1",
        "APHS", "*STB? 1", "*STB? 1",
    ]  # fmt: skip


def test_an_auto_function_that_never_finishes_raises():
    resource = FakeResource({"*STB? 1": "0"})
    clock = iter(range(0, 10_000, 1))
    lockin = SR830(resource, sleep=no_sleep, clock=lambda: float(next(clock)))
    with pytest.raises(TimeoutError, match="APHS"):
        lockin.auto_phase()


# ---------- in a run -------------------------------------------------------

FAST = {
    "frequencies_ghz": [9.0, 10.0],
    "field_range_oe": 200.0,
    "field_step_oe": 50.0,
    "step_wait_ms": 1,
    "ramp_wait_ms": 0,
    "saturate_wait_ms": 0,
    "zero_wait_ms": 0,
}


def run_and_log(tmp_path, lockin: dict) -> list[str]:
    config = replace(AppConfig.from_env({}), data_dir=tmp_path)
    sim = create_simulated_lab()
    app = create_app(config, lab_factory=lambda: sim.lab, sleep=no_sleep)
    settings = {**FAST, "lockin": {"time_constant_index": 0, **lockin}}
    with TestClient(app) as client:
        started = client.post("/api/runs", json=settings)
        assert started.status_code == 201, started.text
        run_id = started.json()["run_id"]
        app.state.runner.wait(run_id, timeout_s=30)
        assert client.get(f"/api/runs/{run_id}").json()["state"] == "finished"
    return sim.state.command_log


def test_auto_reserve_then_auto_phase_once_per_run_with_modulation_and_rf_on(
    tmp_path,
):
    log = run_and_log(tmp_path, {})
    assert log.count("ARSV") == 1  # two frequencies, but once per run
    assert log.count("APHS") == 1
    arsv, aphs = log.index("ARSV"), log.index("APHS")
    modulation_on = next(
        i for i, c in enumerate(log) if c.startswith("SLVL") and c != "SLVL 0.004"
    )
    assert modulation_on < arsv < aphs < log.index("SNAP")
    assert log.index("RF on") < arsv


def test_fixed_reserve_and_no_auto_phase_skip_both(tmp_path):
    log = run_and_log(tmp_path, {"reserve": "low_noise", "auto_phase": False})
    assert "ARSV" not in log
    assert "APHS" not in log
