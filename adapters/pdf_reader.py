"""PDFReader implementation: PyMuPDF for page text, pdfplumber for tables."""

from __future__ import annotations

from pathlib import Path

import pdfplumber
import pymupdf

from domain.models import PageContent
from domain.naming import looks_like_pdf


class PDFReadError(RuntimeError):
    """Raised when a file cannot be opened or parsed as a valid PDF."""


def _validate_pdf_path(path: Path) -> Path:
    pdf_path = Path(path)
    if not pdf_path.is_file():
        raise FileNotFoundError(f"PDF file not found: {pdf_path}")
    with pdf_path.open("rb") as fh:
        head = fh.read(1024)
    if not looks_like_pdf(head):
        raise PDFReadError(f"not a valid PDF (missing %PDF- header): {pdf_path}")
    return pdf_path


def _normalize_tables(
    raw_tables: list[list[list[str | None]]] | None,
) -> list[list[list[str | None]]]:
    if not raw_tables:
        return []
    return [
        [[None if cell is None else str(cell) for cell in row] for row in table]
        for table in raw_tables
    ]


class PyMuPDFReader:
    """``PDFReader`` using PyMuPDF for text/page count and pdfplumber for tables."""

    def page_count(self, path: Path) -> int:
        pdf_path = _validate_pdf_path(path)
        try:
            with pymupdf.open(pdf_path) as doc:
                if not doc.is_pdf:
                    raise PDFReadError(f"not a valid PDF document: {pdf_path}")
                return int(doc.page_count)
        except PDFReadError:
            raise
        except Exception as exc:
            raise PDFReadError(f"failed to read PDF {pdf_path}: {exc}") from exc

    def read_pages(self, path: Path) -> list[PageContent]:
        pdf_path = _validate_pdf_path(path)
        pages: list[PageContent] = []
        try:
            with pymupdf.open(pdf_path) as doc:
                if not doc.is_pdf:
                    raise PDFReadError(f"not a valid PDF document: {pdf_path}")
                plumber_pages: list = []
                plumber_doc = None
                try:
                    plumber_doc = pdfplumber.open(pdf_path)
                    plumber_pages = list(plumber_doc.pages)
                except Exception:
                    plumber_pages = []
                try:
                    for page_num, mupdf_page in enumerate(doc, start=1):
                        raw_text = mupdf_page.get_text("text")
                        text = raw_text if raw_text.strip() else ""
                        tables: list[list[list[str | None]]] = []
                        if page_num - 1 < len(plumber_pages):
                            # A single bad table or missing plumber page must not crash
                            # the whole PDF; keep the page text.
                            try:
                                tables = _normalize_tables(
                                    plumber_pages[page_num - 1].extract_tables()
                                )
                            except Exception:
                                tables = []
                        pages.append(
                            PageContent(page=page_num, text=text, tables=tables, is_ocr=False)
                        )
                finally:
                    if plumber_doc is not None:
                        plumber_doc.close()
        except PDFReadError:
            raise
        except Exception as exc:
            raise PDFReadError(f"failed to read PDF {pdf_path}: {exc}") from exc
        return pages
