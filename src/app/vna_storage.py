"""Save VNA traces as CSV files under the data base folder (``FMR_DATA_DIR``).

Columns: ``Frequency_Hz``, ``Field_Nominal_Oe`` (Aux Out x Oe/V; the
original VNA script called it ``Field_Oe``), ``Norm_Amp_dB``, ``Imag_Part``,
the real part and the raw complex S-parameter, so nothing measured is lost.
``Diff_Amp_dB`` is the field difference 20 log10 |N_i / N_(i-1)| (``nan``
for the first field). Then come the Aux Out voltage, the Lake Shore reading
taken before the sweep (``Field_Probe_Oe``: the Hall probe sits below the
sample) and that reading calibrated to the field at the sample position
(``Field_Sample_Oe``). The last column is the run's remanence: the field
at the sample with Aux Out at 0 V, read once before RF goes on, the same on
every row (``Remanence_Sample_Oe``; recorded, never subtracted).

Every S-parameter measured has its own files: the S-parameter follows the
field in the name (``vna-003-+0738.0Oe-S21-...csv``), and all of a field's
files come from the same trigger and gaussmeter reading.

Backgrounds have their own files: one per field and S-parameter
(``<prefix>-NNN-background-S21-...csv``, the default) or one per run and
S-parameter (``<prefix>-background-S21-...csv``).
``<prefix>-settings.json`` records the run's settings and instruments.

Trace and background names carry the field at the sample
(``sample+0741.2Oe``; ``sample?Oe`` in planned names, before it is
measured), the calibration
(:func:`calibration_tag`) and the sweep settings (:func:`sweep_tag`).
"""

import json
from collections.abc import Mapping, Sequence

from app.storage import FileExistsConflictError, SweepStore
from app.vna_models import SParameter, VnaRunSettings

TRACE_HEADER = (
    "Frequency_Hz",
    "Field_Nominal_Oe",
    "Norm_Amp_dB",
    "Imag_Part",
    "Real_Part",
    "Raw_Real",
    "Raw_Imag",
    "Diff_Amp_dB",
    "Aux_Out_V",
    "Field_Probe_Oe",
    "Field_Sample_Oe",
    "Remanence_Sample_Oe",
)
BACKGROUND_HEADER = (
    "Frequency_Hz",
    "Field_Nominal_Oe",
    "Raw_Real",
    "Raw_Imag",
    "Aux_Out_V",
    "Field_Probe_Oe",
    "Field_Sample_Oe",
    "Remanence_Sample_Oe",
)

#: Stands for the sample field in names planned before it is measured.
UNMEASURED = "?"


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


def _signed(value: float) -> str:
    sign = "-" if value < 0 else "+"
    return sign + _short_number(abs(value))


def calibration_tag(settings: VnaRunSettings) -> str:
    """Return the field conversions for file names: ``-996.3OeV-1.544x-11.956Oe``.

    That is the Aux Out conversion (negative when the output is inverted)
    and the gaussmeter calibration ``H = 1.544 x raw - 11.956 Oe``.
    """
    cal = settings.calibration
    per_volt = (
        -cal.field_per_volt_oe if cal.aux_output_inverted else cal.field_per_volt_oe
    )
    sign = "-" if per_volt < 0 else ""
    return (
        f"{sign}{_short_number(abs(per_volt))}OeV-"
        f"{_short_number(cal.gaussmeter_scale)}x{_signed(cal.gaussmeter_offset_oe)}Oe"
    )


def _sample(sample_oe: float | None) -> str:
    text = UNMEASURED if sample_oe is None else f"{sample_oe:+07.1f}"
    return f"sample{text}Oe"


def _tags(settings: VnaRunSettings, sample_oe: float | None) -> str:
    return f"{_sample(sample_oe)}-{calibration_tag(settings)}-{sweep_tag(settings)}"


def trace_relative_path(
    settings: VnaRunSettings,
    index: int,
    field_oe: float,
    sample_oe: float | None = None,
    *,
    s_parameter: SParameter,
) -> str:
    """Return one field's file path for one S-parameter.

    For example ``vna-003-+0738.0Oe-S21-sample+0741.2Oe-984OeV-1.544x-
    11.956Oe-+5.0dBm-1000Hz-16avg-8001pts.csv``: the nominal field, the
    S-parameter, the field at the sample (``sample?Oe`` while ``sample_oe``
    is None), the calibration and the sweep settings.
    """
    return _in_folder(
        settings,
        f"{settings.file_prefix}-{index:03d}-{field_oe:+07.1f}Oe-{s_parameter}-"
        f"{_tags(settings, sample_oe)}.csv",
    )


def background_relative_path(
    settings: VnaRunSettings,
    index: int = 0,
    sample_oe: float | None = None,
    *,
    s_parameter: SParameter,
) -> str:
    """Return the background file for field ``index`` and one S-parameter.

    With a background per field: ``vna-003-background-S21-<tags>.csv``; with
    one per run: ``vna-background-S21-<tags>.csv`` for every field, where
    ``<tags>`` are the sample field, :func:`calibration_tag` and
    :func:`sweep_tag`.
    """
    tags = f"{s_parameter}-{_tags(settings, sample_oe)}"
    if settings.background_mode == "once":
        return _in_folder(settings, f"{settings.file_prefix}-background-{tags}.csv")
    return _in_folder(
        settings, f"{settings.file_prefix}-{index:03d}-background-{tags}.csv"
    )


def trace_relative_paths(
    settings: VnaRunSettings,
    index: int,
    field_oe: float,
    sample_oe: float | None = None,
) -> dict[SParameter, str]:
    """Return :func:`trace_relative_path` for every S-parameter in ``settings``."""
    return {
        s: trace_relative_path(settings, index, field_oe, sample_oe, s_parameter=s)
        for s in settings.sweep.s_parameters
    }


def background_relative_paths(
    settings: VnaRunSettings, index: int = 0, sample_oe: float | None = None
) -> dict[SParameter, str]:
    """Return :func:`background_relative_path` for every S-parameter."""
    return {
        s: background_relative_path(settings, index, sample_oe, s_parameter=s)
        for s in settings.sweep.s_parameters
    }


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
