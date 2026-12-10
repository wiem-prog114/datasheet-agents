"""Fill the professor's wide Excel template (Onduleurs + Notice) from job results.

The template is the source of truth for sheet names and headers: the existing
example rows are removed, the 25 headers are kept verbatim, and the ``Notice``
sheet is preserved. An extra ``Preuves`` sheet carries page/snippet evidence so
the workbook stays auditable; the ``Onduleurs`` sheet itself has no extra column.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path

from openpyxl import load_workbook

from adapters.excel_exporter import _write_sheet

DATA_SHEET = "Onduleurs"
EVIDENCE_SHEET = "Preuves"
EVIDENCE_COLUMNS = (
    "Modele",
    "Champ",
    "Valeur",
    "Unite",
    "Page",
    "Citation",
    "Statut",
    "Fichier",
)
_EVIDENCE_KEYS = (
    "model_id",
    "field",
    "value",
    "unit",
    "page",
    "snippet",
    "status",
    "source_file",
)


def read_template_headers(template_path: Path | str) -> list[str]:
    """Return the first-row headers of the ``Onduleurs`` sheet."""
    workbook = load_workbook(Path(template_path), read_only=True)
    try:
        if DATA_SHEET not in workbook.sheetnames:
            raise ValueError(f"template {template_path} has no '{DATA_SHEET}' sheet")
        sheet = workbook[DATA_SHEET]
        headers = [
            str(cell.value).strip()
            for cell in next(sheet.iter_rows(min_row=1, max_row=1))
            if cell.value is not None and str(cell.value).strip()
        ]
    finally:
        workbook.close()
    if not headers:
        raise ValueError(f"template {template_path} has no header row")
    return headers


class TemplateExcelExporter:
    """Write one wide row per model into an existing Excel template."""

    def export(
        self,
        template_path: Path | str,
        out_path: Path | str,
        rows: Sequence[Mapping[str, object]],
        *,
        evidence_rows: Sequence[Mapping[str, object]] = (),
    ) -> Path:
        template_path, out_path = Path(template_path), Path(out_path)
        workbook = load_workbook(template_path)
        if DATA_SHEET not in workbook.sheetnames:
            raise ValueError(f"template {template_path} has no '{DATA_SHEET}' sheet")
        sheet = workbook[DATA_SHEET]

        headers = [
            str(cell.value).strip()
            for cell in next(sheet.iter_rows(min_row=1, max_row=1))
            if cell.value is not None and str(cell.value).strip()
        ]
        unknown = sorted({key for row in rows for key in row} - set(headers))
        if unknown:
            raise ValueError(f"row keys absent from the template headers: {unknown}")

        if sheet.max_row > 1:
            sheet.delete_rows(2, sheet.max_row - 1)
        for row in rows:
            sheet.append([row.get(header) for header in headers])

        if evidence_rows:
            if EVIDENCE_SHEET in workbook.sheetnames:
                del workbook[EVIDENCE_SHEET]
            evidence = workbook.create_sheet(EVIDENCE_SHEET)
            translated = [
                {
                    column: row.get(key)
                    for column, key in zip(EVIDENCE_COLUMNS, _EVIDENCE_KEYS, strict=True)
                }
                for row in evidence_rows
            ]
            _write_sheet(evidence, translated, EVIDENCE_COLUMNS)

        out_path.parent.mkdir(parents=True, exist_ok=True)
        workbook.save(out_path)
        return out_path
