from pathlib import Path

import httpx
import pytest

from adapters.http_downloader import HttpDownloader
from adapters.mock_downloader import MockDownloader
from agents.download import DownloadAgent
from domain import CleanedModel, DatasheetCandidate
from ports import Downloader

PDF = b"%PDF-1.4\n% test\n%%EOF\n"


def _model(model="SunMax 5000", man="Acme"):
    mid = f"{man.lower()}__{model.lower().replace(' ', '-')}"
    return CleanedModel(model_id=mid, manufacturer=man, model=model, source_row=1)


def _c(url):
    return DatasheetCandidate(url=url)


# ------------------------------------------------------------------ DownloadAgent


def test_falls_through_to_next_candidate_and_names_file(samples_dir, tmp_path):
    agent = DownloadAgent(MockDownloader(samples_dir), tmp_path / "pdfs")
    out = agent.run(
        _model(),
        [_c("mock://samples/Fake_LoginPage.pdf"), _c("mock://samples/Acme_SunMax-5000.pdf")],
    )
    assert out.ok and Path(out.result.file_path).name == "Acme_SunMax-5000.pdf"
    assert out.result.model_ids == ("acme__sunmax-5000",)
    assert len(out.errors) == 1 and "not a PDF" in out.errors[0]


def test_all_candidates_fail(samples_dir, tmp_path):
    agent = DownloadAgent(MockDownloader(samples_dir), tmp_path, max_candidates=2)
    out = agent.run(_model(), [_c("mock://samples/x.pdf"), _c("mock://samples/y.pdf"), _c("z")])
    assert not out.ok and len(out.errors) == 2
    assert not agent.run(_model(), []).ok


def test_existing_file_is_not_downloaded_again(samples_dir, tmp_path):
    dl = MockDownloader(samples_dir)
    agent = DownloadAgent(dl, tmp_path)
    cands = [_c("mock://samples/Acme_SunMax-5000.pdf")]
    agent.run(_model(), cands)
    second = DownloadAgent(dl, tmp_path).run(_model(), cands)
    assert second.ok and second.reused_existing and len(dl.downloaded) == 1


def test_shared_datasheet_dedup_by_hash(samples_dir, tmp_path):
    agent = DownloadAgent(MockDownloader(samples_dir), tmp_path)
    url = [_c("mock://samples/Volta_VT-3000.pdf")]
    a = agent.run(_model("VT-3000", "Volta"), url)
    b = agent.run(_model("VT-4000", "Volta"), url)
    assert b.duplicate_of == a.result.file_path == b.result.file_path
    assert not (tmp_path / "Volta_VT-4000.pdf").exists()


# ----------------------------------------------------------------- HttpDownloader


class Clock:
    def __init__(self):
        self.now = 0.0
        self.sleeps: list[float] = []

    def sleep(self, s):
        self.sleeps.append(s)
        self.now += s

    def __call__(self):
        return self.now


def _http(handler, **kw):
    clock = Clock()
    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)
    opts = dict(client=client, sleep=clock.sleep, clock=clock, delay_seconds=2.0)
    return HttpDownloader(**(opts | kw)), clock


def _routes(routes):
    seen = []

    def handler(req: httpx.Request):
        seen.append((req.url.path, req.headers.get("user-agent")))
        status, body, ctype = routes.get(req.url.path, (404, b"", "text/plain"))
        if callable(status):
            status, body, ctype = status()
        return httpx.Response(status, content=body, headers={"content-type": ctype})

    return handler, seen


def test_http_downloads_pdf_politely(tmp_path):
    handler, seen = _routes(
        {
            "/robots.txt": (200, b"User-agent: *\nDisallow: /private/\n", "text/plain"),
            "/a.pdf": (200, PDF, "application/pdf"),
            "/b.pdf": (200, PDF, "application/pdf"),
        }
    )
    dl, clock = _http(handler)
    assert isinstance(dl, Downloader)
    res = dl.download("https://acme.test/a.pdf", tmp_path / "a.pdf")
    assert res.ok and (tmp_path / "a.pdf").read_bytes() == PDF and res.sha256
    dl.download("https://acme.test/b.pdf", tmp_path / "b.pdf")
    assert clock.sleeps == [2.0, 2.0]  # per-domain delay between consecutive requests
    assert [p for p, _ in seen].count("/robots.txt") == 1  # robots cached per host
    assert all(ua and "datasheet-agents" in ua for _, ua in seen)

    blocked = dl.download("https://acme.test/private/c.pdf", tmp_path / "c.pdf")
    assert not blocked.ok and "robots" in blocked.error


@pytest.mark.parametrize(
    ("route", "error"),
    [
        ((200, b"<html><body>captcha</body></html>", "text/html"), "not a PDF: HTML"),
        ((404, b"", "text/html"), "HTTP 404"),
        ((403, b"", "text/html"), "HTTP 403"),
    ],
)
def test_http_expected_failures_do_not_raise(tmp_path, route, error):
    handler, seen = _routes({"/x.pdf": route})
    dl, _ = _http(handler)
    res = dl.download("https://acme.test/x.pdf", tmp_path / "x.pdf")
    assert not res.ok and error in res.error and not (tmp_path / "x.pdf").exists()
    assert [p for p, _ in seen].count("/x.pdf") == 1  # not retried


def test_http_retries_transient_errors_with_backoff(tmp_path):
    answers = iter(
        [(503, b"", "text/plain"), (429, b"", "text/plain"), (200, PDF, "application/pdf")]
    )
    handler, _ = _routes({"/x.pdf": (lambda: next(answers), None, None)})
    dl, clock = _http(handler, delay_seconds=0.0, backoff_seconds=1.0, max_retries=2)
    assert dl.download("https://acme.test/x.pdf", tmp_path / "x.pdf").ok
    assert clock.sleeps == [1.0, 2.0]


def test_http_size_cap_and_bad_scheme(tmp_path):
    handler, _ = _routes({"/big.pdf": (200, PDF + b"0" * 100, "application/pdf")})
    dl, _ = _http(handler, max_bytes=50)
    assert "larger than" in dl.download("https://a.test/big.pdf", tmp_path / "b.pdf").error
    assert not dl.download("ftp://a.test/x.pdf", tmp_path / "x.pdf").ok


def test_http_connection_error_is_reported(tmp_path):
    def handler(req):
        raise httpx.ConnectError("dns failure")

    dl, _ = _http(handler, max_retries=1)
    res = dl.download("https://dead.test/x.pdf", tmp_path / "x.pdf")
    assert not res.ok and "ConnectError" in res.error
