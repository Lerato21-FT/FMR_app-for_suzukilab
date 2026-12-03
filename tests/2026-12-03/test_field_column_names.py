"""VNA field columns say where each field was measured.

Asked 2026-12-03: the Hall probe sits below the sample, and the gaussmeter
calibration maps its reading to the field at the sample position. So the
saved columns are ``Field_Nominal_Oe`` (Aux Out x Oe/V), ``Field_Probe_Oe``
(the uncorrected Lake Shore reading) and ``Field_Sample_Oe`` (calibrated),
and file names carry ``sample+0741.2Oe``. ``make rename-vna-fields`` brings
files saved with the old names (``meas+...``, ``Field_Oe``, ``Field_Raw``,
``Field_Meas_Oe``) up to date, changing only the name and the header row.
"""

import csv
from pathlib import Path

import pytest

from app.instruments.simulated_vna import create_simulated_vna_lab
from app.models import RunState
from app.rename_vna_fields import (
    RENAMED_BACKGROUND_HEADER,
    RENAMED_TRACE_HEADER,
    main,
    plan_renames,
)
from app.run_guard import RunGuard
from app.vna_measurement import VnaRunner
from app.vna_models import VnaLimits, VnaRunSettings
from app.vna_processing import plan_field_steps
from app.vna_storage import BACKGROUND_HEADER, TRACE_HEADER, VnaTraceStore

REMANENCE_OE = 7.0

OLD_TRACE = (
    "Frequency_Hz,Field_Oe,Norm_Amp_dB,Imag_Part,Real_Part,Raw_Real,Raw_Imag,"
    "Diff_Amp_dB,Aux_Out_V,Field_Raw,Field_Meas_Oe"
)
OLD_BACKGROUND = (
    "Frequency_Hz,Field_Oe,Raw_Real,Raw_Imag,Aux_Out_V,Field_Raw,Field_Meas_Oe"
)
TAGS = "984OeV-1.533x-2.04Oe-+5.0dBm-1000Hz-12avg-18001pts"


def settings(**changes: object) -> VnaRunSettings:
    base: dict[str, object] = {
        "sweep": {"start_ghz": 4.0, "stop_ghz": 8.0, "points": 201},
        "field_start_oe": 700.0,
        "field_stop_oe": 800.0,
        "field_step_oe": 100.0,
        "background_wait_ms": 0,
        "settle_wait_ms": 0,
        "ramp_wait_ms": 0,
    }
    base.update(changes)
    return VnaRunSettings(**base)


