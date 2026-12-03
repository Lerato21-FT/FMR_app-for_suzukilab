"""After every run the VNA is idle: RF off and continuous sweeping off.

Asked 2026-12-03: with ``INIT1:CONT ON`` after a run, the ZNB kept arming and
sweeping (RF off, receivers reading noise). The shutdown now leaves
``INIT1:CONT OFF`` instead. The trigger source stays free run (``IMM``, set
by ``configure`` at the start of every run), so the next run's
``INIT1:IMM; *OPC?`` starts at once and cannot hang as it did on MAN.
"""

import pytest

from app.instruments.simulated_vna import create_simulated_vna_lab
from app.instruments.vna import RohdeSchwarzVna
from app.models import RunState
from app.run_guard import RunGuard
from app.vna_measurement import VnaRunner
from app.vna_models import VnaLimits, VnaRunSettings
from app.vna_storage import VnaTraceStore


class FakeResource:
    def __init__(self) -> None:
        self.writes: list[str] = []

    def write(self, message: str) -> None:
        self.writes.append(message)


SETTINGS = VnaRunSettings(
    sweep={"start_ghz": 4.0, "stop_ghz": 8.0, "points": 801},
    field_start_oe=700.0,
    field_stop_oe=900.0,
    field_step_oe=100.0,
    background_wait_ms=0,
    settle_wait_ms=0,
    ramp_wait_ms=0,
)


def run_with(sim, tmp_path):
    runner = VnaRunner(
        lambda: sim.lab,
        VnaTraceStore(tmp_path),
        VnaLimits(),
        RunGuard(),
        lambda _s: None,
    )
    return runner.wait(runner.start(SETTINGS).run_id, timeout_s=30)


def test_stop_sweeping_turns_continuous_sweeping_off():
    resource = FakeResource()
    RohdeSchwarzVna(resource).stop_sweeping()
    assert resource.writes == ["INIT1:CONT OFF"]


@pytest.mark.parametrize(
    ("setup", "expected"),
    [
        (lambda state: None, RunState.FINISHED),
        (lambda state: setattr(state, "fail_on_capture", 2), RunState.FAILED),
        (lambda state: setattr(state, "stuck_on_capture", 1), RunState.FAILED),
    ],
    ids=["finished", "failed", "stuck"],
)
def test_the_vna_is_left_idle_however_the_run_ends(tmp_path, setup, expected):
    sim = create_simulated_vna_lab()
    setup(sim.state)

    status = run_with(sim, tmp_path)

    assert status.state is expected
    assert status.shutdown_errors == []
    assert sim.state.rf_on is False
    assert sim.state.continuous is False
    commands = sim.state.commands
    # Stopped after RF is confirmed off, and nothing re-arms it afterwards.
    assert commands.index("output check") < commands.index("stop sweeping")
    assert "release" not in commands
