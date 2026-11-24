from typing import Any, Protocol, runtime_checkable

from domain.models import LLMResponse


@runtime_checkable
class LLMProvider(Protocol):
    """Text-in / text-out LLM access (default free-tier provider: env LLM_PROVIDER).

    Implementations must handle rate limits themselves: exponential backoff,
    bounded retries, and an on-disk cache keyed by a hash of the full request,
    so that identical calls return ``LLMResponse(cached=True)`` without network.
    """

    def complete(
        self,
        prompt: str,
        *,
        system: str | None = None,
        json_schema: dict[str, Any] | None = None,
        temperature: float = 0.0,
    ) -> LLMResponse:
        """Return the completion. If ``json_schema`` is given, ask for JSON output
        conforming to it (callers still validate with Pydantic)."""
        ...
