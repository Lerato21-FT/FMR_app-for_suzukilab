"""The R&S VNA driver sends the same SCPI as the original VNA script."""

import pytest

from app.instruments.vna import RohdeSchwarzVna
from app.vna_models import VnaSweepSettings


class FakeResource:
    def __init__(self, replies=None):
        self.writes: list[str] = []
        self.queries: list[str] = []
        self.replies = dict(replies or {})

    def write(self, message):
        self.writes.append(message)

    def query(self, message):
        self.queries.append(message)
        return self.replies.get(message, "1")

    def close(self):
        pass


def test_configure_sets_sweep_power_and_s_parameter_without_turning_rf_on():
    resource = FakeResource()
    vna = RohdeSchwarzVna(resource)
    vna.configure(
        VnaSweepSettings(
            start_ghz=5.5,
            stop_ghz=15.0,
            points=80_000,
            if_bandwidth_hz=10_000,
            power_dbm=5.0,
            s_parameter="S21",
        )
    )
    assert resource.writes == [
        "SYST:DISPLAY:UPDATE ON",
        "SENS1:FREQ:STAR 5500000000",
        "SENS1:FREQ:STOP 15000000000",
        "SENS1:SWE:POIN 80000",
        "SENS1:BAND 10000",
        "SOUR1:POW 5.00",
        "CALC1:PAR:MOD 'Trc1', 'S21'",
        "INIT1:CONT OFF",
    ]
    assert "OUTP1 ON" not in resource.writes


def test_output_on_and_off():
    resource = FakeResource()
    vna = RohdeSchwarzVna(resource)
    vna.set_output(True)
    vna.set_output(False)
    assert resource.writes == ["OUTP1 ON", "OUTP1 OFF"]


def test_capture_triggers_one_sweep_and_pairs_real_and_imaginary_values():
    resource = FakeResource({"CALC1:DATA? SDAT": "1.0,2.0,-0.5,0.25\n"})
    vna = RohdeSchwarzVna(resource)
    assert vna.capture() == [1 + 2j, -0.5 + 0.25j]
    assert resource.queries == ["INIT1:IMM; *OPC?", "CALC1:DATA? SDAT"]


def test_capture_rejects_an_odd_number_of_values():
    vna = RohdeSchwarzVna(FakeResource({"CALC1:DATA? SDAT": "1.0,2.0,3.0"}))
    with pytest.raises(ValueError, match="pairs"):
        vna.capture()


def test_release_returns_the_vna_to_continuous_sweeping():
    resource = FakeResource()
    RohdeSchwarzVna(resource).release()
    assert resource.writes == ["INIT1:CONT ON"]
