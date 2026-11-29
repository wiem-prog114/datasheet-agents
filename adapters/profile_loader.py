"""Load product-type profiles (schema.yaml + rules.yaml) from config/profiles/."""

from __future__ import annotations

from pathlib import Path

from adapters.schema_loader import SchemaError, load_schema
from adapters.validation_rules_loader import ValidationRulesError, load_validation_rules
from agents.validation import ValidationRules
from config import CONFIG_DIR
from domain.schema import ExtractionSchema

DEFAULT_PROFILE = "pv_inverter"
PROFILES_DIR = CONFIG_DIR / "profiles"


class ProfileError(ValueError):
    """Requested profile does not exist or its files are invalid."""


def list_profiles(profiles_dir: Path = PROFILES_DIR) -> list[str]:
    if not profiles_dir.is_dir():
        return []
    return sorted(p.name for p in profiles_dir.iterdir() if p.is_dir())


def load_profile(
    name: str = DEFAULT_PROFILE,
    *,
    profiles_dir: Path = PROFILES_DIR,
) -> tuple[ExtractionSchema, ValidationRules]:
    """Load ``(ExtractionSchema, ValidationRules)`` for ``name``."""
    clean = name.strip()
    if not clean or "/" in clean or "\\" in clean or clean in {".", ".."}:
        raise ProfileError(f"invalid profile name: {name!r}")
    profile_dir = Path(profiles_dir) / clean
    if not profile_dir.is_dir():
        available = list_profiles(Path(profiles_dir))
        raise ProfileError(f"unknown profile {name!r}; available: {available}")
    try:
        schema = load_schema(profile_dir / "schema.yaml")
        rules = load_validation_rules(profile_dir / "rules.yaml")
    except (SchemaError, ValidationRulesError) as exc:
        raise ProfileError(f"invalid profile {name!r}: {exc}") from exc
    return schema, rules
