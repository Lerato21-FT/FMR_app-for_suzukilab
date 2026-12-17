"""App configuration read from environment variables (loaded from ``.env``)."""

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from app.models import Limits, MagnetConfig, SupplyConfig
from app.vna_models import VnaLimits

#: Repository root: ``src/app/config.py`` -> two levels up from ``src``.
PROJECT_ROOT = Path(__file__).resolve().parents[2]

InstrumentMode = Literal["simulated", "hardware"]

#: Where the separate FMR analysis app is served (its `make up`).
DEFAULT_ANALYSIS_URL = "http://127.0.0.1:8765"
_LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost"})

#: Settings that were replaced; refused so an old limit is never silently ignored.
_REMOVED_SETTINGS = {
    "FMR_MAX_FIELD_OE": "set FMR_SINGLE_SUPPLY_MAX_FIELD_OE and "
    "FMR_DOUBLE_SUPPLY_MAX_FIELD_OE instead (see .env.example)",
    "FMR_VNA_MAX_AUX_VOLTAGE_V": "VNA runs use FMR_MAX_AUX_VOLTAGE_V "
    "(see .env.example)",
}


class ConfigError(ValueError):
    """Raised when an environment setting is missing or invalid."""


@dataclass(frozen=True)
class AppConfig:
    """Validated settings for one app process."""

    instrument_mode: InstrumentMode
    sr830_address: str
    rf_source_address: str
    lakeshore_address: str
    magnet_aux_channel: int
    data_dir: Path
    limits: Limits
    analysis_url: str = DEFAULT_ANALYSIS_URL
    #: VISA address of the VNA, e.g. ``TCPIP::<ip>::hislip0::INSTR``; empty
    #: until set in ``.env`` (needed only in hardware mode).
    vna_address: str = ""
    vna_limits: VnaLimits = field(default_factory=VnaLimits)
    #: Where the last run's settings are kept (``FMR_STATE_DIR``, inside the
    #: repository); ``None`` turns remembering off (tests, ``make verify``).
    state_dir: Path | None = None

    @classmethod
    def from_env(
        cls, env: Mapping[str, str] | None = None, root: Path = PROJECT_ROOT
    ) -> AppConfig:
        """Build the configuration from ``env`` (default: ``os.environ``).

        Raises:
            ConfigError: if a value is invalid or the data directory would be
                outside the repository.
        """
        env = os.environ if env is None else env
        mode = env.get("FMR_INSTRUMENTS", "simulated").strip().lower()
        if mode not in ("simulated", "hardware"):
            raise ConfigError("FMR_INSTRUMENTS must be 'simulated' or 'hardware'")
        channel = _int(env, "FMR_MAGNET_AUX_CHANNEL", 1)
        if channel not in (1, 2, 3, 4):
            raise ConfigError("FMR_MAGNET_AUX_CHANNEL must be 1, 2, 3 or 4")
        for old, new in _REMOVED_SETTINGS.items():
            if old in env:
                raise ConfigError(f"{old} is no longer used; {new}")
        try:
            magnet = MagnetConfig(
                single=SupplyConfig(
                    field_per_volt_oe=_float(env, "FMR_SINGLE_SUPPLY_OE_PER_V", 996.3),
                    max_field_oe=_float(env, "FMR_SINGLE_SUPPLY_MAX_FIELD_OE", 9741),
                ),
                double=SupplyConfig(
                    field_per_volt_oe=_float(env, "FMR_DOUBLE_SUPPLY_OE_PER_V", 1984.4),
                    max_field_oe=_float(env, "FMR_DOUBLE_SUPPLY_MAX_FIELD_OE", 15905),
                ),
                linear_field_limit_oe=_float(env, "FMR_LINEAR_FIELD_LIMIT_OE", 5000),
            )
            limits = Limits(
                max_aux_voltage_v=_float(env, "FMR_MAX_AUX_VOLTAGE_V", 10.0),
                magnet=magnet,
                max_rf_power_dbm=_float(env, "FMR_MAX_RF_POWER_DBM", 20),
                max_ramp_step_v=_float(env, "FMR_MAX_RAMP_STEP_V", 0.1),
                max_points_per_sweep=_int(env, "FMR_MAX_POINTS_PER_SWEEP", 20_000),
            )
            vna_limits = VnaLimits(
                max_aux_voltage_v=limits.max_aux_voltage_v,
                magnet=magnet,
                max_ramp_step_v=limits.max_ramp_step_v,
                max_power_dbm=_float(env, "FMR_VNA_MAX_POWER_DBM", 5.0),
                max_points=_int(env, "FMR_VNA_MAX_POINTS", 80_000),
                max_averages=_int(env, "FMR_VNA_MAX_AVERAGES", 1000),
            )
        except ValueError as exc:
            raise ConfigError(f"invalid safety limit: {exc}") from exc
        return cls(
            instrument_mode=mode,  # type: ignore[arg-type]
            sr830_address=env.get("FMR_SR830_ADDRESS", "GPIB0::8::INSTR"),
            rf_source_address=env.get("FMR_RF_SOURCE_ADDRESS", "GPIB0::19::INSTR"),
            lakeshore_address=env.get("FMR_LAKESHORE_ADDRESS", "ASRL3::INSTR"),
            magnet_aux_channel=channel,
            data_dir=resolve_data_dir(
                env.get("FMR_DATA_DIR", "").strip() or "data", root
            ),
            limits=limits,
            analysis_url=resolve_analysis_url(
                env.get("FMR_ANALYSIS_URL", "").strip() or DEFAULT_ANALYSIS_URL
            ),
            vna_address=env.get("FMR_VNA_ADDRESS", "").strip(),
            vna_limits=vna_limits,
            state_dir=resolve_state_dir(env.get("FMR_STATE_DIR", "").strip(), root),
        )


