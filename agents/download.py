"""DownloadAgent (Person A) — NO LLM.

Candidate order is a stable grouping: official domain AND direct PDF first, then
direct PDF, then the rest, with aggregators always last; the search ranking is
preserved inside each group. Downloads go through the Downloader port (which owns
politeness: delay, User-Agent, robots.txt, PDF check). This agent:
- names the file ``Manufacturer_Model.pdf`` in the PDF folder,
- skips the download when the file for this model already exists (idempotent),
- de-duplicates shared datasheets by sha256 (keeps the first copy, points to it),
- records URL, date, hash and every failed attempt,
- stops trying one host for this attempt after robots.txt / 403 / 429 / not-a-PDF.
"""

from __future__ import annotations

import hashlib
import time
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

from agents.sources import SourceRules, host_of
from domain.models import CleanedModel, DatasheetCandidate, DownloadResult
from domain.naming import datasheet_filename, looks_like_pdf
from ports.downloader import Downloader

# Host-level failures: another URL on the same host is very unlikely to work in
# the same attempt, so skip it and spend the candidate budget on other hosts.
_CIRCUIT_BREAKERS = ("robots", "http 403", "http 429", "not a pdf")


class DownloadOutput(BaseModel):
    model_config = ConfigDict(frozen=True)

    model_id: str
    result: DownloadResult | None  # None = no candidate worked
    duplicate_of: str | None = Field(
        default=None, description="Existing file with identical content, if deduplicated"
    )
    reused_existing: bool = False
    errors: list[str] = Field(default_factory=list)
    latency_s: float = 0.0

    @property
    def ok(self) -> bool:
        return self.result is not None and self.result.ok


class DownloadAgent:
    name = "download"

    def __init__(
        self,
        downloader: Downloader,
        pdf_dir: Path,
        *,
        known_hashes: dict[str, str] | None = None,
        max_candidates: int = 6,
        sources: SourceRules | None = None,
    ) -> None:
        if max_candidates < 1:
            raise ValueError("max_candidates must be at least 1")
        self.downloader = downloader
        self.pdf_dir = Path(pdf_dir)
        self.known_hashes: dict[str, str] = dict(known_hashes or {})  # sha256 -> file path
        self.max_candidates = max_candidates
        self.sources = sources

    def run(self, model: CleanedModel, candidates: list[DatasheetCandidate]) -> DownloadOutput:
        start = time.perf_counter()
        dest = self.pdf_dir / datasheet_filename(model.manufacturer, model.model)

        def done(**kw) -> DownloadOutput:
            return DownloadOutput(
                model_id=model.model_id, latency_s=round(time.perf_counter() - start, 4), **kw
            )

        reused = self._reuse_existing(model, dest, candidates)
        if reused is not None:
            return done(result=reused, reused_existing=True)

        errors: list[str] = []
        ordered = sorted(candidates, key=lambda c: self._order_key(model, c))
        blocked: dict[str, str] = {}  # host -> reason it failed during this attempt
        attempts = 0
        for cand in ordered:
            host = self._http_host(cand.url)
            if host and host in blocked:
                errors.append(
                    f"{cand.url}: skipped, host {host} already failed in this attempt "
                    f"({blocked[host]})"
                )
                continue
            if attempts >= self.max_candidates:
                break
            attempts += 1
            res = self.downloader.download(cand.url, dest)
            if not res.ok:
                error = res.error or "unknown error"
                errors.append(f"{cand.url}: {error}")
                if host and self._breaks_circuit(error):
                    blocked[host] = error
                continue
            res = res.model_copy(update={"model_ids": (model.model_id,)})
            existing = self.known_hashes.get(res.sha256 or "")
            if existing and Path(existing).resolve() != dest.resolve() and Path(existing).exists():
                dest.unlink(missing_ok=True)  # identical datasheet already on disk
                res = res.model_copy(update={"file_path": existing})
                return done(result=res, duplicate_of=existing, errors=errors)
            self.known_hashes[res.sha256 or ""] = str(dest)
            return done(result=res, errors=errors)

        if not candidates:
            errors.append("no candidates to download")
        return done(result=None, errors=errors)

    def _order_key(self, model: CleanedModel, cand: DatasheetCandidate) -> tuple[int, int]:
        """Stable grouping: official+PDF, PDF, rest; aggregators always last."""
        is_pdf = urlsplit(cand.url).path.lower().endswith(".pdf")
        host = host_of(cand.url) or cand.domain
        if self.sources is not None:
            if self.sources.is_aggregator(host):
                return (3, 0)
            if self.sources.is_official(model.manufacturer, host) and is_pdf:
                return (0, 0)
        if is_pdf:
            return (1, 0)
        return (2, 0)

    @staticmethod
    def _http_host(url: str) -> str:
        """Only real HTTP hosts get a circuit breaker (mock:// has no host limits)."""
        parsed = urlsplit(url)
        if parsed.scheme not in ("http", "https"):
            return ""
        return (parsed.hostname or "").lower()

    @staticmethod
    def _breaks_circuit(error: str) -> bool:
        text = (error or "").lower()
        return any(marker in text for marker in _CIRCUIT_BREAKERS)

    def _reuse_existing(
        self, model: CleanedModel, dest: Path, candidates: list[DatasheetCandidate]
    ) -> DownloadResult | None:
        """A valid PDF already at ``dest`` (earlier run) is not downloaded again."""
        if not dest.is_file():
            return None
        data = dest.read_bytes()
        if not looks_like_pdf(data[:1024]):
            return None
        sha = hashlib.sha256(data).hexdigest()
        self.known_hashes.setdefault(sha, str(dest))
        return DownloadResult(
            url=candidates[0].url if candidates else "",
            ok=True,
            file_path=str(dest),
            sha256=sha,
            size_bytes=len(data),
            content_type="application/pdf",
            model_ids=(model.model_id,),
        )
