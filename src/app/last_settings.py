"""Remember the settings of the last run that started, one file per page.

The lock-in page, the VNA page and the field calibration window each start
from the settings of their last run, so a restart does not lose g, Meff, the
gaussmeter scale and offset, the frequencies and so on. The files are kept in
``FMR_STATE_DIR/<instrument mode>/`` (``make run`` sets ``.state``, inside the
repository), so simulated runs never replace the settings of real ones.

A file is validated again when loaded; one that no longer fits the settings
model falls back to the built-in defaults with a note for the page. The
magnet supply's Oe/V is never remembered: it always comes from ``.env``.
"""

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ValidationError

from app.calibration_models import FieldCalibrationSettings
from app.models import MagnetConfig, RunSettings
from app.vna_models import VnaRunSettings

logger = logging.getLogger(__name__)

SettingsKind = Literal["lockin", "vna", "calibration"]
_LABELS: dict[SettingsKind, str] = {
    "lockin": "lock-in",
    "vna": "VNA",
    "calibration": "field calibration",
}

type RememberedSettings = RunSettings | VnaRunSettings | FieldCalibrationSettings


@dataclass(frozen=True)
class LoadedSettings[S: BaseModel]:
    """Settings for a page, where they came from, and any note to show."""

    settings: S
    source: Literal["last_run", "defaults"]
    note: str = ""


class LastSettingsStore:
    """Load and save the last run's settings under one folder (or not at all)."""

    def __init__(self, folder: Path | None, magnet: MagnetConfig) -> None:
        """Keep files in ``folder``; ``None`` turns remembering off."""
        self._folder = folder
        self._magnet = magnet

    def path(self, kind: SettingsKind) -> Path | None:
        """Return the file for ``kind``, or ``None`` when remembering is off."""
        return None if self._folder is None else self._folder / f"last-{kind}.json"

    def load[S: BaseModel](
        self, kind: SettingsKind, model: type[S]
    ) -> LoadedSettings[S]:
        """Return the last ``kind`` settings, or the built-in ones with a note."""
        path = self.path(kind)
        if path is None or not path.exists():
            return LoadedSettings(model(), "defaults")
        try:
            settings = model.model_validate_json(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, ValidationError) as exc:
            logger.warning("ignoring %s: %s", path, exc)
            reason = type(exc).__name__
            if isinstance(exc, ValidationError):
                reason = f"{exc.error_count()} setting(s) no longer valid"
            note = (
                f"The last {_LABELS[kind]} settings could not be used ({reason}); "
                "the built-in defaults are shown."
            )
            return LoadedSettings(model(), "defaults", note)
        return LoadedSettings(self._with_env_supply(settings), "last_run")

    def save(self, kind: SettingsKind, settings: RememberedSettings) -> None:
        """Write ``settings`` as the last ``kind`` settings (atomically).

        The run has already started, so a failure is logged, not raised.
        """
        path = self.path(kind)
        if path is None:
            return
        if isinstance(settings, (RunSettings, VnaRunSettings)):
            # The 5000 Oe "Continue" answer is asked again on every run.
            settings = settings.model_copy(update={"confirm_nonlinear": False})
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_suffix(".json.tmp")
            temporary.write_text(settings.model_dump_json(indent=2), encoding="utf-8")
            os.replace(temporary, path)
        except OSError:
            logger.exception("could not remember the %s settings", _LABELS[kind])

    def _with_env_supply[S: BaseModel](self, settings: S) -> S:
        """Replace a remembered Oe/V with the supply's value from ``.env``."""
        if not isinstance(settings, (RunSettings, VnaRunSettings)):
            return settings
        cal = settings.calibration
        oe_per_v = self._magnet.supply(cal.magnet_supply).field_per_volt_oe
        calibration = cal.model_copy(update={"field_per_volt_oe": oe_per_v})
        return settings.model_copy(update={"calibration": calibration})
