"""Open the real instruments through PyVISA and NI-VISA."""

from app.config import AppConfig, ConfigError
from app.instruments.agilent83640b import Agilent83640B
from app.instruments.base import FieldLab, Lab, SerialSession, VisaSession, VnaLab
from app.instruments.lakeshore425 import (
    SERIAL_BAUD_RATE,
    SERIAL_DATA_BITS,
    LakeShore425,
)
from app.instruments.sr830 import SR830
from app.instruments.vna import RohdeSchwarzVna

_TIMEOUT_MS = 2000


def open_hardware_lab(config: AppConfig) -> Lab:
    """Open VISA sessions to the SR830, 83640B and Lake Shore 425.

    PyVISA is imported here so simulated mode never loads NI-VISA.

    Raises:
        pyvisa.Error: if an instrument cannot be opened.
    """
    import pyvisa

    manager = pyvisa.ResourceManager()
    opened: list[object] = []
    try:
        lockin = manager.open_resource(config.sr830_address)
        opened.append(lockin)
        rf = manager.open_resource(config.rf_source_address)
        opened.append(rf)
        meter = manager.open_resource(config.lakeshore_address)
        opened.append(meter)
        configure_lockin_session(lockin)
        configure_lockin_session(rf)  # same GPIB settings as the SR830
        configure_lakeshore_session(meter)
    except Exception:
        for resource in opened:
            resource.close()  # type: ignore[attr-defined]
        manager.close()
        raise

    def close() -> None:
        for resource in (lockin, rf, meter):
            resource.close()
        manager.close()

    return Lab(
        lockin=SR830(lockin),
        field_meter=LakeShore425(meter),
        rf_source=Agilent83640B(rf),
        magnet_aux_channel=config.magnet_aux_channel,
        close=close,
    )


def open_hardware_field_lab(config: AppConfig) -> FieldLab:
    """Open VISA sessions to the SR830 and the Lake Shore 425 only.

    Used by the field calibration, which needs neither the RF source nor the
    VNA. PyVISA is imported here so simulated mode never loads NI-VISA.

    Raises:
        pyvisa.Error: if an instrument cannot be opened.
    """
    import pyvisa

    manager = pyvisa.ResourceManager()
    opened: list[object] = []
    try:
        lockin = manager.open_resource(config.sr830_address)
        opened.append(lockin)
        meter = manager.open_resource(config.lakeshore_address)
        opened.append(meter)
        configure_lockin_session(lockin)
        configure_lakeshore_session(meter)
    except Exception:
        for resource in opened:
            resource.close()  # type: ignore[attr-defined]
        manager.close()
        raise

    def close() -> None:
        for resource in (lockin, meter):
            resource.close()
        manager.close()

    return FieldLab(
        lockin=SR830(lockin),
        field_meter=LakeShore425(meter),
        magnet_aux_channel=config.magnet_aux_channel,
        close=close,
    )


#: A full 80 000-point sweep at a low IF bandwidth can take minutes.
_VNA_TIMEOUT_MS = 200_000


def configure_lockin_session(resource: VisaSession) -> None:
    """Set the SR830 GPIB session's timeout and line terminations."""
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


def open_hardware_vna_lab(config: AppConfig) -> VnaLab:
    """Open VISA sessions to the SR830 (magnet), the Lake Shore 425 and the VNA.

    Raises:
        ConfigError: if ``FMR_VNA_ADDRESS`` is not set.
        pyvisa.Error: if an instrument cannot be opened.
    """
    if not config.vna_address:
        raise ConfigError("FMR_VNA_ADDRESS is not set in .env")
    import pyvisa

    manager = pyvisa.ResourceManager()
    opened: list[object] = []
    try:
        lockin = manager.open_resource(config.sr830_address)
        opened.append(lockin)
        meter = manager.open_resource(config.lakeshore_address)
        opened.append(meter)
        vna = manager.open_resource(config.vna_address)
        opened.append(vna)
        configure_lockin_session(lockin)
        configure_lakeshore_session(meter)
        configure_vna_session(vna)
    except Exception:
        for resource in opened:
            resource.close()  # type: ignore[attr-defined]
        manager.close()
        raise

    def close() -> None:
        for resource in (lockin, meter, vna):
            resource.close()
        manager.close()

    return VnaLab(
        lockin=SR830(lockin),
        vna=RohdeSchwarzVna(vna),
        field_meter=LakeShore425(meter),
        magnet_aux_channel=config.magnet_aux_channel,
        close=close,
    )
