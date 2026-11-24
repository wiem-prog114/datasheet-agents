"""Polite HTTP Downloader (httpx): per-domain delay, User-Agent, robots.txt,
bounded retries with exponential backoff, PDF magic-byte check, size cap.

Expected failures (dead link, 403, HTML/captcha/login page, robots disallow)
return ``DownloadResult(ok=False, error=...)``; they never raise.
"""

from __future__ import annotations

import hashlib
import time
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import httpx

from domain.models import DownloadResult
from domain.naming import looks_like_pdf

DEFAULT_USER_AGENT = "datasheet-agents/0.1 (student research project; polite crawler)"
_RETRY_STATUS = {429, 500, 502, 503, 504}


class HttpDownloader:
    def __init__(
        self,
        *,
        delay_seconds: float = 2.0,
        user_agent: str = DEFAULT_USER_AGENT,
        timeout: float = 30.0,
        max_retries: int = 2,
        backoff_seconds: float = 2.0,
        max_bytes: int = 50 * 1024 * 1024,
        respect_robots: bool = True,
        client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.delay_seconds = delay_seconds
        self.user_agent = user_agent
        self.max_retries = max_retries
        self.backoff_seconds = backoff_seconds
        self.max_bytes = max_bytes
        self.respect_robots = respect_robots
        self._client = client or httpx.Client(timeout=timeout, follow_redirects=True)
        self._client.headers["User-Agent"] = user_agent
        self._sleep = sleep
        self._clock = clock
        self._last_hit: dict[str, float] = {}
        self._robots: dict[str, RobotFileParser | None] = {}

    def close(self) -> None:
        self._client.close()

    # -- Downloader port ----------------------------------------------------

    def download(self, url: str, dest: Path) -> DownloadResult:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return DownloadResult(url=url, ok=False, error=f"unsupported URL: {url}")
        if self.respect_robots and not self._robots_allows(url):
            return DownloadResult(url=url, ok=False, error="disallowed by robots.txt")

        last_error = "unknown error"
        for attempt in range(self.max_retries + 1):
            if attempt:
                self._sleep(self.backoff_seconds * 2 ** (attempt - 1))
            try:
                result, retryable = self._fetch(url, Path(dest))
            except httpx.HTTPError as exc:
                last_error, retryable, result = f"{type(exc).__name__}: {exc}", True, None
            if result is not None and (result.ok or not retryable):
                return result
            if result is not None:
                last_error = result.error or last_error
            if not retryable:
                break
        return DownloadResult(url=url, ok=False, error=last_error)

    # -- internals ----------------------------------------------------------

    def _wait_turn(self, host: str) -> None:
        last = self._last_hit.get(host)
        if last is not None:
            remaining = self.delay_seconds - (self._clock() - last)
            if remaining > 0:
                self._sleep(remaining)
        self._last_hit[host] = self._clock()

    def _robots_allows(self, url: str) -> bool:
        parsed = urlparse(url)
        base = f"{parsed.scheme}://{parsed.netloc}"
        if base not in self._robots:
            parser: RobotFileParser | None = RobotFileParser()
            try:
                self._wait_turn(parsed.netloc)
                resp = self._client.get(f"{base}/robots.txt")
                if resp.status_code in (401, 403):
                    parser.disallow_all = True
                elif resp.status_code >= 400:
                    parser = None  # no robots.txt -> everything allowed
                else:
                    parser.parse(resp.text.splitlines())
            except httpx.HTTPError:
                parser = None  # unreachable robots.txt: the download itself will tell
            self._robots[base] = parser
        rp = self._robots[base]
        return rp is None or rp.can_fetch(self.user_agent, url)

    def _fetch(self, url: str, dest: Path) -> tuple[DownloadResult, bool]:
        """Return (result, retryable)."""
        self._wait_turn(urlparse(url).netloc)
        with self._client.stream("GET", url) as resp:
            ctype = resp.headers.get("content-type", "").split(";")[0].strip() or None
            if resp.status_code >= 400:
                err = f"HTTP {resp.status_code}"
                return DownloadResult(
                    url=url, ok=False, content_type=ctype, error=err
                ), resp.status_code in _RETRY_STATUS

            chunks, size = [], 0
            for chunk in resp.iter_bytes():
                size += len(chunk)
                if size > self.max_bytes:
                    err = f"file larger than {self.max_bytes} bytes"
                    return DownloadResult(url=url, ok=False, content_type=ctype, error=err), False
                chunks.append(chunk)
        payload = b"".join(chunks)
        if not looks_like_pdf(payload[:1024]):
            kind = "HTML page (login/captcha?)" if b"<html" in payload[:2048].lower() else ctype
            err = f"not a PDF: {kind}"
            return DownloadResult(url=url, ok=False, content_type=ctype, error=err), False

        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".part")
        tmp.write_bytes(payload)
        tmp.replace(dest)
        return DownloadResult(
            url=str(resp.url),
            ok=True,
            file_path=str(dest),
            sha256=hashlib.sha256(payload).hexdigest(),
            size_bytes=len(payload),
            content_type=ctype or "application/pdf",
        ), False
