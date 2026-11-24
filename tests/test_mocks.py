import hashlib
from pathlib import Path

from adapters.mock_downloader import MockDownloader
from adapters.mock_search import MockSearchProvider
from domain import DatasheetCandidate
from domain.naming import datasheet_filename
from ports import Downloader, SearchProvider


def test_mocks_implement_ports(samples_dir: Path):
    assert isinstance(MockSearchProvider(samples_dir), SearchProvider)
    assert isinstance(MockDownloader(samples_dir), Downloader)


def test_mock_search_matches_manufacturer_and_model(samples_dir: Path):
    search = MockSearchProvider(samples_dir)
    [hit] = search.search("Acme SunMax 5000 datasheet pdf")
    assert hit.url == "mock://samples/Acme_SunMax-5000.pdf"
    assert hit.score is None  # ranking is the SearchAgent's job
    assert search.search("Acme Unknown 9") == []
    assert search.search("SunMax 5000") == []  # manufacturer required
    assert search.queries == ["Acme SunMax 5000 datasheet pdf", "Acme Unknown 9", "SunMax 5000"]


def test_mock_search_fixtures_take_precedence(samples_dir: Path):
    canned = [DatasheetCandidate(url=f"mock://samples/x{i}.pdf") for i in range(5)]
    search = MockSearchProvider(samples_dir, fixtures={"q": canned})
    assert search.search("q", max_results=2) == canned[:2]


def test_mock_download_pdf(samples_dir: Path, tmp_path: Path):
    dest = tmp_path / "pdfs" / datasheet_filename("Acme", "SunMax 5000")
    res = MockDownloader(samples_dir).download("mock://samples/Acme_SunMax-5000.pdf", dest)
    assert res.ok and Path(res.file_path) == dest and dest.read_bytes().startswith(b"%PDF-")
    assert res.sha256 == hashlib.sha256(dest.read_bytes()).hexdigest()
    assert res.size_bytes == dest.stat().st_size and res.error is None


def test_mock_download_rejects_html_and_dead_links(samples_dir: Path, tmp_path: Path):
    dl = MockDownloader(samples_dir)
    html = dl.download("mock://samples/Fake_LoginPage.pdf", tmp_path / "f.pdf")
    assert not html.ok and "not a PDF" in html.error and not (tmp_path / "f.pdf").exists()
    dead = dl.download("mock://samples/missing.pdf", tmp_path / "m.pdf")
    assert not dead.ok and "404" in dead.error
    assert not dl.download("https://example.com/a.pdf", tmp_path / "e.pdf").ok


def test_shared_family_datasheet_dedups_by_hash(samples_dir: Path, tmp_path: Path):
    dl = MockDownloader(samples_dir)
    url = "mock://samples/Volta_VT-3000.pdf"
    a = dl.download(url, tmp_path / "Volta_VT-3000.pdf")
    b = dl.download(url, tmp_path / "Volta_VT-4000.pdf")
    assert a.sha256 == b.sha256  # DownloadAgent can detect the shared datasheet
