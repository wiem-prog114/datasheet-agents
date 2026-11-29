"""Tests for the PyMuPDF + pdfplumber PDFReader adapter."""

from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest

from adapters.pdf_reader import PDFReadError, PyMuPDFReader
from domain.models import PageContent
from ports import PDFReader


def _make_pdf_with_table_and_blank_page(dest: Path) -> Path:
    doc = pymupdf.open()

    # Page 1: text + a bordered 2x2 table so pdfplumber extracts it.
    p1 = doc.new_page(width=400, height=300)
    p1.insert_text((40, 40), "Header text")
    for x in (40, 160, 280):
        p1.draw_line((x, 70), (x, 130))
    for y in (70, 100, 130):
        p1.draw_line((40, y), (280, y))
    p1.insert_text((50, 90), "Param")
    p1.insert_text((170, 90), "Value")
    p1.insert_text((50, 120), "Power")
    p1.insert_text((170, 120), "5000 W")

    # Page 2: drawn shape only, no text layer.
    p2 = doc.new_page(width=400, height=300)
    p2.draw_rect(pymupdf.Rect(50, 50, 150, 150))

    doc.save(dest)
    doc.close()
    return dest


def test_satisfies_pdf_reader_port():
    assert isinstance(PyMuPDFReader(), PDFReader)


def test_reads_acme_sample_pdf(samples_dir: Path):
    reader = PyMuPDFReader()
    path = samples_dir / "Acme_SunMax-5000.pdf"

    assert reader.page_count(path) == 1
    pages = reader.read_pages(path)
    assert len(pages) == 1
    [page] = pages
    assert isinstance(page, PageContent)
    assert page.page == 1
    assert "ACME SunMax 5000" in page.text
    assert "Rated AC power: 5000 W" in page.text
    assert page.is_ocr is False
    assert isinstance(page.tables, list)


def test_reads_volta_family_sample_pdf(samples_dir: Path):
    reader = PyMuPDFReader()
    path = samples_dir / "Volta_VT-3000.pdf"

    assert reader.page_count(path) == 1
    [page] = reader.read_pages(path)
    assert page.page == 1
    assert "Volta VT-3000 / VT-4000" in page.text
    assert "Nennleistung AC" in page.text
    assert page.is_ocr is False


def test_one_based_pages_tables_and_empty_text_layer(tmp_path: Path):
    pdf = _make_pdf_with_table_and_blank_page(tmp_path / "mixed.pdf")
    reader = PyMuPDFReader()

    assert reader.page_count(pdf) == 2
    pages = reader.read_pages(pdf)
    assert [p.page for p in pages] == [1, 2]

    assert "Header text" in pages[0].text
    assert pages[0].tables == [[["Param", "Value"], ["Power", "5000 W"]]]
    assert pages[0].is_ocr is False

    assert pages[1].text == ""
    assert pages[1].tables == []
    assert pages[1].is_ocr is False


def test_rejects_disguised_html_and_corrupt_or_missing_files(samples_dir: Path, tmp_path: Path):
    reader = PyMuPDFReader()

    with pytest.raises(FileNotFoundError):
        reader.page_count(tmp_path / "does_not_exist.pdf")
    with pytest.raises(FileNotFoundError):
        reader.read_pages(tmp_path / "does_not_exist.pdf")

    fake_pdf = samples_dir / "Fake_LoginPage.pdf"
    with pytest.raises(PDFReadError):
        reader.page_count(fake_pdf)
    with pytest.raises(PDFReadError):
        reader.read_pages(fake_pdf)

    corrupt = tmp_path / "corrupt.pdf"
    corrupt.write_bytes(b"%PDF-1.7\nnot actually valid pdf content")
    with pytest.raises(PDFReadError):
        reader.read_pages(corrupt)
