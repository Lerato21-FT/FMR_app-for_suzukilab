"""Bring VNA files saved with the old field names up to date.

Files saved between 2026-12-02 and 2026-12-03 named the calibrated
gaussmeter field ``meas+0622.2Oe`` and had the columns ``Field_Oe``,
``Field_Raw`` and ``Field_Meas_Oe``. The Hall probe sits below the sample,
so these are now ``sample+0622.2Oe`` and ``Field_Nominal_Oe``,
``Field_Probe_Oe`` and ``Field_Sample_Oe``.

For every such ``*.csv`` under the folder given (searched recursively) this
renames the file and rewrites its header row; the data rows are copied byte
for byte. Only files whose header is exactly an old trace or background
header are touched. It never overwrites a file, and it only lists the
changes unless ``--apply`` is given. Run it with ``make rename-vna-fields``.
"""

import argparse
import re
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

OLD_TRACE_HEADER = (
    "Frequency_Hz",
    "Field_Oe",
    "Norm_Amp_dB",
    "Imag_Part",
    "Real_Part",
    "Raw_Real",
    "Raw_Imag",
    "Diff_Amp_dB",
    "Aux_Out_V",
    "Field_Raw",
    "Field_Meas_Oe",
)
OLD_BACKGROUND_HEADER = (
    "Frequency_Hz",
    "Field_Oe",
    "Raw_Real",
    "Raw_Imag",
    "Aux_Out_V",
    "Field_Raw",
    "Field_Meas_Oe",
)
#: The same columns with the 2026-12-03 names. Frozen here: newer files
#: also have a remanence column, which these old files never measured.
RENAMED_TRACE_HEADER = (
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
)
RENAMED_BACKGROUND_HEADER = (
    "Frequency_Hz",
    "Field_Nominal_Oe",
    "Raw_Real",
    "Raw_Imag",
    "Aux_Out_V",
    "Field_Probe_Oe",
    "Field_Sample_Oe",
)
NEW_HEADERS = {
    OLD_TRACE_HEADER: RENAMED_TRACE_HEADER,
    OLD_BACKGROUND_HEADER: RENAMED_BACKGROUND_HEADER,
}

#: The old name tag, e.g. ``-meas+0622.2Oe-``.
OLD_TAG = re.compile(r"-meas(?=[+-]\d+\.\dOe-)")


@dataclass(frozen=True)
class Rename:
    """One file to rename, with its new header row (without line ending)."""

    source: Path
    target: Path
    header: str


def plan_renames(folder: Path) -> tuple[list[Rename], list[str]]:
    """Return the renames under ``folder`` and the problems that block others."""
    plans: list[Rename] = []
    problems: list[str] = []
    for source in sorted(folder.rglob("*.csv")):
        if source.name.startswith("._") or not OLD_TAG.search(source.name):
            continue
        target = source.with_name(OLD_TAG.sub("-sample", source.name, count=1))
        with source.open("rb") as handle:
            first = handle.readline()
        header = tuple(first.decode("ascii", "replace").strip().split(","))
        if header not in NEW_HEADERS:
            problems.append(f"{source}: unexpected header {first[:80]!r}, skipped")
        elif target.exists():
            problems.append(f"{source}: {target.name} already exists, skipped")
        else:
            plans.append(Rename(source, target, ",".join(NEW_HEADERS[header])))
    return plans, problems


def apply_rename(plan: Rename) -> None:
    """Write the target with the new header and the old rows; remove the source.

    The target is created exclusively, so an existing file is never
    overwritten; the source is removed only after the copy is checked.
    """
    content = plan.source.read_bytes()
    first, newline, rest = content.partition(b"\n")
    ending = b"\r" if first.endswith(b"\r") else b""
    new = plan.header.encode("ascii") + ending + newline + rest
    with plan.target.open("xb") as handle:
        handle.write(new)
    if plan.target.read_bytes() != new:
        raise OSError(f"{plan.target}: copy check failed; {plan.source} kept")
    plan.source.unlink()


def main(argv: Sequence[str] | None = None, out: Callable[[str], None] = print) -> int:
    """List (or with ``--apply`` make) the renames; return 1 if any were skipped."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("folder", type=Path, help="folder searched recursively")
    parser.add_argument("--apply", action="store_true", help="rename the files")
    args = parser.parse_args(argv)
    if not args.folder.is_dir():
        out(f"{args.folder}: not a folder")
        return 1
    plans, problems = plan_renames(args.folder)
    for plan in plans:
        if args.apply:
            apply_rename(plan)
        out(f"{plan.source.relative_to(args.folder)} -> {plan.target.name}")
    for problem in problems:
        out(f"SKIPPED {problem}")
    verb = "renamed" if args.apply else "would be renamed (dry run; add APPLY=1)"
    out(f"{len(plans)} file(s) {verb}, {len(problems)} skipped.")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