def resolve_data_dir(value: str, root: Path = PROJECT_ROOT) -> Path:
    """Return the base folder for measurement data (``FMR_DATA_DIR``).

    - An absolute path is the lab's chosen data folder, possibly outside the
      repository (approved in AGENTS.md, e.g. ``C:/Users/suzukilab/Desktop/data``).
      It must already exist: the app never creates a folder outside the
      repository on its own, so a typo cannot scatter data across the disk.
    - A relative path is resolved against ``root`` and must stay inside it.
      It is created when the first file is saved.

    Raises:
        ConfigError: if an absolute path does not exist or is not a folder,
            or a relative path leaves the repository.
    """
    given = Path(value)
    if given.is_absolute():
        path = given.resolve()
        if not path.exists():
            raise ConfigError(f"FMR_DATA_DIR {value} does not exist; create it first")
        if not path.is_dir():
            raise ConfigError(f"FMR_DATA_DIR {value} is not a folder")
        return path
    path = (root / given).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ConfigError("a relative FMR_DATA_DIR must stay inside the repository")
    return path


def resolve_state_dir(value: str, root: Path = PROJECT_ROOT) -> Path | None:
    """Return the folder for the last run's settings (``FMR_STATE_DIR``).

    Empty means off. The folder must be inside the repository, because the
    app writes nothing else outside it; it is created when first needed.

    Raises:
        ConfigError: if the folder would be outside the repository.
    """
    if not value:
        return None
    given = Path(value)
    path = (given if given.is_absolute() else root / given).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ConfigError("FMR_STATE_DIR must be a folder inside the repository")
    return path


def resolve_analysis_url(value: str) -> str:
    """Check that ``value`` is a plain local web address and return it.

    Only ``http``/``https`` on ``127.0.0.1`` or ``localhost`` are accepted,
    with an optional port and path, so the page never links off this computer.

    Raises:
        ConfigError: if the address is anything else.
    """
    problem = "FMR_ANALYSIS_URL must look like http://127.0.0.1:8765 (local only)"
    parts = urlsplit(value)
    try:
        port = parts.port  # raises ValueError when out of range
    except ValueError as exc:
        raise ConfigError(problem) from exc
    if (
        parts.scheme not in ("http", "https")
        or parts.hostname not in _LOCAL_HOSTS
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
        or (port is not None and port < 1)
    ):
        raise ConfigError(problem)
    return value


def _float(env: Mapping[str, str], name: str, default: float) -> float:
    raw = env.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number") from exc


def _int(env: Mapping[str, str], name: str, default: int) -> int:
    raw = env.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer") from exc
