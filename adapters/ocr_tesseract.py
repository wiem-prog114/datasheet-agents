"""OCRProvider implementation using PyMuPDF page rendering and Tesseract (pytesseract)."""

from __future__ import annotations

import logging
import shutil
from pathlib import Path
from types import ModuleType

import pymupdf

DEFAULT_WINDOWS_TESSERACT = Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe")

log = logging.getLogger(__name__)


class OCRError(RuntimeError):
    """Raised when Tesseract is unavailable or fails to OCR a PDF page."""


def load_pytesseract() -> ModuleType:
    """Import ``pytesseract`` only when OCR is actually needed.

    ``pytesseract`` imports pandas at module level and only tolerates a *missing*
    pandas. A pandas that is installed but fails to load (e.g. a DLL blocked by
    Windows Smart App Control) raises ``ImportError``, which previously crashed
    every module importing this adapter (CLI, UI, tests). The failure is now
    reported as ``OCRError`` and OCR is treated as unavailable.
    """
    try:
        import pytesseract
    except ImportError as exc:
        raise OCRError(f"pytesseract could not be imported: {exc}") from exc
    return pytesseract


def resolve_tesseract_cmd(tesseract_cmd: str | Path | None = None) -> str | None:
    """Return the Tesseract executable path from explicit arg, PATH, or default Windows location."""
    if tesseract_cmd is not None:
        candidate = str(tesseract_cmd).strip()
        if candidate and Path(candidate).is_file():
            return candidate
        found = shutil.which(candidate) if candidate else None
        return found
    on_path = shutil.which("tesseract")
    if on_path:
        return on_path
    if DEFAULT_WINDOWS_TESSERACT.is_file():
        return str(DEFAULT_WINDOWS_TESSERACT)
    return None


def parse_ocr_languages(raw: str | None) -> tuple[str, ...]:
    """Parse a comma/plus/space-separated language string into a tuple, defaulting to ('eng',)."""
    if not raw or not raw.strip():
        return ("eng",)
    parts = [p.strip() for p in raw.replace("+", ",").split(",") if p.strip()]
    return tuple(parts) if parts else ("eng",)


class TesseractOCRProvider:
    """``OCRProvider`` rendering PDF pages with PyMuPDF and reading them with Tesseract."""

    def __init__(
        self,
        *,
        tesseract_cmd: str | Path | None = None,
        dpi: int = 250,
    ) -> None:
        self._explicit_cmd = tesseract_cmd
        self.dpi = dpi

    @property
    def tesseract_cmd(self) -> str | None:
        return resolve_tesseract_cmd(self._explicit_cmd)

    def is_available(self) -> bool:
        """True when the Tesseract executable is found and pytesseract can be imported."""
        if self.tesseract_cmd is None:
            return False
        try:
            load_pytesseract()
        except OCRError as exc:
            log.warning("OCR unavailable: %s", exc)
            return False
        return True

    def ocr_page(self, path: Path, page: int, *, languages: tuple[str, ...] = ("eng",)) -> str:
        """Render 1-based ``page`` of ``path`` via PyMuPDF and run Tesseract OCR."""
        cmd = self.tesseract_cmd
        if cmd is None:
            raise OCRError(f"Tesseract binary not found on PATH or at {DEFAULT_WINDOWS_TESSERACT}")
        pdf_path = Path(path)
        if not pdf_path.is_file():
            raise FileNotFoundError(f"PDF file not found: {pdf_path}")
        if page < 1:
            raise ValueError(f"page number must be >= 1, got {page}")

        lang_str = "+".join(languages) if languages else "eng"
        pytesseract = load_pytesseract()  # OCRError with an explicit reason if unusable
        try:
            with pymupdf.open(pdf_path) as doc:
                if page > doc.page_count:
                    raise ValueError(
                        f"page {page} out of range (PDF has {doc.page_count} pages): {pdf_path}"
                    )
                pix = doc[page - 1].get_pixmap(dpi=self.dpi)
                image = pix.pil_image()
            pytesseract.pytesseract.tesseract_cmd = cmd
            text = pytesseract.image_to_string(image, lang=lang_str)
            return text.strip()
        except (FileNotFoundError, ValueError, OCRError):
            raise
        except Exception as exc:
            raise OCRError(
                f"Tesseract OCR failed on {pdf_path} page {page} (lang={lang_str}): {exc}"
            ) from exc
