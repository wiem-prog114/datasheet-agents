"""Excel implementation of the Exporter port (openpyxl): results + summary sheets."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.worksheet.worksheet import Worksheet


def _columns_for(rows: Sequence[Mapping[str, object]], explicit: Sequence[str] | None) -> list[str]:
    if explicit is not None:
        return list(explicit)
    columns: list[str] = []
    for row in rows:  # union of keys, first-seen order
        columns.extend(k for k in row if k not in columns)
    return columns


def _write_sheet(
    sheet: Worksheet,
    rows: Sequence[Mapping[str, object]],
    columns: Sequence[str],
) -> None:
    sheet.append(list(columns))
    for row in rows:
        sheet.append([row.get(column) for column in columns])
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    sheet.freeze_panes = "A2"
    for index, column in enumerate(columns, start=1):
        longest = max(
            [len(str(column))]
            + [len(str(row.get(column))) for row in rows if row.get(column) is not None]
        )
        sheet.column_dimensions[sheet.cell(row=1, column=index).column_letter].width = min(
            max(longest + 2, 10), 80
        )


class ExcelExporter:
    """Write a results sheet plus a metric/value summary sheet."""

    def export(
        self,
        rows: Sequence[Mapping[str, object]],
        path: Path,
        *,
        columns: Sequence[str] | None = None,
        summary_rows: Sequence[Mapping[str, object]] = (),
        summary_columns: Sequence[str] = ("metric", "value"),
    ) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)

        workbook = Workbook()
        results_sheet = workbook.active
        results_sheet.title = "results"
        _write_sheet(results_sheet, rows, _columns_for(rows, columns))

        summary_sheet = workbook.create_sheet("summary")
        _write_sheet(summary_sheet, summary_rows, summary_columns)

        workbook.save(path)
        return path
