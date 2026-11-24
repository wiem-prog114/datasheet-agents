"""Offline Downloader: resolves ``mock://samples/<file>`` URLs to local sample files.

Mimics real-downloader behaviour without network: missing file -> dead link,
non-PDF payload (e.g. an HTML login page) -> rejected, PDF -> copied + hashed.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from adapters.mock_search import MOCK_SCHEME
from domain.models import DownloadResult
from domain.naming import looks_like_pdf


class MockDownloader:
    def __init__(self, samples_dir: Path) -> None:
        self._samples_dir = Path(samples_dir)
        self.downloaded: list[str] = []  # URLs actually fetched

    def download(self, url: str, dest: Path) -> DownloadResult:
        if not url.startswith(MOCK_SCHEME):
            return DownloadResult(url=url, ok=False, error=f"unsupported URL scheme: {url}")
        source = self._samples_dir / url.removeprefix(MOCK_SCHEME)
        if not source.is_file():
            return DownloadResult(url=url, ok=False, error="HTTP 404: not found")

        payload = source.read_bytes()
        self.downloaded.append(url)
        if not looks_like_pdf(payload[:1024]):
            return DownloadResult(
                url=url, ok=False, content_type="text/html", error="not a PDF (HTML page?)"
            )

        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(payload)
        return DownloadResult(
            url=url,
            ok=True,
            file_path=str(dest),
            sha256=hashlib.sha256(payload).hexdigest(),
            size_bytes=len(payload),
            content_type="application/pdf",
        )
