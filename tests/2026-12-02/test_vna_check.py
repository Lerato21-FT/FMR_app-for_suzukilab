"""`make vna-check` identifies the SR830, Lake Shore 425 and VNA independently.

A failure on one instrument must not hide the result for the other, and the
check may send only queries: ``*IDN?`` first, then read-only state queries.
"""

from app.config import AppConfig
from app.hardware_check import check_vna


class FakeResource:
    def __init__(self, reply: str) -> None:
        self.reply = reply
        self.writes: list[str] = []
        self.queries: list[str] = []
        self.closed = False
        self.timeout = None
        self.read_termination = None
        self.write_termination = None

    def write(self, message: str) -> None:
        self.writes.append(message)

    def query(self, message: str) -> str:
        self.queries.append(message)
        return self.reply

    def close(self) -> None:
        self.closed = True

    def clear(self) -> None:
        self.cleared = True


class FakeManager:
    """Opens fake resources; addresses in ``broken`` raise like NI-VISA does."""

    def __init__(self, replies: dict[str, str], broken: dict[str, str]) -> None:
        self.replies = replies
        self.broken = broken
        self.opened: dict[str, FakeResource] = {}
        self.closed = False

    def open_resource(self, address: str) -> FakeResource:
        if address in self.broken:
            raise OSError(self.broken[address])
        resource = FakeResource(self.replies[address])
        self.opened[address] = resource
        return resource

    def close(self) -> None:
        self.closed = True


LOCKIN = "GPIB0::8::INSTR"
LAKESHORE = "ASRL3::INSTR"
VNA = "TCPIP0::10.0.0.5::inst0::INSTR"
CONFIG = AppConfig.from_env(
    {
        "FMR_INSTRUMENTS": "hardware",
        "FMR_SR830_ADDRESS": LOCKIN,
        "FMR_LAKESHORE_ADDRESS": LAKESHORE,
        "FMR_VNA_ADDRESS": VNA,
    }
)


def run(manager: FakeManager) -> tuple[int, str]:
    lines: list[str] = []
    code = check_vna(CONFIG, manager, out=lines.append)
    return code, "\n".join(lines)


def test_vna_is_identified_even_when_the_lockin_fails() -> None:
    manager = FakeManager(
        replies={VNA: "Rohde-Schwarz,ZNB20-2Port,1311601062102345,3.45\n"},
        broken={LOCKIN: "VI_ERROR_RSRC_NFOUND (-1073807343)"},
    )
    code, output = run(manager)

    assert code == 1
    lockin_line = next(line for line in output.splitlines() if LOCKIN in line)
    vna_line = next(line for line in output.splitlines() if VNA in line)
    assert "FAILED" in lockin_line and "VI_ERROR_RSRC_NFOUND" in lockin_line
    assert "FAILED" not in vna_line and "ZNB20" in vna_line


def test_all_ok_sends_only_idn_and_closes_everything() -> None:
    manager = FakeManager(
        replies={
            LOCKIN: "Stanford_Research_Systems,SR830,s/n1,ver1.07\n",
            LAKESHORE: "LSCI,MODEL425,LSA1234,1.0\r\n",
            VNA: "Rohde-Schwarz,ZNB20-2Port,1,3.45\n",
        },
        broken={},
    )
    code, output = run(manager)

    assert code == 0
    assert "SR830" in output and "ZNB20" in output and "MODEL425" in output
    for resource in manager.opened.values():
        assert resource.queries[0] == "*IDN?"
        assert all(query.endswith("?") for query in resource.queries)
        assert resource.writes == []
        assert resource.closed
    assert manager.closed
    vna = manager.opened[VNA]
    assert vna.read_termination == "\n" and vna.write_termination == "\n"


def test_missing_vna_address_is_reported_without_opening_it() -> None:
    config = AppConfig.from_env(
        {"FMR_INSTRUMENTS": "hardware", "FMR_SR830_ADDRESS": LOCKIN}
    )
    manager = FakeManager(replies={LOCKIN: "SR830\n"}, broken={})
    lines: list[str] = []

    code = check_vna(config, manager, out=lines.append)

    assert code == 1
    assert "FMR_VNA_ADDRESS" in "\n".join(lines)
    assert list(manager.opened) == [LOCKIN]
