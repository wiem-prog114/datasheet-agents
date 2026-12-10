"""Extraction schema model (pure). Loaded from YAML by adapters.schema_loader.

Adding a field = editing the YAML only; no code change.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class FieldType(StrEnum):
    STRING = "string"
    NUMBER = "number"
    INTEGER = "integer"
    BOOLEAN = "boolean"
    DATE = "date"


class FieldSpec(BaseModel):
    """One field the ExtractionAgent must fill."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(pattern=r"^[a-z][a-z0-9_]*$", description="snake_case identifier")
    type: FieldType
    unit: str | None = None
    description: str = Field(min_length=1)
    synonyms: tuple[str, ...] = ()
    required: bool = False
    column: str | None = Field(
        default=None,
        description="Exact header of the wide export template, when the field maps to one",
    )

    @field_validator("synonyms", mode="before")
    @classmethod
    def _none_to_empty(cls, v: object) -> object:
        return () if v is None else v


class ExtractionSchema(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: str = "1"
    fields: tuple[FieldSpec, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique_names(self) -> ExtractionSchema:
        names = [f.name for f in self.fields]
        dupes = sorted({n for n in names if names.count(n) > 1})
        if dupes:
            raise ValueError(f"duplicate field names: {dupes}")
        return self

    @property
    def field_names(self) -> list[str]:
        return [f.name for f in self.fields]

    @property
    def required_fields(self) -> list[str]:
        return [f.name for f in self.fields if f.required]

    def get(self, name: str) -> FieldSpec:
        for f in self.fields:
            if f.name == name:
                return f
        raise KeyError(name)
