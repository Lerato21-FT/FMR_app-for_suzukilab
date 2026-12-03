"""The VNA sets its own trigger, and its RF output is off after every error.

On 2026-12-02 the lab's ZNB43 had its trigger source on MAN, so the run's
``INIT1:IMM; *OPC?`` timed out. While it waited, the VNA silently dropped the
shutdown's ``OUTP1 OFF`` and the RF stayed on. These tests pin both fixes:
the driver sets the trigger to free run, and the shutdown aborts the stuck
operation, turns RF off, and reads the output back.
"""

from app.instruments.simulated_vna import create_simulated_vna_lab
from app.instruments.vna import RohdeSchwarzVna
from app.models import RunState
from app.run_guard import RunGuard
from app.vna_measurement import VnaRunner
from app.vna_models import VnaLimits, VnaRunSettings, VnaSweepSettings
from app.vna_storage import VnaTraceStore


class FakeResource:
    def __init__(self, replies: dict[str, str] | None = None) -> None:
        self.writes: list[str] = []
        self.queries: list[str] = []
        self.replies = dict(replies or {})
        self.clears = 0

    def write(self, message: str) -> None:
        self.writes.append(message)

    def query(self, message: str) -> str:
        self.queries.append(message)
        return self.replies.get(message, "1")

    def clear(self) -> None:
        self.clears += 1

    def close(self) -> None:
        pass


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


# Driver ------------------------------------------------------------------


def test_configure_sets_free_run_trigger_before_single_sweep_mode():
    resource = FakeResource({"CALC1:PAR:CAT?": "'Trc1,S21'\n"})
    RohdeSchwarzVna(resource).configure(VnaSweepSettings())
    assert "TRIG1:SEQ:SOUR IMM" in resource.writes
    trigger = resource.writes.index("TRIG1:SEQ:SOUR IMM")
    assert trigger < resource.writes.index("INIT1:CONT OFF")


def test_abort_sends_a_device_clear_and_no_command():
    resource = FakeResource()
    RohdeSchwarzVna(resource).abort()
    assert resource.clears == 1
    assert resource.writes == []


def test_output_enabled_reads_the_port_1_output_state():
    on = FakeResource({"OUTP1?": "1\n"})
    off = FakeResource({"OUTP1?": "0\n"})
    assert RohdeSchwarzVna(on).output_enabled() is True
    assert RohdeSchwarzVna(off).output_enabled() is False


# Run engine --------------------------------------------------------------


def test_rf_is_off_after_a_capture_timeout_that_leaves_the_vna_stuck(tmp_path):
    sim = create_simulated_vna_lab()
    sim.state.stuck_on_capture = 1  # the background sweep never completes

    status = run_with(sim, tmp_path)

    assert status.state is RunState.FAILED
    assert "timeout" in status.error.lower()
    assert status.shutdown_errors == []
    assert sim.state.rf_on is False
    assert sim.state.continuous is False  # idle after a run (2026-12-03)
    assert sim.state.aux_v[0] == 0.0
    commands = sim.state.commands
    assert commands.index("abort") < commands.index("output False")


def test_rf_that_will_not_turn_off_is_reported_as_a_shutdown_error(tmp_path):
    sim = create_simulated_vna_lab()
    sim.state.ignores_output_off = True

    status = run_with(sim, tmp_path)

    assert status.state is RunState.FAILED
    assert any("still on" in error for error in status.shutdown_errors)
    assert sim.state.aux_v[0] == 0.0  # the field still ramps down


def test_a_normal_run_checks_the_output_and_reports_nothing(tmp_path):
    sim = create_simulated_vna_lab()
    status = run_with(sim, tmp_path)
    assert status.state is RunState.FINISHED
    assert status.shutdown_errors == []
    assert "output check" in sim.state.commands
