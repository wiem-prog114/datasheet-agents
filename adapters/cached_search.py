"""On-disk cache around any SearchProvider (one JSON file per query)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from domain.models import DatasheetCandidate
from ports.search import SearchProvider


class CachedSearchProvider:
    def __init__(self, inner: SearchProvider, cache_dir: Path, namespace: str = "search") -> None:
        self.inner = inner
        self.cache_dir = Path(cache_dir)
        self.namespace = namespace
        self.hits = 0
        self.misses = 0

    def _path(self, query: str, max_results: int) -> Path:
        key = hashlib.sha256(f"{self.namespace}|{max_results}|{query}".encode()).hexdigest()
        return self.cache_dir / f"{key}.json"

    def search(self, query: str, *, max_results: int = 10) -> list[DatasheetCandidate]:
        path = self._path(query, max_results)
        if path.is_file():
            self.hits += 1
            data = json.loads(path.read_text(encoding="utf-8"))
            return [DatasheetCandidate.model_validate(c) for c in data["results"]]
        self.misses += 1
        results = self.inner.search(query, max_results=max_results)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"query": query, "results": [c.model_dump(mode="json") for c in results]}
        path.write_text(json.dumps(payload, indent=1), encoding="utf-8")
        return results