def test_headers_name_nominal_probe_and_sample_fields():
    assert TRACE_HEADER[:-1] == RENAMED_TRACE_HEADER  # then the remanence
    assert BACKGROUND_HEADER[:-1] == RENAMED_BACKGROUND_HEADER
    assert RENAMED_TRACE_HEADER == (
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
    assert RENAMED_BACKGROUND_HEADER == (
        "Frequency_Hz",
        "Field_Nominal_Oe",
        "Raw_Real",
        "Raw_Imag",
        "Aux_Out_V",
        "Field_Probe_Oe",
        "Field_Sample_Oe",
    )


def test_planned_names_mark_the_sample_field_as_unknown():
    step = plan_field_steps(settings())[0][0]
    assert "-sample?Oe-" in step.file_name and "meas" not in step.file_name
    assert "-sample?Oe-" in step.background_file_name


def test_run_saves_sample_and_probe_fields(tmp_path):
    sim = create_simulated_vna_lab()
    sim.state.remanence_oe = REMANENCE_OE
    s = settings()
    runner = VnaRunner(
        lambda: sim.lab, VnaTraceStore(tmp_path), VnaLimits(), RunGuard(), lambda _s: 0
    )
    status = runner.wait(runner.start(s).run_id, timeout_s=30)
    assert status.state is RunState.FINISHED, status.error

    cal = s.calibration
    for trace in status.traces:
        assert trace.sample_field_oe == pytest.approx(
            trace.field_oe + REMANENCE_OE, abs=0.5
        )
        assert trace.sample_field_oe == pytest.approx(
            cal.gaussmeter_scale * trace.probe_field_oe + cal.gaussmeter_offset_oe
        )
        assert f"-sample{trace.sample_field_oe:+07.1f}Oe-" in trace.file_name
        with (tmp_path / trace.file_name).open(newline="") as handle:
            row = next(csv.DictReader(handle))
        assert float(row["Field_Nominal_Oe"]) == pytest.approx(trace.field_oe)
        assert float(row["Field_Probe_Oe"]) == pytest.approx(trace.probe_field_oe)
        assert float(row["Field_Sample_Oe"]) == pytest.approx(trace.sample_field_oe)
    assert status.background_sample_field_oe == pytest.approx(REMANENCE_OE, abs=0.5)


# Renaming old files -------------------------------------------------------------


def write_old_files(folder: Path) -> dict[str, bytes]:
    """Old-format trace, background, a pre-gaussmeter file and the settings."""
    folder.mkdir(parents=True)
    files = {
        f"vna-000-+0600.2Oe-meas+0622.2Oe-{TAGS}.csv": (
            f"{OLD_TRACE}\n1.0,600.2,-0.1,0.2,0.9,1e-3,-2e-3,nan,0.61,407.2,622.2\n"
        ).encode(),
        f"vna-000-background-meas-0003.4Oe-{TAGS}.csv": (
            f"{OLD_BACKGROUND}\r\n1.0,0.0,1e-3,-2e-3,0.0,-0.9,-3.4\r\n"
        ).encode(),
        # Saved before the gaussmeter was read: left alone.
        "vna_lfo48-000-+0999.7Oe-+5.0dBm-10000Hz-1avg-8001pts.csv": (
            b"Frequency_Hz,Field_Oe,Norm_Amp_dB\n1.0,999.7,0.0\n"
        ),
        "vna-settings.json": b'{"settings": {}}',
    }
    for name, content in files.items():
        (folder / name).write_bytes(content)
    return files


def test_dry_run_lists_renames_and_changes_nothing(tmp_path):
    files = write_old_files(tmp_path / "LFP48")
    lines: list[str] = []

    assert main([str(tmp_path)], out=lines.append) == 0

    output = "\n".join(lines)
    assert "-sample+0622.2Oe-" in output and "-sample-0003.4Oe-" in output
    assert "dry run" in output.lower()
    for name, content in files.items():
        assert (tmp_path / "LFP48" / name).read_bytes() == content


def test_apply_renames_and_rewrites_only_the_header(tmp_path):
    folder = tmp_path / "LFP48"
    old = write_old_files(folder)

    assert main([str(tmp_path), "--apply"], out=lambda _line: None) == 0

    trace = folder / f"vna-000-+0600.2Oe-sample+0622.2Oe-{TAGS}.csv"
    background = folder / f"vna-000-background-sample-0003.4Oe-{TAGS}.csv"
    header, _, rest = trace.read_bytes().partition(b"\n")
    assert header.decode() == ",".join(RENAMED_TRACE_HEADER)
    old_trace = old[f"vna-000-+0600.2Oe-meas+0622.2Oe-{TAGS}.csv"]
    assert rest == old_trace.partition(b"\n")[2]
    header, _, rest = background.read_bytes().partition(b"\n")
    assert header.decode() == ",".join(RENAMED_BACKGROUND_HEADER) + "\r"
    assert rest == b"1.0,0.0,1e-3,-2e-3,0.0,-0.9,-3.4\r\n"
    assert not any("-meas" in p.name for p in folder.iterdir())
    untouched = "vna_lfo48-000-+0999.7Oe-+5.0dBm-10000Hz-1avg-8001pts.csv"
    assert (folder / untouched).read_bytes() == old[untouched]
    assert (folder / "vna-settings.json").read_bytes() == old["vna-settings.json"]


def test_rename_refuses_to_overwrite(tmp_path):
    folder = tmp_path / "LFP48"
    old = write_old_files(folder)
    taken = folder / f"vna-000-+0600.2Oe-sample+0622.2Oe-{TAGS}.csv"
    taken.write_bytes(b"keep me")

    assert main([str(tmp_path), "--apply"], out=lambda _line: None) == 1

    assert taken.read_bytes() == b"keep me"
    source = f"vna-000-+0600.2Oe-meas+0622.2Oe-{TAGS}.csv"
    assert (folder / source).read_bytes() == old[source]


def test_files_with_an_unexpected_header_are_skipped(tmp_path):
    tmp_path.joinpath(f"vna-000-+0600.2Oe-meas+0622.2Oe-{TAGS}.csv").write_text(
        "Frequency_Hz,Something_Else\n1,2\n"
    )
    plans, problems = plan_renames(tmp_path)
    assert plans == []
    assert len(problems) == 1 and "header" in problems[0]
