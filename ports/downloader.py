from pathlib import Path
from typing import Protocol, runtime_checkable

from domain.models import DownloadResult


@runtime_checkable
class Downloader(Protocol):
    """Fetch one URL to disk politely (per-domain delay, User-Agent, robots.txt).

    Must verify the payload is a real PDF (``%PDF`` magic bytes) and never raise
    for expected failures (dead link, HTML/captcha page): return
    ``DownloadResult(ok=False, error=...)`` instead.
    """

    def download(self, url: str, dest: Path) -> DownloadResult:
        """Save the file at ``dest`` (full target path) and return its metadata."""
        ...
