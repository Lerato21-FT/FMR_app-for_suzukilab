"""Identify the real instruments without changing any output.

Run only through ``make hardware-check`` (lock-in mode: SR830, Lake Shore 425,
83640B) or ``make vna-check`` (VNA mode: SR830, Lake Shore 425 and VNA). Each opens VISA
sessions, sends ``*IDN?``, prints the replies and closes the sessions. Neither
sends a command that changes a field, RF or modulation output.
"""

import sys
from collections.abc import Callable

from app.config import AppConfig
from app.instruments.base import VisaResourceManager, VisaSession
from app.instruments.hardware import (
    configure_lakeshore_session,
    configure_lockin_session,
    configure_vna_session,
    open_hardware_lab,
)
from app.instruments.lakeshore425 import LakeShore425
from app.instruments.sr830 import SR830
from app.instruments.vna import RohdeSchwarzVna


def check_lockin_mode(config: AppConfig) -> int:
    """Print each lock-in-mode instrument's identity; non-zero on failure."""
    lab = open_hardware_lab(config)
    failures = 0
    try:
        for role, instrument, address in (
            ("SR830 lock-in", lab.lockin, config.sr830_address),
            ("Lake Shore 425", lab.field_meter, config.lakeshore_address),
            ("83640B RF source", lab.rf_source, config.rf_source_address),
        ):
            try:
                print(f"{role:18} {address:20} {instrument.identify()}")
            except Exception as exc:
                failures += 1
                print(f"{role:18} {address:20} FAILED: {type(exc).__name__}: {exc}")
    finally:
        lab.close()
    return 1 if failures else 0


def check_vna(
    config: AppConfig,
    manager: VisaResourceManager,
    out: Callable[[str], object] = print,
) -> int:
    """Identify the SR830, gaussmeter and VNA one at a time, as VNA mode opens them.

    Each instrument gets its own session, so a failure on one (for example
    the SR830 being off) is reported without hiding the other's result.
    The sessions use the same settings as :func:`open_hardware_vna_lab`.

    Args:
        config: app configuration; supplies the three VISA addresses.
        manager: a PyVISA ``ResourceManager`` (or a stand-in for tests).
        out: where each result line is written.

    Returns:
        0 if every instrument answered ``*IDN?``, otherwise 1.
    """
    out(f"VISA library: {getattr(manager, 'visalib', 'unknown')}")
    checks: list[
        tuple[str, str, Callable[[VisaSession], None], Callable[[VisaSession], str]]
    ] = [
        (
            "SR830 lock-in",
            config.sr830_address,
            configure_lockin_session,
            lambda resource: SR830(resource).identify(),
        ),
        (
            "Lake Shore 425",
            config.lakeshore_address,
            configure_lakeshore_session,
            lambda resource: LakeShore425(resource).identify(),
        ),
        (
            "VNA",
            config.vna_address,
            configure_vna_session,
            _describe_vna,
        ),
    ]
    failures = 0
    try:
        for role, address, configure, identify in checks:
            if not address:
                failures += 1
                out(f"{role:14} {'(not set)':40} FAILED: FMR_VNA_ADDRESS is empty")
                continue
            resource = None
            try:
                resource = manager.open_resource(address)
                configure(resource)
                out(f"{role:14} {address:40} {identify(resource)}")
            except Exception as exc:
                failures += 1
                out(f"{role:14} {address:40} FAILED: {type(exc).__name__}: {exc}")
            finally:
                if resource is not None:
                    resource.close()
    finally:
        manager.close()
    return 1 if failures else 0


#: The check must report, not hang, when the VNA is stuck.
_CHECK_TIMEOUT_MS = 10_000


def _describe_vna(resource: VisaSession) -> str:
    """Return the VNA's identity followed by its read-only channel-1 state.

    A VISA device clear comes first: it aborts an operation the VNA is stuck
    in (such as a triggered sweep that never completed) and empties its
    input and output buffers. It changes no RF, power or sweep setting.
    """
    resource.timeout = _CHECK_TIMEOUT_MS
    resource.clear()
    vna = RohdeSchwarzVna(resource)
    lines = [vna.identify()]
    lines += [f"    {query:18} {reply}" for query, reply in vna.diagnostics().items()]
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    """Run the lock-in-mode check, or the VNA check with the ``vna`` argument."""
    config = AppConfig.from_env()
    if argv[1:] == ["vna"]:
        import pyvisa

        return check_vna(config, pyvisa.ResourceManager())
    return check_lockin_mode(config)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
