"""Read the input CSV into raw ModelRecord rows, using a configurable layout.

No normalization here: that is the CleaningAgent's job.
"""

from __future__ import annotations

import csv
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

from config import DEFAULT_INPUT_CONFIG_PATH
from domain.models import ModelRecord


class ColumnMap(BaseModel):
    model_config = ConfigDict(extra="forbid")

    manufacturer: str
    model: str
    ac_power: str | None = None
    acceptance_valid_until: str | None = None


class InputConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    delimiter: str = Field(default=";", min_length=1, max_length=1)
    encoding: str = "utf-8-sig"
    columns: ColumnMap

    @classmethod
    def load(cls, path: Path | str = DEFAULT_INPUT_CONFIG_PATH) -> InputConfig:
        return cls.model_validate(yaml.safe_load(Path(path).read_text(encoding="utf-8")))


def read_models(path: Path | str, config: InputConfig | None = None) -> list[ModelRecord]:
    """Return one ModelRecord per non-empty row. Optional columns may be absent."""
    config = config or InputConfig.load()
    cols = config.columns
    with Path(path).open(encoding=config.encoding, newline="") as fh:
        reader = csv.DictReader(fh, delimiter=config.delimiter)
        headers = {h.strip() for h in reader.fieldnames or []}
        for required in (cols.manufacturer, cols.model):
            if required not in headers:
                raise ValueError(f"missing column '{required}' in {path}; found {sorted(headers)}")

        def cell(row: dict[str, str | None], header: str | None) -> str | None:
            if header is None or header not in headers:
                return None
            value = {k.strip(): v for k, v in row.items() if k}.get(header)
            return value.strip() or None if value else None

        records: list[ModelRecord] = []
        for i, row in enumerate(reader, start=1):
            manufacturer, model = cell(row, cols.manufacturer), cell(row, cols.model)
            if not manufacturer or not model:
                continue  # blank / incomplete line
            records.append(
                ModelRecord(
                    row_number=i,
                    manufacturer=manufacturer,
                    model=model,
                    ac_power_raw=cell(row, cols.ac_power),
                    acceptance_valid_until_raw=cell(row, cols.acceptance_valid_until),
                )
            )
    return records
