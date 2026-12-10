"""Each instrument is opened once per app and shared by every instrument set.

The lock-in, VNA and calibration sets all use the SR830 and the Lake Shore.
The Lake Shore is a serial port, which Windows may refuse to open twice, so
the app opens each VISA address once (``HardwareSessions``) and every set
reuses that connection. A stand-in resource manager counts opens and closes;
no VISA session is ever opened.
"""

from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from app.api import create_app
from app.config import AppConfig
from app.instruments.hardware import (
    HardwareSessions,
    open_hardware_field_lab,
    open_hardware_lab,
    open_hardware_vna_lab,
)

VNA = "TCPIP0::10.0.0.2::hislip0::INSTR"


class FakeResource:
    """A VISA session that answers *IDN? and counts closes."""

    def __init__(self, address: str) -> None:
        self.address = address
        self.timeout = None
        self.read_termination = None
        self.write_termination = None
        self.baud_rate = None
        self.data_bits = None
        self.parity = None
        self.stop_bits = None
        self.closed = 0

    def write(self, message: str) -> None:
        pass

    def query(self, message: str) -> str:
        return f"FAKE,{self.address}"

    def clear(self) -> None:
        pass

    def close(self) -> None:
        self.closed += 1


class FakeManager:
    """Counts how often each address is opened; can refuse one address."""

    def __init__(self, refuse: str | None = None) -> None:
        self.refuse = refuse
        self.opened: list[str] = []
        self.resources: dict[str, FakeResource] = {}
        self.closed = 0

    def open_resource(self, address: str) -> FakeResource:
        self.opened.append(address)
        if address == self.refuse:
            raise OSError(f"{address} is switched off")
        resource = FakeResource(address)
        self.resources[address] = resource
        return resource

    def close(self) -> None:
        self.closed += 1


@pytest.fixture
def config():
    return AppConfig.from_env({"FMR_VNA_ADDRESS": VNA})


def test_every_set_reuses_the_open_sr830_and_lake_shore(config):
    manager = FakeManager()
    sessions = HardwareSessions(lambda: manager)
    lockin_lab = open_hardware_lab(config, sessions)
    vna_lab = open_hardware_vna_lab(config, sessions)
    field_lab = open_hardware_field_lab(config, sessions)
    assert manager.opened.count(config.sr830_address) == 1
    assert manager.opened.count(config.lakeshore_address) == 1
    assert manager.opened.count(config.rf_source_address) == 1
    assert manager.opened.count(VNA) == 1
    # All three talk to the same Lake Shore connection.
    for lab in (lockin_lab, vna_lab, field_lab):
        assert lab.field_meter.identify() == f"FAKE,{config.lakeshore_address}"
        assert lab.lockin.identify() == f"FAKE,{config.sr830_address}"


def test_closing_a_set_leaves_the_shared_connections_open(config):
    manager = FakeManager()
    sessions = HardwareSessions(lambda: manager)
    open_hardware_lab(config, sessions)
    open_hardware_field_lab(config, sessions).close()  # a calibration ends
    assert all(r.closed == 0 for r in manager.resources.values())
    assert manager.closed == 0


def test_closing_the_pool_closes_each_connection_once(config):
    manager = FakeManager()
    sessions = HardwareSessions(lambda: manager)
    open_hardware_lab(config, sessions)
    open_hardware_vna_lab(config, sessions)
    sessions.close()
    sessions.close()  # a second close does nothing
    assert [r.closed for r in manager.resources.values()] == [1] * 4
    assert manager.closed == 1


def test_a_failed_open_keeps_the_connections_already_made(config):
    manager = FakeManager(refuse=config.rf_source_address)
    sessions = HardwareSessions(lambda: manager)
    with pytest.raises(OSError):
        open_hardware_lab(config, sessions)  # the RF source is off
    field_lab = open_hardware_field_lab(config, sessions)  # the calibration still works
    assert field_lab.field_meter.identify() == f"FAKE,{config.lakeshore_address}"
    assert manager.opened.count(config.sr830_address) == 1
    assert manager.opened.count(config.lakeshore_address) == 1


def test_the_app_shares_one_pool_and_closes_it_on_shutdown(config, tmp_path):
    manager = FakeManager()
    hardware = replace(config, instrument_mode="hardware", data_dir=tmp_path)
    app = create_app(hardware, hardware_sessions=HardwareSessions(lambda: manager))
    with TestClient(app) as client:
        assert client.get("/api/instruments").status_code == 200  # lock-in set
        assert client.get("/api/vna/instruments").status_code == 200  # VNA set
        assert manager.opened.count(config.sr830_address) == 1
        assert manager.opened.count(config.lakeshore_address) == 1
        assert all(r.closed == 0 for r in manager.resources.values())
    assert all(r.closed == 1 for r in manager.resources.values())
    assert manager.closed == 1
