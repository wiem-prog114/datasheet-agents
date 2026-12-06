"""Load ``config/sources.yaml``: official manufacturer domains and aggregators.

The file is optional. A missing file returns ``None`` so the CLI keeps the
previous behaviour (no official-domain bonus, no aggregator penalty). Any
present-but-invalid file raises ``SourcesError`` with the file path and the
offending key.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from agents.cleaning import slug
from agents.sources import SourceRules
from config import DEFAULT_SOURCES_PATH

_TOP_LEVEL_KEYS = {"official_domains", "aliases", "aggregator_domains"}


class SourcesError(ValueError):
    """The sources file exists but has invalid YAML or an invalid structure."""


def _normalize_domain(value: Any, *, where: str, path: Path) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SourcesError(f"{path}: {where} must be a non-empty domain string")
    domain = value.strip().lower().rstrip(".").removeprefix("*.").removeprefix("www.")
    if "/" in domain or ":" in domain or not domain:
        raise SourcesError(
            f"{path}: {where} {value!r} is not a bare hostname (no scheme, port or path)"
        )
    return domain


def _domain_list(value: Any, *, where: str, path: Path) -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        raise SourcesError(f"{path}: {where} must be a non-empty list of domains")
    return tuple(
        _normalize_domain(item, where=f"{where}[{i}]", path=path) for i, item in enumerate(value)
    )


def _string_mapping(value: Any, *, where: str, path: Path) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise SourcesError(f"{path}: {where} must be a mapping")
    return value


def load_sources(path: Path | str = DEFAULT_SOURCES_PATH) -> SourceRules | None:
    """Parse and validate the sources file; ``None`` when it does not exist."""
    path = Path(path)
    if not path.exists():
        return None
    if not path.is_file():
        raise SourcesError(f"{path}: not a file")
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise SourcesError(f"{path}: invalid YAML: {exc}") from exc

    if not isinstance(raw, dict):
        raise SourcesError(f"{path}: top level must be a mapping")
    unknown = set(raw) - _TOP_LEVEL_KEYS
    if unknown:
        raise SourcesError(
            f"{path}: unknown key(s) {', '.join(sorted(unknown))}; "
            f"expected {', '.join(sorted(_TOP_LEVEL_KEYS))}"
        )

    official: dict[str, tuple[str, ...]] = {}
    raw_official = _string_mapping(
        raw.get("official_domains", {}), where="official_domains", path=path
    )
    for manufacturer, domains in raw_official.items():
        if not isinstance(manufacturer, str) or not manufacturer.strip():
            raise SourcesError(f"{path}: official_domains keys must be manufacturer names")
        key = slug(manufacturer)
        if key in official:
            raise SourcesError(
                f"{path}: manufacturer {manufacturer!r} has the same normalized key "
                f"{key!r} as another entry; use one key and add aliases"
            )
        official[key] = _domain_list(
            domains, where=f"official_domains[{manufacturer!r}]", path=path
        )

    aliases: dict[str, str] = {}
    raw_aliases = _string_mapping(raw.get("aliases", {}), where="aliases", path=path)
    for alias, target in raw_aliases.items():
        if not isinstance(alias, str) or not alias.strip():
            raise SourcesError(f"{path}: aliases keys must be manufacturer names")
        if not isinstance(target, str) or not target.strip():
            raise SourcesError(f"{path}: alias {alias!r} must point to a manufacturer name")
        alias_key, target_key = slug(alias), slug(target)
        if target_key not in official:
            raise SourcesError(
                f"{path}: alias {alias!r} points to unknown manufacturer {target!r}; "
                "add it to official_domains first"
            )
        if alias_key in official and alias_key != target_key:
            raise SourcesError(f"{path}: alias {alias!r} collides with an official_domains key")
        aliases[alias_key] = target_key

    raw_aggregators = raw.get("aggregator_domains")
    if raw_aggregators is None:
        aggregators: tuple[str, ...] = ()
    elif isinstance(raw_aggregators, list) and not raw_aggregators:
        aggregators = ()
    else:
        aggregators = _domain_list(raw_aggregators, where="aggregator_domains", path=path)
    return SourceRules(
        official_domains=official,
        aliases=aliases,
        aggregator_domains=aggregators,
    )
