"""Save and load field calibrations under ``<FMR_DATA_DIR>/calibrations/``.

Each pass is saved twice: a JSON file the app reads back, and a CSV of the
same readings for people (``Aux_Out_V,Field_Nominal_Oe,Field_Probe_Oe``). A
finished calibration is one JSON file with the fit and the paired points.
Names carry the kind, the supply and the local time, e.g.
``center-single-2026-12-10_153000_123.json``; nothing is ever overwritten.
"""

import logging
import re
from datetime import datetime

from pydantic import ValidationError

from app.calibration_models import (
    CALIBRATION_FILE_PATTERN,
    CENTER_FILE_PATTERN,
    FieldCalibration,
    FieldCalibrationSummary,
    FieldPass,
    FieldPassSummary,
    ProbePosition,
    SavedCalibrations,
)
from app.models import MagnetSupply
from app.storage import FileExistsConflictError, SweepStore

logger = logging.getLogger(__name__)

#: Folder inside the data directory.
CALIBRATION_FOLDER = "calibrations"


def stamp(moment: datetime) -> str:
    """Return a file-name time stamp to the millisecond, in local time."""
    local = moment.astimezone()
    return local.strftime("%Y-%m-%d_%H%M%S_") + f"{local.microsecond // 1000:03d}"


class CalibrationStore(SweepStore):
    """Reads and writes calibration files in the data directory."""

    def pass_name(
        self, position: ProbePosition, supply: MagnetSupply, at: datetime
    ) -> str:
        """Return the relative JSON path for a new pass."""
        return f"{CALIBRATION_FOLDER}/{position}-{supply}-{stamp(at)}.json"

    def calibration_name(self, supply: MagnetSupply, at: datetime) -> str:
        """Return the relative path for a new calibration."""
        return f"{CALIBRATION_FOLDER}/calibration-{supply}-{stamp(at)}.json"

    def _write_text(self, name: str, text: str) -> None:
        """Create ``name`` with ``text``; refuse to overwrite."""
        path = self._path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with path.open("x", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
        except FileExistsError as exc:
            raise FileExistsConflictError(f"{name} already exists") from exc

    def save_pass(self, field_pass: FieldPass) -> None:
        """Write the pass as JSON and as CSV next to it."""
        self._write_text(field_pass.file_name, field_pass.model_dump_json(indent=2))
        rows = ["Aux_Out_V,Field_Nominal_Oe,Field_Probe_Oe"]
        rows += [
            f"{p.aux_voltage_v:.3f},{p.nominal_field_oe:.6e},{p.probe_field_oe:.6e}"
            for p in field_pass.points
        ]
        csv_name = field_pass.file_name.removesuffix(".json") + ".csv"
        self._write_text(csv_name, "\n".join(rows) + "\n")

    def save_calibration(self, calibration: FieldCalibration) -> None:
        """Write the calibration JSON."""
        self._write_text(calibration.file_name, calibration.model_dump_json(indent=2))

    def load_pass(self, file_name: str) -> FieldPass:
        """Read a saved centre pass by its bare file name.

        Raises:
            ValueError: if the name is not a centre pass name.
            FileNotFoundError: if it does not exist.
        """
        if not re.fullmatch(CENTER_FILE_PATTERN, file_name):
            raise ValueError(f"{file_name!r} is not a centre pass file name")
        path = self._path(f"{CALIBRATION_FOLDER}/{file_name}")
        return FieldPass.model_validate_json(path.read_text(encoding="utf-8"))

    def load_calibration(self, file_name: str) -> FieldCalibration:
        """Read a saved calibration by its bare file name.

        Raises:
            ValueError: if the name is not a calibration file name.
            FileNotFoundError: if it does not exist.
        """
        if not re.fullmatch(CALIBRATION_FILE_PATTERN, file_name):
            raise ValueError(f"{file_name!r} is not a calibration file name")
        path = self._path(f"{CALIBRATION_FOLDER}/{file_name}")
        return FieldCalibration.model_validate_json(path.read_text(encoding="utf-8"))

    def saved(self, supply: MagnetSupply) -> SavedCalibrations:
        """List this supply's calibrations and centre passes, newest first.

        Files that cannot be read are logged and listed in ``unreadable``.
        """
        folder = self.directory / CALIBRATION_FOLDER
        calibrations: list[FieldCalibrationSummary] = []
        centers: list[FieldPassSummary] = []
        unreadable: list[str] = []
        if folder.is_dir():
            for path in sorted(folder.glob(f"calibration-{supply}-*.json")):
                try:
                    c = self.load_calibration(path.name)
                except (OSError, ValueError, ValidationError) as exc:
                    logger.warning("cannot read %s: %s", path.name, exc)
                    unreadable.append(path.name)
                    continue
                calibrations.append(
                    FieldCalibrationSummary(
                        file_name=c.file_name,
                        magnet_supply=c.magnet_supply,
                        created_at=c.created_at,
                        gaussmeter_scale=c.gaussmeter_scale,
                        gaussmeter_offset_oe=c.gaussmeter_offset_oe,
                        r_squared=c.r_squared,
                        points_used=c.points_used,
                    )
                )
            for path in sorted(folder.glob(f"center-{supply}-*.json")):
                try:
                    p = self.load_pass(path.name)
                except (OSError, ValueError, ValidationError) as exc:
                    logger.warning("cannot read %s: %s", path.name, exc)
                    unreadable.append(path.name)
                    continue
                fields = [pt.probe_field_oe for pt in p.points] or [0.0]
                centers.append(
                    FieldPassSummary(
                        file_name=p.file_name,
                        magnet_supply=p.magnet_supply,
                        aux_output_inverted=p.aux_output_inverted,
                        measured_at=p.measured_at,
                        points=len(p.points),
                        min_field_oe=min(fields),
                        max_field_oe=max(fields),
                    )
                )
        calibrations.sort(key=lambda c: c.created_at, reverse=True)
        centers.sort(key=lambda p: p.measured_at, reverse=True)
        return SavedCalibrations(
            calibrations=calibrations, centers=centers, unreadable=unreadable
        )
