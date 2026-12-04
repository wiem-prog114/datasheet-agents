"""Offline tests for the Tavily adapter. httpx.MockTransport only: no network."""

from __future__ import annotations

import json

import httpx
import pytest
from pydantic import SecretStr

from adapters.tavily_search import SearchCallError, SearchConfigError, TavilySearchProvider
from ports import SearchProvider

FAKE_KEY = "tvly-fake-key-for-tests-0123456789"


def make(handler, **kwargs) -> TavilySearchProvider:
    sleeps: list[float] = []
    provider = TavilySearchProvider(
        api_key=SecretStr(FAKE_KEY),
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep=sleeps.append,
        **kwargs,
    )
    provider.sleeps = sleeps  # type: ignore[attr-defined]
    return provider


def search_ok(url: str = "https://acme.example/x.pdf") -> httpx.Response:
    return httpx.Response(
        200,
        json={"results": [{"url": url, "title": "X datasheet", "content": "Technical data"}]},
    )


def test_satisfies_port_and_maps_results():
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "query": "Acme SunMax 5000 datasheet pdf",
                "results": [
                    {
                        "url": "https://www.acme.com/dl/SunMax-5000.pdf",
                        "title": "SunMax 5000 datasheet",
                        "content": "Technical data sheet",
                        "score": 0.93,
                    },
                    {
                        "url": "https://shop.example/acme",
                        "title": "Buy Acme inverters",
                        "content": "Shop page",
                    },
                ],
            },
        )

    provider = make(handler)
    assert isinstance(provider, SearchProvider)
    results = provider.search('Acme "SunMax 5000" datasheet pdf')

    assert [c.url for c in results] == [
        "https://www.acme.com/dl/SunMax-5000.pdf",
        "https://shop.example/acme",
    ]
    assert results[0].title == "SunMax 5000 datasheet"
    assert results[0].snippet == "Technical data sheet"
    assert results[0].domain == "acme.com"
    assert results[0].score is None  # ranking belongs to the SearchAgent

    [request] = requests
    assert request.method == "POST"
    assert str(request.url) == "https://api.tavily.com/search"
    assert request.headers["Authorization"] == f"Bearer {FAKE_KEY}"
    assert json.loads(request.content) == {
        "query": 'Acme "SunMax 5000" datasheet pdf',
        "search_depth": "basic",
        "max_results": 8,
    }


def test_empty_results():
    assert make(lambda r: httpx.Response(200, json={"results": []})).search("q") == []
    assert make(lambda r: httpx.Response(200, json={})).search("q") == []


@pytest.mark.parametrize("code", [401, 403])
def test_bad_key_is_a_config_error_and_not_retried(code):
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(code, json={"detail": "invalid api key"})

    provider = make(handler, max_attempts=4)
    with pytest.raises(SearchConfigError, match="SEARCH_API_KEY") as info:
        provider.search("q")
    assert len(calls) == 1
    assert provider.sleeps == []  # type: ignore[attr-defined]
    assert FAKE_KEY not in str(info.value)


def test_429_is_retried_then_succeeds():
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(429, json={"detail": "rate limited"})
        return search_ok()

    provider = make(handler, base_delay=1.0)
    [result] = provider.search("q")
    assert result.url == "https://acme.example/x.pdf"
    assert len(calls) == 2
    assert provider.sleeps == [1.0]  # type: ignore[attr-defined]


def test_timeout_is_retried_then_succeeds():
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            raise httpx.ReadTimeout("too slow")
        return search_ok()

    provider = make(handler, base_delay=1.0)
    assert provider.search("q")[0].url == "https://acme.example/x.pdf"
    assert len(calls) == 2
    assert provider.sleeps == [1.0]  # type: ignore[attr-defined]


def test_5xx_exhaustion_raises_after_bounded_attempts():
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(503, text="overloaded")

    provider = make(handler, max_attempts=3, base_delay=1.0, max_delay=1.5)
    with pytest.raises(SearchCallError, match="after 3 attempts"):
        provider.search("q")
    assert len(calls) == 3
    assert provider.sleeps == [1.0, 1.5]  # type: ignore[attr-defined]


def test_key_is_redacted_from_transport_errors():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"connection failed for {FAKE_KEY}")

    with pytest.raises(SearchCallError) as info:
        make(handler, max_attempts=1).search("q")
    assert FAKE_KEY not in str(info.value)
    assert "***" in str(info.value)


def test_key_is_redacted_from_error_response_bodies():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text=f"upstream leaked {FAKE_KEY}")

    with pytest.raises(SearchCallError) as info:
        make(handler, max_attempts=1).search("q")
    assert FAKE_KEY not in str(info.value)
    assert "***" in str(info.value)


def test_missing_key_fails_at_construction():
    with pytest.raises(SearchConfigError, match="SEARCH_API_KEY"):
        TavilySearchProvider(api_key=SecretStr(""))
    with pytest.raises(SearchConfigError, match="SEARCH_API_KEY"):
        TavilySearchProvider(api_key=None)
