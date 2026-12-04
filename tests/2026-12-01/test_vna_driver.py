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


SWEEP = VnaSweepSettings(
    start_ghz=5.5,
    stop_ghz=15.0,
    points=80_000,
    if_bandwidth_hz=10_000,
    power_dbm=5.0,
    s_parameters=["S21"],  # one S-parameter; was s_parameter="S21" until 2026-12-04
)

SWEEP_WRITES = [
    "SYST:DISPLAY:UPDATE ON",
    "SENS1:FREQ:STAR 5500000000",
    "SENS1:FREQ:STOP 15000000000",
    "SENS1:SWE:POIN 80000",
    "SENS1:BAND 10000",
    "SOUR1:POW 5.00",
]


def test_configure_reassigns_an_existing_trace_without_turning_rf_on():
    """ZNB: an existing Trc1 gets its S-parameter with CALC:PAR:MEAS.

    CALC:PAR:MOD is not a ZNB command; the lab's ZNB answered it with
    error -158 "String data not allowed".
    """
    resource = FakeResource({"CALC1:PAR:CAT?": "'Trc1,S11,Trc2,S22'\n"})
    RohdeSchwarzVna(resource).configure(SWEEP)
    assert resource.queries == ["CALC1:PAR:CAT?"]
    assert resource.writes == [
        *SWEEP_WRITES,
        "CALC1:PAR:MEAS 'Trc1', 'S21'",
        # Since 2026-12-04 an unused app trace is deleted: Trc2 = S22 would
        # otherwise add a reverse sweep to every capture.
        "CALC1:PAR:DEL 'Trc2'",
        "SENS1:AVER:COUN 1",
        "SENS1:AVER OFF",
        "SENS1:SWE:COUN 1",
        "TRIG1:SEQ:SOUR IMM",
        "INIT1:CONT OFF",
    ]
    assert "OUTP1 ON" not in resource.writes


def test_configure_creates_and_displays_the_trace_when_it_is_missing():
    """Without Trc1 (e.g. deleted on the front panel), SDEF creates it."""
    resource = FakeResource({"CALC1:PAR:CAT?": "'Trc12,S21'\n"})
    RohdeSchwarzVna(resource).configure(SWEEP)
    assert resource.writes == [
        *SWEEP_WRITES,
        "CALC1:PAR:SDEF 'Trc1', 'S21'",
        "DISP:WIND1:TRAC1:FEED 'Trc1'",
        "SENS1:AVER:COUN 1",
        "SENS1:AVER OFF",
        "SENS1:SWE:COUN 1",
        "TRIG1:SEQ:SOUR IMM",
        "INIT1:CONT OFF",
    ]


def test_configure_creates_the_trace_when_the_catalog_is_empty():
    resource = FakeResource({"CALC1:PAR:CAT?": "''\n"})
    RohdeSchwarzVna(resource).configure(SWEEP)
    assert "CALC1:PAR:SDEF 'Trc1', 'S21'" in resource.writes


def test_output_on_and_off():
    resource = FakeResource()
    vna = RohdeSchwarzVna(resource)
    vna.set_output(True)
    vna.set_output(False)
    assert resource.writes == ["OUTP1 ON", "OUTP1 OFF"]


def test_capture_triggers_one_sweep_and_pairs_real_and_imaginary_values():
    # Read by trace name since 2026-12-04 (was CALC1:DATA? SDAT, one trace).
    resource = FakeResource(
        {
            "CALC1:PAR:CAT?": "'Trc1,S21'",
            "CALC1:DATA:TRAC? 'Trc1', SDAT": "1.0,2.0,-0.5,0.25\n",
        }
    )
    vna = RohdeSchwarzVna(resource)
    vna.configure(SWEEP)
    resource.queries.clear()
    assert vna.capture() == {"S21": [1 + 2j, -0.5 + 0.25j]}
    assert resource.queries == ["INIT1:IMM; *OPC?", "CALC1:DATA:TRAC? 'Trc1', SDAT"]


def test_capture_rejects_an_odd_number_of_values():
    resource = FakeResource(
        {"CALC1:PAR:CAT?": "'Trc1,S21'", "CALC1:DATA:TRAC? 'Trc1', SDAT": "1.0,2.0,3.0"}
    )
    vna = RohdeSchwarzVna(resource)
    vna.configure(SWEEP)
    with pytest.raises(ValueError, match="pairs"):
        vna.capture()


def test_capture_before_configure_is_refused():
    with pytest.raises(RuntimeError, match="configure"):
        RohdeSchwarzVna(FakeResource()).capture()


def test_stop_sweeping_leaves_continuous_sweeping_off():
    # Was release() -> INIT1:CONT ON until 2026-12-03 (now idle after a run).
    resource = FakeResource()
    RohdeSchwarzVna(resource).stop_sweeping()
    assert resource.writes == ["INIT1:CONT OFF"]
