from pathlib import Path

import pytest

from adapters.csv_input import ColumnMap, InputConfig, read_models
from adapters.schema_loader import SchemaError, load_schema
from config.settings import Settings
from domain.schema import FieldType


def test_default_schema_loads():
    schema = load_schema()
    assert "rated_ac_power" in schema.field_names
    spec = schema.get("rated_ac_power")
    assert spec.type is FieldType.NUMBER and spec.unit == "W" and spec.required
    assert spec.synonyms  # multilingual labels present
    assert set(schema.required_fields) <= set(schema.field_names)


def test_adding_a_field_needs_only_yaml(tmp_path: Path):
    p = tmp_path / "s.yaml"
    p.write_text(
        "fields:\n  - {name: noise_level, type: number, unit: dB, description: Acoustic noise}\n",
        encoding="utf-8",
    )
    schema = load_schema(p)
    assert schema.field_names == ["noise_level"]
    assert schema.get("noise_level").synonyms == ()


@pytest.mark.parametrize(
    "content",
    [
        "fields: []\n",  # empty
        "fields:\n  - {name: a, type: color, description: x}\n",  # bad type
        "fields:\n  - {name: Bad Name, type: string, description: x}\n",  # bad name
        "fields:\n  - {name: a, type: string, description: x}\n"
        "  - {name: a, type: number, description: y}\n",  # duplicate
        "- just a list\n",  # wrong top level
        "fields: [unclosed\n",  # invalid YAML
    ],
)
def test_invalid_schemas_rejected(tmp_path: Path, content: str):
    p = tmp_path / "bad.yaml"
    p.write_text(content, encoding="utf-8")
    with pytest.raises(SchemaError):
        load_schema(p)


def test_missing_schema_file(tmp_path: Path):
    with pytest.raises(SchemaError, match="not found"):
        load_schema(tmp_path / "nope.yaml")


def test_read_sample_csv(samples_dir: Path):
    records = read_models(samples_dir / "models_sample.csv")
    assert [r.model for r in records] == ["SunMax 5000", "VT-3000", "VT-4000", "Ghost 1"]
    assert records[0].ac_power_raw == "5 kW"
    assert records[2].acceptance_valid_until_raw is None
    assert records[-1].row_number == 5  # blank row skipped but numbering kept


def test_csv_layout_is_configurable(tmp_path: Path):
    p = tmp_path / "in.csv"
    p.write_text("Brand,Type\nAcme,X1\n", encoding="utf-8")
    cfg = InputConfig(delimiter=",", columns=ColumnMap(manufacturer="Brand", model="Type"))
    [rec] = read_models(p, cfg)
    assert (rec.manufacturer, rec.model, rec.ac_power_raw) == ("Acme", "X1", None)
    with pytest.raises(ValueError, match="missing column"):
        read_models(p, InputConfig(columns=ColumnMap(manufacturer="Brand", model="Type")))


def test_settings_from_env_hides_secrets():
    s = Settings.from_env(
        {"LLM_API_KEY": "sk-secret", "DATA_DIR": "out", "REQUEST_DELAY_SECONDS": "0.5"}
    )
    assert s.data_dir == Path("out") and s.request_delay_seconds == 0.5
    assert s.pdf_dir == Path("out") / "pdfs"
    assert "sk-secret" not in repr(s) and "sk-secret" not in str(s.model_dump())
    assert Settings.from_env({}).llm_provider == "gemini"
