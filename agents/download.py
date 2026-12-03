"""DownloadAgent (Person A) — NO LLM.

Tries direct-PDF URLs first, preserving rank within each group, through the
Downloader port (which owns politeness: delay, User-Agent, robots.txt, PDF check). This agent:
- names the file ``Manufacturer_Model.pdf`` in the PDF folder,
- skips the download when the file for this model already exists (idempotent),
- de-duplicates shared datasheets by sha256 (keeps the first copy, points to it),
- records URL, date, hash and every failed attempt.
"""

from __future__ import annotations

import hashlib
import time
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

from domain.models import CleanedModel, DatasheetCandidate, DownloadResult
from domain.naming import datasheet_filename, looks_like_pdf
from ports.downloader import Downloader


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
    ) -> None:
        if max_candidates < 1:
            raise ValueError("max_candidates must be at least 1")
        self.downloader = downloader
        self.pdf_dir = Path(pdf_dir)
        self.known_hashes: dict[str, str] = dict(known_hashes or {})  # sha256 -> file path
        self.max_candidates = max_candidates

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
        # Stable sort: retain the search ranking within PDF and non-PDF groups.
        ordered = sorted(
            candidates, key=lambda c: not urlsplit(c.url).path.lower().endswith(".pdf")
        )
        for cand in ordered[: self.max_candidates]:
            res = self.downloader.download(cand.url, dest)
            if not res.ok:
                errors.append(f"{cand.url}: {res.error}")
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
