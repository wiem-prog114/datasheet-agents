"""Runtime configuration: env settings and YAML config files."""

from pathlib import Path

CONFIG_DIR = Path(__file__).resolve().parent
DEFAULT_SCHEMA_PATH = CONFIG_DIR / "extraction_schema.yaml"
DEFAULT_INPUT_CONFIG_PATH = CONFIG_DIR / "input.yaml"
DEFAULT_SOURCES_PATH = CONFIG_DIR / "sources.yaml"
