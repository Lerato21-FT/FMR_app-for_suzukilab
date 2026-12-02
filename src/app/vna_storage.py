"""Save VNA traces as CSV files under the data base folder (``FMR_DATA_DIR``).

Columns keep the original VNA script's names (``Frequency_Hz``, ``Field_Oe``,
``Norm_Amp_dB``, ``Imag_Part``) and add the real part and the raw complex
S-parameter, so nothing measured is lost. The last column, ``Diff_Amp_dB``,
is the field difference 20 log10 |N_i / N_(i-1)| (``nan`` for the first
field). Backgrounds have their own files: one per field
(``<prefix>-NNN-background.csv``, the default) or one per run
(``<prefix>-background.csv``). ``<prefix>-settings.json`` records the run's
settings and instruments.
"""

import json
from collections.abc import Mapping, Sequence

from app.storage import FileExistsConflictError, SweepStore
from app.vna_models import VnaRunSettings

TRACE_HEADER = (
    "Frequency_Hz",
    "Field_Oe",
    "Norm_Amp_dB",
    "Imag_Part",
    "Real_Part",
    "Raw_Real",
    "Raw_Imag",
    "Diff_Amp_dB",
)
BACKGROUND_HEADER = ("Frequency_Hz", "Field_Oe", "Raw_Real", "Raw_Imag")


def _in_folder(settings: VnaRunSettings, name: str) -> str:
    return f"{settings.save_folder}/{name}" if settings.save_folder else name


def _short_number(value: float) -> str:
    """Write ``value`` without an exponent: 10000 -> '10000', 1.5 -> '1.5'."""
    return f"{value:.0f}" if value == int(value) else f"{value:.6f}".rstrip("0")


def sweep_tag(settings: VnaRunSettings) -> str:
    """Return the sweep settings for file names: ``+5.0dBm-1000Hz-16avg-8001pts``."""
    sweep = settings.sweep
    return (
        f"{sweep.power_dbm:+.1f}dBm-{_short_number(sweep.if_bandwidth_hz)}Hz-"
        f"{sweep.averages:d}avg-{sweep.points:d}pts"
    )


def trace_relative_path(settings: VnaRunSettings, index: int, field_oe: float) -> str:
    """Return one field's file path.

    For example ``vna-003-+0738.0Oe-+5.0dBm-1000Hz-16avg-8001pts.csv``.
    """
    return _in_folder(
        settings,
        f"{settings.file_prefix}-{index:03d}-{field_oe:+07.1f}Oe-{sweep_tag(settings)}.csv",
    )


def background_relative_path(settings: VnaRunSettings, index: int = 0) -> str:
    """Return the background file for field ``index``.

    With a background per field: ``vna-003-background-<tag>.csv``; with one
    per run: ``vna-background-<tag>.csv`` for every field, where ``<tag>`` is
    :func:`sweep_tag`.
    """
    tag = sweep_tag(settings)
    if settings.background_mode == "once":
        return _in_folder(settings, f"{settings.file_prefix}-background-{tag}.csv")
    return _in_folder(
        settings, f"{settings.file_prefix}-{index:03d}-background-{tag}.csv"
    )


def settings_relative_path(settings: VnaRunSettings) -> str:
    """Return the run's settings file path, e.g. ``vna-settings.json``."""
    return _in_folder(settings, f"{settings.file_prefix}-settings.json")


class VnaTraceStore(SweepStore):
    """Writes VNA CSV files under one directory, never overwriting."""

    def write_rows(
        self, name: str, header: Sequence[str], rows: Sequence[Sequence[float]]
    ) -> None:
        """Write a header line and comma-separated rows of numbers.

        Raises:
            ValueError: if ``name`` resolves outside the directory.
            FileExistsConflictError: if the file already exists.
        """
        path = self._path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with path.open("x", encoding="ascii", newline="\n") as handle:
                handle.write(",".join(header) + "\n")
                for row in rows:
                    handle.write(",".join(format(value, ".12g") for value in row))
                    handle.write("\n")
        except FileExistsError as exc:
            raise FileExistsConflictError(f"{name} already exists") from exc

    def write_json(self, name: str, data: Mapping[str, object]) -> None:
        """Write ``data`` as indented JSON.

        Raises:
            ValueError: if ``name`` resolves outside the directory.
            FileExistsConflictError: if the file already exists.
        """
        path = self._path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with path.open("x", encoding="utf-8", newline="\n") as handle:
                json.dump(data, handle, indent=2)
                handle.write("\n")
        except FileExistsError as exc:
            raise FileExistsConflictError(f"{name} already exists") from exc
