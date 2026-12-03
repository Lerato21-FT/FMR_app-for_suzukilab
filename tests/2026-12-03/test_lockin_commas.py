"""Lock-in files are comma-separated, like the LabVIEW VI's own files.

Found 2026-12-03: the VI's saved files (e.g. ``data/James/lsmo1``) use
commas, and the analysis app (EE292-part-1) reads them with
``csv.reader``'s default comma delimiter, so tab-separated rows came back
as one column. Rows are field, X, phase, remanence, with no header.
"""

import csv

from app.models import DataPoint
from app.storage import SweepStore


def point(index: int) -> DataPoint:
    return DataPoint(
        index=index,
        sweep_index=0,
        aux_voltage_v=-1.0,
        expected_field_oe=996.3,
        field_oe=996.3 + index,
        signal_x_v=1.5e-6,
        phase_deg=12.0,
    )


def test_rows_read_like_the_analysis_app_reads_them(tmp_path):
    path = SweepStore(tmp_path).write("a.csv", [point(0), point(1)], 23.5)

    # The analysis app's parsing: csv.reader on the lines, first two columns.
    rows = list(csv.reader(path.read_text(encoding="utf-8-sig").splitlines()))

    assert [len(row) for row in rows] == [4, 4]
    assert [float(row[0]) for row in rows] == [996.3, 997.3]
    assert float(rows[0][1]) == 1.5e-6
    assert float(rows[0][3]) == 23.5
    assert "\t" not in path.read_text()
