"""Official-source rules: loader, heuristic ranking, download order, circuit breaker.

All tests use fakes or temporary YAML files; no network or real downloads.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from unittest.mock import Mock

import pytest

from adapters.sources_loader import SourcesError, load_sources
from agents.cleaning import slug
from agents.download import DownloadAgent
from agents.search import SearchAgent, heuristic_score
from config import DEFAULT_SOURCES_PATH
from config.settings import Settings
from domain import CleanedModel, DatasheetCandidate, DownloadResult

PDF = b"%PDF-1.4\n% test\n%%EOF\n"

RULES_YAML = """
official_domains:
  STMicroelectronics:
    - st.com
  Texas Instruments:
    - ti.com
  Acme:
    - acme.test
aliases:
  ST: STMicroelectronics
  TI: Texas Instruments
aggregator_domains:
  - alldatasheet
  - octopart.com
"""


def _model(model="STM32F407", manufacturer="STMicroelectronics") -> CleanedModel:
    return CleanedModel(
        model_id=f"{slug(manufacturer)}__{slug(model)}",
        manufacturer=manufacturer,
        model=model,
        source_row=1,
    )


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "sources.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def _rules(tmp_path: Path):
    return load_sources(_write(tmp_path, RULES_YAML))


def _fail_all():
    downloader = Mock()
    downloader.download.side_effect = lambda url, dest: DownloadResult(
        url=url, ok=False, error="HTTP 404"
    )
    return downloader


# ------------------------------------------------------------------------ loader


def test_default_sources_file_is_configured_and_valid():
    settings = Settings()
    assert settings.sources_path == DEFAULT_SOURCES_PATH
    rules = load_sources(settings.sources_path)
    assert rules is not None
    assert rules.is_official("STMicroelectronics", "www.st.com")
    assert rules.is_official("Texas Instruments", "www.ti.com")
    assert rules.is_aggregator("www.alldatasheet.com")
    assert rules.is_aggregator("alldatasheet.net")  # entry without a dot = every TLD


def test_sources_path_can_be_overridden_by_environment():
    settings = Settings.from_env({"SOURCES_PATH": "custom/sources.yaml"})
    assert settings.sources_path == Path("custom/sources.yaml")


def test_aliases_use_the_cleaning_normalization(tmp_path):
    rules = _rules(tmp_path)
    assert rules is not None
    assert rules.official_for("ST") == ("st.com",)
    assert rules.official_for("st microelectronics") == ()
    assert rules.is_official("TI", "www.ti.com")


def test_missing_sources_file_keeps_current_behavior(tmp_path):
    assert load_sources(tmp_path / "missing.yaml") is None
    model = _model()
    candidate = DatasheetCandidate(url="https://www.st.com/product")
    plain, reason = heuristic_score(model, candidate)
    assert plain == 0.0 and "official" not in reason

    class Fixed:
        def search(self, query, *, max_results=10):
            return [candidate]

    out = SearchAgent(Fixed(), sources=None).run(model)
    assert out.candidates[0].score == 0.0


@pytest.mark.parametrize(
    ("text", "needle"),
    [
        ("- just\n- a list\n", "top level must be a mapping"),
        ("official_domains:\n  STMicroelectronics: st.com\n", "non-empty list"),
        (
            "official_domains:\n  STMicroelectronics:\n    - https://st.com\n",
            "bare hostname",
        ),
        (
            "official_domains:\n  STMicroelectronics:\n    - st.com\naliases:\n  ST: Unknown\n",
            "unknown manufacturer",
        ),
        (
            "official_domains:\n  STMicroelectronics:\n    - st.com\nunexpected: 1\n",
            "unknown key",
        ),
        ("official_domains: [unclosed\n", "invalid YAML"),
    ],
)
def test_invalid_sources_file_raises_a_clear_error(tmp_path, text, needle):
    path = _write(tmp_path, text)
    with pytest.raises(SourcesError) as exc:
        load_sources(path)
    assert needle in str(exc.value)
    assert str(path) in str(exc.value)


# ---------------------------------------------------------------- search heuristic


def test_official_domain_beats_aggregator(tmp_path):
    rules = _rules(tmp_path)
    model = _model()
    official = DatasheetCandidate(
        url="https://www.st.com/resource/en/datasheet/stm32f407.pdf",
        title="STM32F407 datasheet",
    )
    aggregator = DatasheetCandidate(
        url="https://www.alldatasheet.com/view.jsp?Searchword=STM32F407",
        title="STM32F407 datasheet",
    )
    official_score, official_reason = heuristic_score(model, official, rules)
    aggregator_score, aggregator_reason = heuristic_score(model, aggregator, rules)
    assert official_score > aggregator_score
    assert "official manufacturer domain" in official_reason
    assert "aggregator site" in aggregator_reason


def test_st_and_ti_domains_get_the_bonus_without_the_name_in_the_domain(tmp_path):
    rules = _rules(tmp_path)
    st_model = _model()
    st = DatasheetCandidate(url="https://www.st.com/product")
    plain_st, _ = heuristic_score(st_model, st)
    boosted_st, st_reason = heuristic_score(st_model, st, rules)
    assert plain_st == 0.0
    assert boosted_st == 0.5
    assert "official manufacturer domain" in st_reason

    ti_model = _model("MSP430G2553", "Texas Instruments")
    ti = DatasheetCandidate(
        url="https://www.ti.com/lit/ds/symlink/msp430g2553.pdf",
        title="MSP430G2553 datasheet",
    )
    plain_ti, _ = heuristic_score(ti_model, ti)
    boosted_ti, ti_reason = heuristic_score(ti_model, ti, rules)
    ti_reasons = [part.strip() for part in ti_reason.split(",")]
    assert "manufacturer domain" not in ti_reasons  # "texasinstruments" is not in "ti.com"
    assert "official manufacturer domain" in ti_reasons
    assert boosted_ti > plain_ti


def test_agent_ranks_official_first(tmp_path):
    rules = _rules(tmp_path)
    model = _model()
    official = DatasheetCandidate(url="https://www.st.com/resource/stm32f407.pdf")
    aggregator = DatasheetCandidate(url="https://www.alldatasheet.com/view.jsp?q=STM32F407")

    class Fixed:
        def search(self, query, *, max_results=10):
            return [aggregator, official]

    out = SearchAgent(Fixed(), sources=rules).run(model)
    assert [c.url for c in out.candidates] == [official.url, aggregator.url]


# ----------------------------------------------------------------- download order


def test_download_order_official_pdf_then_pdf_then_rest_aggregators_last(tmp_path):
    rules = _rules(tmp_path)
    model = _model()
    urls = [
        "https://www.st.com/product/stm32f407",  # official, not PDF
        "https://www.alldatasheet.com/view.jsp?q=stm32f407",  # aggregator, not PDF
        "https://thirdparty.test/files/stm32f407.pdf",  # direct PDF
        "https://www.st.com/resource/stm32f407.pdf",  # official + direct PDF
        "https://thirdparty.test/products/stm32f407",  # rest
        "https://www.alldatasheet.com/pdf/stm32f407.pdf",  # aggregator + PDF
    ]
    candidates = [DatasheetCandidate(url=url, score=1 - i / 10) for i, url in enumerate(urls)]
    downloader = _fail_all()
    DownloadAgent(downloader, tmp_path, sources=rules).run(model, candidates)

    expected = [urls[i] for i in (3, 2, 0, 4, 1, 5)]
    assert [call.args[0] for call in downloader.download.call_args_list] == expected
    assert [c.url for c in candidates] == urls  # persisted ranking is not mutated


# ------------------------------------------------------------------- circuit breaker


@pytest.mark.parametrize(
    "error",
    ["disallowed by robots.txt", "HTTP 403", "HTTP 429", "not a PDF: HTML login page"],
)
def test_circuit_breaker_skips_other_candidates_on_the_failed_host(tmp_path, error):
    calls: list[str] = []

    def download(url: str, dest: Path) -> DownloadResult:
        calls.append(url)
        if "blocked.test" in url:
            return DownloadResult(url=url, ok=False, error=error)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(PDF)
        return DownloadResult(
            url=url,
            ok=True,
            file_path=str(dest),
            sha256=hashlib.sha256(PDF).hexdigest(),
            size_bytes=len(PDF),
            content_type="application/pdf",
        )

    class FakeDownloader:
        pass

    fake = FakeDownloader()
    fake.download = download
    agent = DownloadAgent(fake, tmp_path, max_candidates=2)
    blocked_a = "https://blocked.test/a.pdf"
    blocked_b = "https://blocked.test/b.pdf"
    working = "https://working.test/c.pdf"
    out = agent.run(
        _model("MCP9808", "Microchip"),
        [
            DatasheetCandidate(url=blocked_a),
            DatasheetCandidate(url=blocked_b),
            DatasheetCandidate(url=working),
        ],
    )

    assert out.ok
    assert calls == [blocked_a, working]  # budget freed: the second blocked URL was skipped
    assert any("skipped" in note and "blocked.test" in note for note in out.errors)


def test_circuit_breaker_is_reset_between_attempts(tmp_path):
    calls: list[str] = []

    class Flaky:
        def __init__(self) -> None:
            self.failures = 1

        def download(self, url: str, dest: Path) -> DownloadResult:
            calls.append(url)
            if self.failures:
                self.failures -= 1
                return DownloadResult(url=url, ok=False, error="HTTP 403")
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(PDF)
            return DownloadResult(
                url=url,
                ok=True,
                file_path=str(dest),
                sha256=hashlib.sha256(PDF).hexdigest(),
                size_bytes=len(PDF),
                content_type="application/pdf",
            )

    downloader = Flaky()
    candidates = [DatasheetCandidate(url="https://blocked.test/a.pdf")]
    assert (
        not DownloadAgent(downloader, tmp_path).run(_model("MCP9808", "Microchip"), candidates).ok
    )
    second = DownloadAgent(downloader, tmp_path).run(_model("MCP9808", "Microchip"), candidates)
    assert second.ok and len(calls) == 2  # the host is retried on the next attempt


def test_existing_pdf_is_still_reused_with_sources(tmp_path):
    rules = _rules(tmp_path)
    model = _model()
    dest = tmp_path / "STMicroelectronics_STM32F407.pdf"
    dest.write_bytes(PDF)
    downloader = Mock()
    out = DownloadAgent(downloader, tmp_path, sources=rules).run(
        model, [DatasheetCandidate(url="https://www.alldatasheet.com/pdf/stm32f407.pdf")]
    )
    assert out.ok and out.reused_existing
    downloader.download.assert_not_called()
