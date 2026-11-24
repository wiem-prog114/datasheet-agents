"""Load the YAML extraction schema into the pure domain model."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import ValidationError

from config import DEFAULT_SCHEMA_PATH
from domain.schema import ExtractionSchema


class SchemaError(ValueError):
    """The schema file is missing, not YAML, or does not match the expected shape."""


def load_schema(path: Path | str = DEFAULT_SCHEMA_PATH) -> ExtractionSchema:
    path = Path(path)
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise SchemaError(f"schema file not found: {path}") from exc
    except yaml.YAMLError as exc:
        raise SchemaError(f"invalid YAML in {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise SchemaError(f"{path}: top level must be a mapping with a 'fields' list")
    try:
        return ExtractionSchema.model_validate(raw)
    except ValidationError as exc:
        raise SchemaError(f"{path}: {exc}") from exc
