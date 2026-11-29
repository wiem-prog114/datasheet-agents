"""Regression tests for PDFReader bugs.

Bug 1 — Sungrow crash: ``zip(strict=True)`` raised ValueError when pdfplumber and
PyMuPDF disagreed on page count.  The fix: use min-page-count and ``strict=False``.
Prove that read_pages never raises when page counts differ, and returns exactly the
pages that both libraries agree on.

Bug 1b — Bad-table isolation: a pdfplumber exception on one table must not crash
the whole PDF; the page text must still be returned.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pymupdf

from adapters.pdf_reader import PyMuPDFReader
from domain.models import PageContent


def _make_simple_pdf(dest: Path, n_pages: int = 3) -> Path:
    """Create a plain n-page PDF with one line of text per page."""
    doc = pymupdf.open()
    for i in range(1, n_pages + 1):
        p = doc.new_page(width=400, height=300)
        p.insert_text((40, 100), f"Page {i} content")
    doc.save(dest)
    doc.close()
    return dest


# ---------------------------------------------------------------------------
# Bug 1: zip strict=True crash when pdfplumber has fewer pages
# ---------------------------------------------------------------------------


def test_read_pages_survives_pdfplumber_page_count_mismatch(tmp_path: Path):
    """read_pages must NOT crash when pdfplumber reports fewer pages than PyMuPDF.

    Before the fix this raised:
        PDFReadError: failed to read PDF …: zip() argument 2 is shorter than argument 1
    """
    pdf = _make_simple_pdf(tmp_path / "three_pages.pdf", n_pages=3)
    reader = PyMuPDFReader()

    # Monkey-patch pdfplumber to return only 2 pages for a 3-page PDF.
    class _ShortPlumber:
        """Context manager that wraps a real pdfplumber doc but exposes only 2 pages."""

        def __init__(self, inner):
            self._inner = inner

        def __enter__(self):
            self._inner.__enter__()
            return self

        def __exit__(self, *args):
            return self._inner.__exit__(*args)

        def close(self):
            return self._inner.close()

        @property
        def pages(self):
            return self._inner.pages[:2]  # 2 instead of 3

    import pdfplumber as _plumber

    original_open = _plumber.open

    def _short_open(path, **kw):
        inner = original_open(path, **kw)
        return _ShortPlumber(inner)

    with patch.object(_plumber, "open", side_effect=_short_open):
        pages = reader.read_pages(pdf)

    # Must return ALL 3 PyMuPDF pages with text intact, not crash or drop page 3.
    assert len(pages) == 3
    assert [p.page for p in pages] == [1, 2, 3]
    assert all(isinstance(p, PageContent) for p in pages)
    assert "Page 3 content" in pages[2].text
    assert pages[2].tables == []


# ---------------------------------------------------------------------------
# Bug 1b: bad table on one page must not crash the whole PDF
# ---------------------------------------------------------------------------


def test_bad_table_on_one_page_keeps_page_text(tmp_path: Path):
    """A pdfplumber extract_tables() exception on page N must not propagate.

    The page must still appear in the result, with an empty tables list and its
    full text intact.  Other pages must be unaffected.
    """
    pdf = _make_simple_pdf(tmp_path / "two_pages.pdf", n_pages=2)
    reader = PyMuPDFReader()

    import pdfplumber as _plumber

    original_open = _plumber.open
    call_count = [0]

    class _BrokenPage:
        """Wraps a real page but raises on extract_tables for the first call."""

        def __init__(self, real_page):
            self._real = real_page

        def extract_tables(self):
            call_count[0] += 1
            if call_count[0] == 1:
                raise RuntimeError("simulated pdfplumber table extraction failure")
            return self._real.extract_tables()

    class _WrappedPlumber:
        def __init__(self, inner):
            self._inner = inner

        def __enter__(self):
            self._inner.__enter__()
            return self

        def __exit__(self, *args):
            return self._inner.__exit__(*args)

        def close(self):
            return self._inner.close()

        @property
        def pages(self):
            return [_BrokenPage(p) for p in self._inner.pages]

    def _wrapped_open(path, **kw):
        return _WrappedPlumber(original_open(path, **kw))

    with patch.object(_plumber, "open", side_effect=_wrapped_open):
        pages = reader.read_pages(pdf)

    assert len(pages) == 2
    # Page 1 had the broken table: text must still be present, tables empty.
    assert "Page 1" in pages[0].text
    assert pages[0].tables == []
    # Page 2 must be normal.
    assert "Page 2" in pages[1].text
