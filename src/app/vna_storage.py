"""Save VNA traces as CSV files under ``data/measurements/vna/``.

Columns keep the original VNA script's names (``Frequency_Hz``, ``Field_Oe``,
``Norm_Amp_dB``, ``Imag_Part``) and add the real part and the raw complex
S-parameter, so nothing measured is lost. The background sweep is saved once
per run, in its own file.
"""

from collections.abc import Sequence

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
)
BACKGROUND_HEADER = ("Frequency_Hz", "Field_Oe", "Raw_Real", "Raw_Imag")


def _in_folder(settings: VnaRunSettings, name: str) -> str:
    return f"{settings.save_folder}/{name}" if settings.save_folder else name


def trace_relative_path(settings: VnaRunSettings, index: int, field_oe: float) -> str:
    """Return one field's file path, e.g. ``vna-003-+0738.0Oe.csv``."""
    return _in_folder(
        settings, f"{settings.file_prefix}-{index:03d}-{field_oe:+07.1f}Oe.csv"
    )


def background_relative_path(settings: VnaRunSettings) -> str:
    """Return the background file path, e.g. ``vna-background.csv``."""
    return _in_folder(settings, f"{settings.file_prefix}-background.csv")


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
