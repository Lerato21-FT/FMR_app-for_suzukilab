"""Open the real instruments through PyVISA and NI-VISA.

The lock-in, VNA and calibration instrument sets all use the SR830 and the
Lake Shore 425. The Lake Shore is a serial (COM) port, which Windows may
refuse to open twice, so each VISA address is opened once per app process by
:class:`HardwareSessions` and every set reuses that connection. The pool owns
the connections: a set's ``close()`` leaves them open, and the app closes the
pool when it shuts down. Sharing is safe because the run guard lets only one
run (lock-in, VNA or calibration) use the instruments at a time, and the
SR830 and Lake Shore drivers keep no state of their own.
"""

import logging
import threading
from collections.abc import Callable
from typing import Any

from app.config import AppConfig, ConfigError
from app.instruments.agilent83640b import Agilent83640B
from app.instruments.base import (
    FieldLab,
    Lab,
    SerialSession,
    VisaResourceManager,
    VisaSession,
    VnaLab,
)
from app.instruments.lakeshore425 import (
    SERIAL_BAUD_RATE,
    SERIAL_DATA_BITS,
    LakeShore425,
)
from app.instruments.sr830 import SR830
from app.instruments.vna import RohdeSchwarzVna

logger = logging.getLogger(__name__)

_TIMEOUT_MS = 2000
#: A full 80 000-point sweep at a low IF bandwidth can take minutes.
_VNA_TIMEOUT_MS = 200_000


def _pyvisa_manager() -> VisaResourceManager:
    """Return a PyVISA resource manager (simulated mode never loads PyVISA)."""
    import pyvisa

    return pyvisa.ResourceManager()


class HardwareSessions:
    """Opens each VISA address once and hands the same session to every caller."""

    def __init__(
        self, manager_factory: Callable[[], VisaResourceManager] = _pyvisa_manager
    ) -> None:
        """Keep the factory; nothing is opened until a session is asked for."""
        self._manager_factory = manager_factory
        self._manager: VisaResourceManager | None = None
        self._sessions: dict[str, VisaSession] = {}
        self._lock = threading.Lock()

    def session(self, address: str, configure: Callable[[Any], None]) -> VisaSession:
        """Return the open session to ``address``, opening and configuring it once.

        Raises:
            Exception: whatever PyVISA raises when the instrument cannot be
                opened or configured; nothing is kept for that address then.
        """
        with self._lock:
            if address in self._sessions:
                return self._sessions[address]
            if self._manager is None:
                self._manager = self._manager_factory()
            resource = self._manager.open_resource(address)
            try:
                configure(resource)
            except Exception:
                resource.close()
                raise
            self._sessions[address] = resource
            return resource

    def close(self) -> None:
        """Close every session and the manager once; failures are logged."""
        with self._lock:
            sessions, self._sessions = list(self._sessions.items()), {}
            manager, self._manager = self._manager, None
        for address, resource in sessions:
            try:
                resource.close()
            except Exception:
                logger.exception("could not close the VISA session to %s", address)
        if manager is not None:
            try:
                manager.close()
            except Exception:
                logger.exception("could not close the VISA resource manager")


def _pool(
    sessions: HardwareSessions | None,
) -> tuple[HardwareSessions, Callable[[], None]]:
    """Return the pool to use and what the set's ``close()`` should do.

    With a shared pool the set leaves the connections open; without one (a
    one-off check such as ``make hardware-check``) the set owns a private
    pool and closes it.
    """
    if sessions is not None:
        return sessions, lambda: None
    private = HardwareSessions()
    return private, private.close


def open_hardware_lab(
    config: AppConfig, sessions: HardwareSessions | None = None
) -> Lab:
    """Return the lock-in set: SR830, 83640B and Lake Shore 425.

    Raises:
        pyvisa.Error: if an instrument cannot be opened.
    """
    pool, close = _pool(sessions)
    lockin = pool.session(config.sr830_address, configure_lockin_session)
    rf = pool.session(config.rf_source_address, configure_lockin_session)
    meter = pool.session(config.lakeshore_address, configure_lakeshore_session)
    return Lab(
        lockin=SR830(lockin),
        field_meter=LakeShore425(meter),
        rf_source=Agilent83640B(rf),
        magnet_aux_channel=config.magnet_aux_channel,
        close=close,
    )


def open_hardware_field_lab(
    config: AppConfig, sessions: HardwareSessions | None = None
) -> FieldLab:
    """Return the calibration set: the SR830 and the Lake Shore 425 only.

    Raises:
        pyvisa.Error: if an instrument cannot be opened.
    """
    pool, close = _pool(sessions)
    lockin = pool.session(config.sr830_address, configure_lockin_session)
    meter = pool.session(config.lakeshore_address, configure_lakeshore_session)
    return FieldLab(
        lockin=SR830(lockin),
        field_meter=LakeShore425(meter),
        magnet_aux_channel=config.magnet_aux_channel,
        close=close,
    )


def open_hardware_vna_lab(
    config: AppConfig, sessions: HardwareSessions | None = None
) -> VnaLab:
    """Return the VNA set: SR830 (magnet), Lake Shore 425 and the VNA.

    Raises:
        ConfigError: if ``FMR_VNA_ADDRESS`` is not set.
        pyvisa.Error: if an instrument cannot be opened.
    """
    if not config.vna_address:
        raise ConfigError("FMR_VNA_ADDRESS is not set in .env")
    pool, close = _pool(sessions)
    lockin = pool.session(config.sr830_address, configure_lockin_session)
    meter = pool.session(config.lakeshore_address, configure_lakeshore_session)
    vna = pool.session(config.vna_address, configure_vna_session)
    return VnaLab(
        lockin=SR830(lockin),
        vna=RohdeSchwarzVna(vna),
        field_meter=LakeShore425(meter),
        magnet_aux_channel=config.magnet_aux_channel,
        close=close,
    )


def configure_lockin_session(resource: VisaSession) -> None:
    """Set a GPIB session's timeout and line terminations (SR830, 83640B)."""
    resource.timeout = _TIMEOUT_MS
    resource.read_termination = "\n"
    resource.write_termination = "\n"


def configure_lakeshore_session(resource: SerialSession) -> None:
    """Set the Lake Shore 425 serial session: 57600 baud, 7 data bits, odd parity."""
    from pyvisa import constants

    resource.timeout = _TIMEOUT_MS
    resource.baud_rate = SERIAL_BAUD_RATE
    resource.data_bits = SERIAL_DATA_BITS
    resource.parity = constants.Parity.odd
    resource.stop_bits = constants.StopBits.one
    resource.read_termination = "\r\n"
    resource.write_termination = "\n"


def configure_vna_session(resource: VisaSession) -> None:
    """Set the VNA session's timeout and line terminations."""
    resource.timeout = _VNA_TIMEOUT_MS
    resource.read_termination = "\n"
    resource.write_termination = "\n"
