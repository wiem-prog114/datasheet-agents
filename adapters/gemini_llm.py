"""Gemini implementation of the LLMProvider port (official ``google-genai`` SDK).

- Model and key come from Settings (env LLM_MODEL / LLM_API_KEY); nothing hardcoded.
- Successful responses are cached on disk, one JSON file per request, keyed by a
  sha256 of (provider, model, prompt, system, json_schema, temperature). The cache
  holds the response only: no API key, no headers.
- Retries: the SDK's own retries are switched OFF (``HttpRetryOptions(attempts=1)``)
  so this wrapper is the only retry loop: bounded attempts, exponential backoff,
  transient errors only (408/429/5xx, timeouts, connection errors).
- Invalid configuration (no model, no key, rejected key, unknown model) raises
  ``LLMConfigError`` immediately and is never retried.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
from pydantic import SecretStr

from config.settings import Settings
from domain.models import LLMResponse

log = logging.getLogger(__name__)

TRANSIENT_HTTP_CODES = frozenset({408, 429, 500, 502, 503, 504})
CACHE_VERSION = 1

_TRANSPORT_ERRORS: tuple[type[BaseException], ...] = (
    TimeoutError,
    ConnectionError,
    httpx.TransportError,
)
try:  # the SDK's HTTP transport (a google-genai dependency)
    import httpx2

    _TRANSPORT_ERRORS += (httpx2.TransportError,)
except ImportError:  # pragma: no cover
    pass


class LLMConfigError(RuntimeError):
    """Missing/invalid LLM configuration or credentials. Never retried."""


class LLMCallError(RuntimeError):
    """The LLM call failed (non-transient error, empty answer, or retries exhausted)."""


class GeminiLLMProvider:
    """``LLMProvider`` backed by Gemini. ``client`` may be injected (tests use a fake)."""

    provider_name = "gemini"

    def __init__(
        self,
        *,
        model: str,
        api_key: SecretStr | None = None,
        cache_dir: Path,
        client: Any | None = None,
        max_attempts: int = 4,
        base_delay: float = 2.0,
        max_delay: float = 60.0,
        timeout_seconds: float = 120.0,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if not model or not model.strip():
            raise LLMConfigError("LLM_MODEL is not set; put a Gemini model name in .env")
        if max_attempts < 1:
            raise LLMConfigError("max_attempts must be >= 1")
        self.model = model.strip()
        self.cache_dir = Path(cache_dir)
        self.max_attempts = max_attempts
        self.base_delay = base_delay
        self.max_delay = max_delay
        self._sleep = sleep
        self._secret = api_key.get_secret_value() if api_key else ""
        self.cache_hits = 0
        self.cache_misses = 0
        if client is None:
            if not self._secret:
                raise LLMConfigError("LLM_API_KEY is not set; put your Gemini key in .env")
            client = self._make_client(timeout_seconds)
        self._client = client

    @classmethod
    def from_settings(cls, settings: Settings, **kwargs: Any) -> GeminiLLMProvider:
        if settings.llm_provider != cls.provider_name:
            raise LLMConfigError(f"LLM_PROVIDER={settings.llm_provider!r} is not 'gemini'")
        return cls(
            model=settings.llm_model,
            api_key=settings.llm_api_key,
            cache_dir=settings.cache_dir / "llm",
            **kwargs,
        )

    def _make_client(self, timeout_seconds: float) -> Any:
        from google import genai
        from google.genai import types

        return genai.Client(
            api_key=self._secret,
            http_options=types.HttpOptions(
                timeout=int(timeout_seconds * 1000),  # milliseconds
                retry_options=types.HttpRetryOptions(attempts=1),  # wrapper owns retries
            ),
        )

    # ------------------------------------------------------------------ cache

    def cache_key(
        self,
        prompt: str,
        system: str | None,
        json_schema: dict[str, Any] | None,
        temperature: float,
    ) -> str:
        payload = {
            "v": CACHE_VERSION,
            "provider": self.provider_name,
            "model": self.model,
            "prompt": prompt,
            "system": system,
            "json_schema": json_schema,
            "temperature": temperature,
        }
        blob = json.dumps(payload, sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()

    def _cache_path(self, key: str) -> Path:
        return self.cache_dir / f"{key}.json"

    def _read_cache(self, key: str) -> LLMResponse | None:
        path = self._cache_path(key)
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            resp = LLMResponse.model_validate(data["response"])
        except (ValueError, KeyError, TypeError):
            log.warning("ignoring corrupt LLM cache file %s", path.name)
            return None
        return resp.model_copy(update={"cached": True})

    def _write_cache(self, key: str, resp: LLMResponse) -> None:
        path = self._cache_path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {"v": CACHE_VERSION, "model": self.model, "response": resp.model_dump()}
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)  # atomic: a crash never leaves a half-written entry

    # ------------------------------------------------------------------- call

    def complete(
        self,
        prompt: str,
        *,
        system: str | None = None,
        json_schema: dict[str, Any] | None = None,
        temperature: float = 0.0,
    ) -> LLMResponse:
        key = self.cache_key(prompt, system, json_schema, temperature)
        hit = self._read_cache(key)
        if hit is not None:
            self.cache_hits += 1
            return hit
        self.cache_misses += 1

        config: dict[str, Any] = {"temperature": temperature}
        if system:
            config["system_instruction"] = system
        if json_schema is not None:
            config["response_mime_type"] = "application/json"
            config["response_json_schema"] = json_schema

        for attempt in range(1, self.max_attempts + 1):
            try:
                raw = self._client.models.generate_content(
                    model=self.model, contents=prompt, config=config
                )
            except Exception as exc:  # classified below; unknown errors propagate
                kind = self._classify(exc)
                if kind == "config":
                    raise LLMConfigError(self._describe(exc)) from None
                if kind == "fatal":
                    raise LLMCallError(f"Gemini call failed: {self._describe(exc)}") from None
                if kind == "unknown":
                    raise
                if attempt == self.max_attempts:
                    raise LLMCallError(
                        f"Gemini call failed after {attempt} attempts: {self._describe(exc)}"
                    ) from None
                delay = min(self.max_delay, self.base_delay * 2 ** (attempt - 1))
                log.warning(
                    "Gemini transient error (%s), attempt %d/%d, retry in %.1fs",
                    self._describe(exc),
                    attempt,
                    self.max_attempts,
                    delay,
                )
                self._sleep(delay)
                continue

            resp = self._to_response(raw)
            self._write_cache(key, resp)
            return resp
        raise AssertionError("unreachable")  # pragma: no cover

    def _to_response(self, raw: Any) -> LLMResponse:
        text = getattr(raw, "text", None)
        if not text:
            raise LLMCallError("Gemini returned an empty answer (blocked or no candidates)")
        usage = getattr(raw, "usage_metadata", None)
        return LLMResponse(
            text=text,
            model=self.model,
            tokens_in=getattr(usage, "prompt_token_count", None) or 0,
            tokens_out=getattr(usage, "candidates_token_count", None) or 0,
        )

    # ----------------------------------------------------------------- errors

    @staticmethod
    def _classify(exc: BaseException) -> str:
        """'transient' (retry), 'config' (bad key/model), 'fatal' (other API error),
        or 'unknown' (not an API/transport error: let it propagate as a bug)."""
        if isinstance(exc, _TRANSPORT_ERRORS):
            return "transient"
        code = getattr(exc, "code", None)
        if not isinstance(code, int):
            return "unknown"
        if code in TRANSIENT_HTTP_CODES:
            return "transient"
        status = str(getattr(exc, "status", "") or "")
        message = str(getattr(exc, "message", "") or "")
        if code in (401, 403, 404) or "API_KEY" in status or "API key" in message:
            return "config"
        return "fatal"

    def _describe(self, exc: BaseException) -> str:
        code = getattr(exc, "code", None)
        if isinstance(code, int):
            status = getattr(exc, "status", "") or ""
            message = getattr(exc, "message", "") or ""
            text = f"HTTP {code} {status}: {message}".strip()
            if code in (401, 403) or "API key" in text:
                text += " (check LLM_API_KEY)"
            elif code == 404:
                text += f" (check LLM_MODEL={self.model!r})"
        else:
            text = f"{type(exc).__name__}: {exc}"
        if self._secret:
            text = text.replace(self._secret, "***")
        return text[:500]
