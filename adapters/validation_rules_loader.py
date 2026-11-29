"""Load YAML validation rules (plausible ranges & power tolerance)."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import ValidationError

from agents.validation import ValidationRules
from config import CONFIG_DIR

DEFAULT_VALIDATION_RULES_PATH = CONFIG_DIR / "validation_rules.yaml"


class ValidationRulesError(ValueError):
    """The validation rules file is missing, invalid YAML, or malformed."""


def load_validation_rules(path: Path | str = DEFAULT_VALIDATION_RULES_PATH) -> ValidationRules:
    path = Path(path)
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ValidationRulesError(f"validation rules file not found: {path}") from exc
    except yaml.YAMLError as exc:
        raise ValidationRulesError(f"invalid YAML in {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ValidationRulesError(f"{path}: top level must be a mapping")
    try:
        return ValidationRules.model_validate(raw)
    except ValidationError as exc:
        raise ValidationRulesError(f"{path}: {exc}") from exc
