from pathlib import Path
from typing import Protocol, runtime_checkable


@runtime_checkable
class OCRProvider(Protocol):
    """OCR fallback for scanned pages."""

    def ocr_page(self, path: Path, page: int, *, languages: tuple[str, ...] = ("eng",)) -> str:
        """Return recognized text of 1-based ``page`` of the PDF at ``path``."""
        ...
