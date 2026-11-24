import json
from pathlib import Path

from adapters.cached_search import CachedSearchProvider
from adapters.mock_search import MockSearchProvider
from agents.search import SearchAgent, heuristic_score
from domain import CleanedModel, DatasheetCandidate, LLMResponse
from ports import LLMProvider, SearchProvider

MODEL = CleanedModel(
    model_id="acme__sunmax-5000", manufacturer="Acme", model="SunMax 5000", source_row=1
)

OFFICIAL = DatasheetCandidate(
    url="https://www.acme.com/dl/SunMax-5000-datasheet.pdf", title="SunMax 5000 Datasheet"
)
SHOP = DatasheetCandidate(url="https://shop.example/acme-inverter", title="Buy Acme inverters")
MANUAL = DatasheetCandidate(
    url="https://www.acme.com/dl/SunMax-5000-installation-manual.pdf", title="Manual"
)


def test_heuristic_prefers_official_datasheet():
    official, _ = heuristic_score(MODEL, OFFICIAL)
    shop, _ = heuristic_score(MODEL, SHOP)
    manual, why = heuristic_score(MODEL, MANUAL)
    assert official > manual > shop
    assert "another document type" in why


def test_agent_with_mock_search(samples_dir: Path):
    out = SearchAgent(MockSearchProvider(samples_dir)).run(MODEL)
    assert out.ranked_by == "heuristic"
    assert [c.url for c in out.candidates] == ["mock://samples/Acme_SunMax-5000.pdf"]
    assert out.candidates[0].score is not None and out.candidates[0].reason


def test_agent_ranks_and_dedups():
    class Fixed:
        def search(self, query, *, max_results=10):
            return [SHOP, OFFICIAL, SHOP, MANUAL]

    out = SearchAgent(Fixed()).run(MODEL)
    assert [c.url for c in out.candidates] == [OFFICIAL.url, MANUAL.url, SHOP.url]
    filtered = SearchAgent(Fixed(), min_score=0.3).run(MODEL)
    assert all((c.score or 0) >= 0.3 for c in filtered.candidates)


class FakeLLM:
    def __init__(self, answers):
        self.answers = list(answers)
        self.prompts = []

    def complete(self, prompt, *, system=None, json_schema=None, temperature=0.0):
        self.prompts.append(prompt)
        return LLMResponse(text=self.answers.pop(0), model="fake", tokens_in=10, tokens_out=5)


def test_llm_ranking_retries_with_error_feedback():
    good = json.dumps(
        {
            "ranking": [
                {"index": 1, "score": 0.9, "reason": "official"},
                {"index": 0, "score": 0.1, "reason": "shop"},
            ]
        }
    )
    llm = FakeLLM(["not json", good])
    assert isinstance(llm, LLMProvider)

    class Fixed:
        def search(self, query, *, max_results=10):
            return [SHOP, OFFICIAL]

    out = SearchAgent(Fixed(), llm).run(MODEL)
    assert out.ranked_by == "llm" and out.llm_tokens == 30
    assert out.candidates[0].url == OFFICIAL.url and out.candidates[0].reason == "official"
    assert "previous answer was invalid" in llm.prompts[1]


def test_llm_failure_falls_back_to_heuristic():
    class Fixed:
        def search(self, query, *, max_results=10):
            return [SHOP, OFFICIAL]

    llm = FakeLLM(['{"ranking": [{"index": 7, "score": 1, "reason": "x"}]}'] * 3)
    out = SearchAgent(Fixed(), llm, llm_retries=2).run(MODEL)
    assert out.ranked_by == "heuristic" and out.candidates[0].url == OFFICIAL.url


def test_search_cache(samples_dir: Path, tmp_path: Path):
    inner = MockSearchProvider(samples_dir)
    cached = CachedSearchProvider(inner, tmp_path / "cache")
    assert isinstance(cached, SearchProvider)
    first = cached.search("Acme SunMax 5000")
    again = CachedSearchProvider(MockSearchProvider(samples_dir), tmp_path / "cache")
    assert again.search("Acme SunMax 5000") == first
    assert len(inner.queries) == 1 and again.hits == 1 and again.misses == 0
