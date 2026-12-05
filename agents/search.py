"""SearchAgent (Person A) — finds and ranks datasheet URL candidates.

Search goes through the SearchProvider port (wrap it in CachedSearchProvider so
every search is cached). Ranking:
- if an LLMProvider is injected, the LLM scores candidates (official domain, right
  model, latest revision, language); its JSON is validated with Pydantic and the
  validation error is fed back on retry;
- otherwise, or if ranking responses remain invalid, a deterministic heuristic ranks them.
  When official/aggregator rules are injected, an official manufacturer domain gets
  +0.5 and a known aggregator -0.5.
"""

from __future__ import annotations

import json
import time
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from agents.sources import SourceRules, host_of
from domain.models import CleanedModel, DatasheetCandidate
from domain.naming import compact
from ports.llm import LLMProvider
from ports.search import SearchProvider

_DATASHEET_WORDS = ("datasheet", "data-sheet", "data_sheet", "datenblatt", "fiche", "ficha")
_WRONG_DOC_WORDS = ("manual", "installation", "certificate", "brochure", "catalog", "quick")


class SearchOutput(BaseModel):
    model_config = ConfigDict(frozen=True)

    model_id: str
    query: str
    candidates: list[DatasheetCandidate]  # best first
    ranked_by: str  # "llm" | "heuristic"
    llm_tokens: int = 0
    latency_s: float = 0.0


class _LLMRank(BaseModel):
    index: int = Field(ge=0)
    score: float = Field(ge=0, le=1)
    reason: str = Field(min_length=1)


class _LLMRanking(BaseModel):
    ranking: list[_LLMRank]


def build_query(model: CleanedModel) -> str:
    return f'{model.manufacturer} "{model.model}" datasheet pdf'


def domain_of(url: str) -> str:
    return (urlparse(url).hostname or "").lower().removeprefix("www.")


def heuristic_score(
    model: CleanedModel, cand: DatasheetCandidate, sources: SourceRules | None = None
) -> tuple[float, str]:
    """Deterministic 0..1 score with a human-readable reason."""
    url = cand.url.lower()
    text = compact(f"{cand.url} {cand.title}")
    domain = cand.domain or domain_of(cand.url)
    score, reasons = 0.0, []
    if compact(model.model) in text:
        score += 0.4
        reasons.append("model name in url/title")
    if compact(model.manufacturer) in compact(domain):
        score += 0.25
        reasons.append("manufacturer domain")
    if sources is not None:
        host = host_of(cand.url) or domain
        if sources.is_official(model.manufacturer, host):
            score += 0.5
            reasons.append("official manufacturer domain")
        elif sources.is_aggregator(host):
            score -= 0.5
            reasons.append("aggregator site")
    if url.split("?")[0].endswith(".pdf"):
        score += 0.15
        reasons.append("pdf link")
    if any(w in url or w in cand.title.lower() for w in _DATASHEET_WORDS):
        score += 0.15
        reasons.append("datasheet keyword")
    if any(w in url or w in cand.title.lower() for w in _WRONG_DOC_WORDS):
        score -= 0.3
        reasons.append("looks like another document type")
    score = min(max(score, 0.0), 1.0)
    return round(score, 3), ", ".join(reasons) or "no signal"


class SearchAgent:
    name = "search"

    def __init__(
        self,
        search: SearchProvider,
        llm: LLMProvider | None = None,
        *,
        max_results: int = 8,
        min_score: float = 0.0,
        llm_retries: int = 2,
        sources: SourceRules | None = None,
    ) -> None:
        self.search = search
        self.llm = llm
        self.max_results = max_results
        self.min_score = min_score
        self.llm_retries = llm_retries
        self.sources = sources

    def run(self, model: CleanedModel) -> SearchOutput:
        start = time.perf_counter()
        query = build_query(model)
        raw = self.search.search(query, max_results=self.max_results)
        # De-duplicate URLs, keep first occurrence.
        uniq = list({c.url: c for c in reversed(raw)}.values())[::-1]

        ranked_by, tokens = "heuristic", 0
        scored: list[DatasheetCandidate] | None = None
        if self.llm is not None and uniq:
            scored, tokens = self._llm_rank(model, uniq)
            if scored is not None:
                ranked_by = "llm"
        if scored is None:
            scored = []
            for c in uniq:
                s, why = heuristic_score(model, c, self.sources)
                scored.append(
                    c.model_copy(
                        update={"score": s, "reason": why, "domain": c.domain or domain_of(c.url)}
                    )
                )

        best = sorted(
            (c for c in scored if (c.score or 0) >= self.min_score),
            key=lambda c: c.score or 0,
            reverse=True,
        )
        return SearchOutput(
            model_id=model.model_id,
            query=query,
            candidates=best,
            ranked_by=ranked_by,
            llm_tokens=tokens,
            latency_s=round(time.perf_counter() - start, 4),
        )

    def _llm_rank(
        self, model: CleanedModel, cands: list[DatasheetCandidate]
    ) -> tuple[list[DatasheetCandidate] | None, int]:
        assert self.llm is not None
        listing = "\n".join(
            f"[{i}] url={c.url} | title={c.title} | snippet={c.snippet}"
            for i, c in enumerate(cands)
        )
        prompt = (
            f"Manufacturer: {model.manufacturer}\nModel: {model.model}\n\n"
            "Score each search result 0..1 as the official technical datasheet PDF of exactly "
            "this model. Prefer: the manufacturer's official domain, the exact model (not a "
            "sibling), the latest revision, English or the manufacturer's language. Penalize "
            "manuals, certificates, shops and third-party sites.\n"
            'Answer only JSON: {"ranking": [{"index": int, "score": float, "reason": str}]}\n\n'
            f"Results:\n{listing}"
        )
        tokens = 0
        for _ in range(self.llm_retries + 1):
            resp = self.llm.complete(prompt, json_schema=_LLMRanking.model_json_schema())
            tokens += resp.tokens_in + resp.tokens_out
            try:
                parsed = _LLMRanking.model_validate(json.loads(resp.text))
                out = []
                for r in parsed.ranking:
                    if r.index >= len(cands):
                        raise ValueError(f"index {r.index} out of range")
                    c = cands[r.index]
                    out.append(
                        c.model_copy(
                            update={
                                "score": r.score,
                                "reason": r.reason,
                                "domain": c.domain or domain_of(c.url),
                            }
                        )
                    )
                return out, tokens
            except (ValueError, ValidationError) as exc:  # JSONDecodeError is a ValueError
                prompt += f"\n\nYour previous answer was invalid: {exc}. Return valid JSON only."
        return None, tokens
