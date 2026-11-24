"""Offline tests for the Gemini adapter: a fake client stands in for google-genai."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from google.genai import errors
from pydantic import SecretStr

from adapters.gemini_llm import GeminiLLMProvider, LLMCallError, LLMConfigError
from config.settings import Settings
from ports import LLMProvider

FAKE_KEY = "fake-key-for-tests-0123456789"


def api_error(code: int, status: str, message: str) -> errors.APIError:
    return errors.APIError(code, {"error": {"code": code, "status": status, "message": message}})


class FakeModels:
    def __init__(self, outcomes: list) -> None:
        self.outcomes = list(outcomes)
        self.calls: list[dict] = []

    def generate_content(self, *, model: str, contents: str, config: dict):
        self.calls.append({"model": model, "contents": contents, "config": config})
        outcome = self.outcomes.pop(0) if self.outcomes else "ok"
        if isinstance(outcome, BaseException):
            raise outcome
        usage = SimpleNamespace(prompt_token_count=12, candidates_token_count=3)
        return SimpleNamespace(text=outcome, usage_metadata=usage)


class FakeClient:
    def __init__(self, outcomes: list | None = None) -> None:
        self.models = FakeModels(outcomes or [])


def make(tmp_path: Path, client: FakeClient, model: str = "model-a", **kw) -> GeminiLLMProvider:
    sleeps: list[float] = []
    llm = GeminiLLMProvider(
        model=model, cache_dir=tmp_path / "llm", client=client, sleep=sleeps.append, **kw
    )
    llm.sleeps = sleeps  # type: ignore[attr-defined]
    return llm


def test_satisfies_port_and_maps_response(tmp_path):
    client = FakeClient(['{"a": 1}'])
    llm = make(tmp_path, client)
    assert isinstance(llm, LLMProvider)
    resp = llm.complete("hi", system="be terse", json_schema={"type": "object"}, temperature=0.2)
    assert (resp.text, resp.model, resp.tokens_in, resp.tokens_out) == (
        '{"a": 1}',
        "model-a",
        12,
        3,
    )
    assert resp.cached is False
    cfg = client.models.calls[0]["config"]
    assert cfg["system_instruction"] == "be terse"
    assert cfg["response_mime_type"] == "application/json"
    assert cfg["response_json_schema"] == {"type": "object"}
    assert cfg["temperature"] == 0.2


def test_cache_reuse_across_instances(tmp_path):
    client = FakeClient(["first"])
    assert make(tmp_path, client).complete("same prompt").text == "first"
    llm2 = make(tmp_path, client)
    again = llm2.complete("same prompt")
    assert again.text == "first" and again.cached is True
    assert len(client.models.calls) == 1 and llm2.cache_hits == 1


def test_cache_separated_by_model_and_parameters(tmp_path):
    client = FakeClient()
    a = make(tmp_path, client, model="model-a")
    b = make(tmp_path, client, model="model-b")
    a.complete("p")
    b.complete("p")
    a.complete("p", temperature=0.7)
    a.complete("p", system="s")
    a.complete("p", json_schema={"type": "object"})
    assert len(client.models.calls) == 5
    assert len(list((tmp_path / "llm").glob("*.json"))) == 5


def test_cache_never_contains_credentials(tmp_path):
    llm = GeminiLLMProvider(
        model="m", api_key=SecretStr(FAKE_KEY), cache_dir=tmp_path / "llm", client=FakeClient()
    )
    llm.complete("p")
    for f in (tmp_path / "llm").iterdir():
        assert FAKE_KEY not in f.read_text(encoding="utf-8")


def test_transient_failures_are_retried_with_backoff(tmp_path):
    client = FakeClient(
        [api_error(429, "RESOURCE_EXHAUSTED", "quota"), httpx.ConnectError("down"), "ok"]
    )
    llm = make(tmp_path, client, base_delay=1.0)
    assert llm.complete("p").text == "ok"
    assert len(client.models.calls) == 3
    assert llm.sleeps == [1.0, 2.0]


def test_retry_exhaustion_raises_and_does_not_cache(tmp_path):
    client = FakeClient([api_error(503, "UNAVAILABLE", "overloaded")] * 3)
    llm = make(tmp_path, client, max_attempts=3, base_delay=1.0, max_delay=1.5)
    with pytest.raises(LLMCallError, match="after 3 attempts"):
        llm.complete("p")
    assert len(client.models.calls) == 3
    assert llm.sleeps == [1.0, 1.5]
    assert not (tmp_path / "llm").exists()


@pytest.mark.parametrize(
    ("error", "hint"),
    [
        (
            api_error(400, "INVALID_ARGUMENT", "API key not valid. Please pass a valid API key."),
            "LLM_API_KEY",
        ),
        (api_error(403, "PERMISSION_DENIED", "denied"), "LLM_API_KEY"),
        (api_error(404, "NOT_FOUND", "models/x is not found"), "LLM_MODEL"),
    ],
)
def test_bad_credentials_or_model_fail_fast(tmp_path, error, hint):
    client = FakeClient([error, "never reached"])
    llm = make(tmp_path, client)
    with pytest.raises(LLMConfigError, match=hint):
        llm.complete("p")
    assert len(client.models.calls) == 1 and llm.sleeps == []


def test_other_client_error_not_retried(tmp_path):
    client = FakeClient([api_error(400, "INVALID_ARGUMENT", "bad schema")])
    with pytest.raises(LLMCallError, match="bad schema"):
        make(tmp_path, client).complete("p")
    assert len(client.models.calls) == 1


def test_empty_answer_is_an_error_and_not_cached(tmp_path):
    with pytest.raises(LLMCallError, match="empty"):
        make(tmp_path, FakeClient([""])).complete("p")
    assert not (tmp_path / "llm").exists()


def test_error_messages_redact_key(tmp_path):
    client = FakeClient([httpx.ConnectError(f"oops {FAKE_KEY}")])
    llm = GeminiLLMProvider(
        model="m",
        api_key=SecretStr(FAKE_KEY),
        cache_dir=tmp_path,
        client=client,
        max_attempts=1,
    )
    with pytest.raises(LLMCallError) as info:
        llm.complete("p")
    assert FAKE_KEY not in str(info.value)


def test_configuration_errors(tmp_path):
    with pytest.raises(LLMConfigError, match="LLM_MODEL"):
        GeminiLLMProvider.from_settings(Settings(llm_api_key=SecretStr(FAKE_KEY)))
    with pytest.raises(LLMConfigError, match="LLM_API_KEY"):
        GeminiLLMProvider.from_settings(Settings(llm_model="m"))
    with pytest.raises(LLMConfigError, match="LLM_PROVIDER"):
        GeminiLLMProvider.from_settings(Settings(llm_provider="other", llm_model="m"))
    with pytest.raises(LLMConfigError, match="max_attempts"):
        GeminiLLMProvider(model="m", cache_dir=tmp_path, client=FakeClient(), max_attempts=0)


def test_from_settings_builds_real_client_without_network(tmp_path):
    s = Settings(llm_model="m", llm_api_key=SecretStr(FAKE_KEY), data_dir=tmp_path)
    llm = GeminiLLMProvider.from_settings(s)
    assert llm.cache_dir == tmp_path / "cache" / "llm"
    # SDK retries are disabled so the wrapper is the only retry loop.
    assert llm._client._api_client._http_options.retry_options.attempts == 1
