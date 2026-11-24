"""CSV implementation of the Exporter port (stdlib csv, Excel-friendly defaults)."""

from __future__ import annotations

import csv
from collections.abc import Mapping, Sequence
from pathlib import Path


class CsvExporter:
    def __init__(self, delimiter: str = ";", encoding: str = "utf-8-sig") -> None:
        self.delimiter = delimiter
        self.encoding = encoding

    def export(self, rows: Sequence[Mapping[str, object]], path: Path) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        columns: list[str] = []
        for row in rows:  # union of keys, first-seen order
            columns.extend(k for k in row if k not in columns)
        with path.open("w", encoding=self.encoding, newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=columns, delimiter=self.delimiter)
            writer.writeheader()
            for row in rows:
                writer.writerow({k: "" if v is None else v for k, v in row.items()})
        return path
