"""Tavily implementation of the SearchProvider port (plain httpx, no SDK).

- One POST to Tavily's search endpoint with ``search_depth="basic"``; the API key
  travels only in the ``Authorization`` header. It is never logged, never cached
  (the cache holds results only) and is redacted from every error message.
- 401/403 -> ``SearchConfigError`` (bad/missing key), never retried.
- 429/5xx/timeouts/network errors -> bounded retries with exponential backoff;
  other 4xx and malformed answers -> ``SearchCallError``.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError

from domain.models import DatasheetCandidate

log = logging.getLogger(__name__)

TAVILY_SEARCH_URL = "https://api.tavily.com/search"
TRANSIENT_HTTP_CODES = frozenset({408, 429, 500, 502, 503, 504})
CONFIG_HTTP_CODES = frozenset({401, 403})

_TRANSPORT_ERRORS: tuple[type[BaseException], ...] = (
    TimeoutError,
    ConnectionError,
    httpx.TransportError,
)


class SearchConfigError(RuntimeError):
    """Missing/invalid search configuration or credentials. Never retried."""


class SearchCallError(RuntimeError):
    """The search call failed (non-transient error or retries exhausted)."""


class _TavilyResult(BaseModel):
    model_config = ConfigDict(extra="ignore")

    url: str = Field(min_length=1)
    title: str | None = None
    content: str | None = None


class _TavilyResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")

    results: list[_TavilyResult] = Field(default_factory=list)


def _domain_of(url: str) -> str:
    return (urlparse(url).hostname or "").lower().removeprefix("www.")


class TavilySearchProvider:
    """``SearchProvider`` backed by Tavily. ``client`` may be injected (tests)."""

    provider_name = "tavily"

    def __init__(
        self,
        *,
        api_key: SecretStr | str | None = None,
        client: httpx.Client | None = None,
        max_attempts: int = 4,
        base_delay: float = 2.0,
        max_delay: float = 30.0,
        timeout_seconds: float = 30.0,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if max_attempts < 1:
            raise SearchConfigError("max_attempts must be >= 1")
        secret = api_key.get_secret_value() if isinstance(api_key, SecretStr) else (api_key or "")
        self._secret = secret.strip()
        if not self._secret:
            raise SearchConfigError(
                "SEARCH_API_KEY is not set; put your Tavily key in .env "
                "to use SEARCH_PROVIDER=tavily"
            )
        self.max_attempts = max_attempts
        self.base_delay = base_delay
        self.max_delay = max_delay
        self._sleep = sleep
        self._client = client or httpx.Client(timeout=httpx.Timeout(timeout_seconds))

    def search(self, query: str, *, max_results: int = 8) -> list[DatasheetCandidate]:
        """Return raw Tavily hits as unranked candidates (``score`` stays None)."""
        if max_results < 1:
            raise SearchConfigError("max_results must be >= 1")
        payload = {"query": query, "search_depth": "basic", "max_results": max_results}
        headers = {"Authorization": f"Bearer {self._secret}"}

        last_error = "unknown error"
        for attempt in range(1, self.max_attempts + 1):
            try:
                response = self._client.post(TAVILY_SEARCH_URL, json=payload, headers=headers)
            except _TRANSPORT_ERRORS as exc:
                last_error = self._describe(exc)
            else:
                if response.status_code in CONFIG_HTTP_CODES:
                    raise SearchConfigError(
                        f"Tavily rejected the API key (HTTP {response.status_code}); "
                        "check SEARCH_API_KEY in .env"
                    ) from None
                if response.status_code in TRANSIENT_HTTP_CODES:
                    last_error = self._describe_http(response)
                elif response.status_code >= 400:
                    raise SearchCallError(
                        f"Tavily search failed: {self._describe_http(response)}"
                    ) from None
                else:
                    return self._parse(response)

            if attempt == self.max_attempts:
                raise SearchCallError(
                    f"Tavily search failed after {attempt} attempts: {last_error}"
                ) from None
            delay = min(self.max_delay, self.base_delay * 2 ** (attempt - 1))
            log.warning(
                "Tavily transient error (%s), attempt %d/%d, retry in %.1fs",
                last_error,
                attempt,
                self.max_attempts,
                delay,
            )
            self._sleep(delay)
        raise AssertionError("unreachable")  # pragma: no cover

    @staticmethod
    def _parse(response: httpx.Response) -> list[DatasheetCandidate]:
        try:
            parsed = _TavilyResponse.model_validate(response.json())
        except ValidationError as exc:  # ValidationError subclasses ValueError: keep it first
            raise SearchCallError(f"Tavily returned an unexpected response: {exc}") from None
        except ValueError:  # includes json.JSONDecodeError
            raise SearchCallError("Tavily returned invalid JSON") from None
        return [
            DatasheetCandidate(
                url=item.url,
                title=item.title or "",
                snippet=item.content or "",
                domain=_domain_of(item.url),
            )
            for item in parsed.results
        ]

    def _describe_http(self, response: httpx.Response) -> str:
        body = " ".join(response.text.split())
        return self._redact(f"HTTP {response.status_code}: {body}")

    def _describe(self, exc: BaseException) -> str:
        return self._redact(f"{type(exc).__name__}: {exc}")

    def _redact(self, text: str) -> str:
        if self._secret:
            text = text.replace(self._secret, "***")
        return text[:500]
