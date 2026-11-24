from pathlib import Path
from typing import Protocol, runtime_checkable

from domain.models import PageContent


@runtime_checkable
class PDFReader(Protocol):
    """Read text and tables from a PDF, page by page (1-based page numbers)."""

    def page_count(self, path: Path) -> int: ...

    def read_pages(self, path: Path) -> list[PageContent]:
        """Return one PageContent per page. Pages with no text layer get ``text=""``
        so the caller can decide to OCR them."""
        ...
