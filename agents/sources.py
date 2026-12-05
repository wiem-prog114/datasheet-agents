"""Official-source rules shared by SearchAgent and DownloadAgent (pure data)."""

from __future__ import annotations

from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

from agents.cleaning import slug


def host_of(url: str) -> str:
    """Lowercase hostname of a URL ("" when the URL has no host)."""
    return (urlsplit(url).hostname or "").strip().lower()


def host_matches(host: str, domain: str) -> bool:
    """True when ``host`` equals ``domain`` or is a subdomain of it.

    An entry without a dot ("alldatasheet") is a base name that matches under
    every TLD (alldatasheet.com, alldatasheet.net, alldatasheet.co.uk, ...).
    """
    normalized_host = (host or "").strip().lower().rstrip(".").removeprefix("www.")
    normalized_domain = (
        (domain or "").strip().lower().rstrip(".").removeprefix("*.").removeprefix("www.")
    )
    if not normalized_host or not normalized_domain:
        return False
    if "." not in normalized_domain:
        return normalized_host.split(".", 1)[0] == normalized_domain
    return normalized_host == normalized_domain or normalized_host.endswith("." + normalized_domain)


class SourceRules(BaseModel):
    """Normalized source lists handed to agents by the CLI (agents read no files).

    Keys are ``slug(manufacturer)`` values, so lookups use the same
    normalization as the CleaningAgent.
    """

    model_config = ConfigDict(frozen=True)

    official_domains: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    aliases: dict[str, str] = Field(default_factory=dict)
    aggregator_domains: tuple[str, ...] = Field(default_factory=tuple)

    def official_for(self, manufacturer: str) -> tuple[str, ...]:
        key = slug(manufacturer)
        return self.official_domains.get(self.aliases.get(key, key), ())

    def is_official(self, manufacturer: str, host: str) -> bool:
        return any(host_matches(host, domain) for domain in self.official_for(manufacturer))

    def is_aggregator(self, host: str) -> bool:
        return any(host_matches(host, domain) for domain in self.aggregator_domains)
