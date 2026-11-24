"""Offline SearchProvider over local sample files. For tests and demos without API keys.

A file ``<Manufacturer>_<Model>.pdf`` in the samples folder is returned for any
query that mentions both the manufacturer and the model (loose matching).
"""

from __future__ import annotations

from pathlib import Path

from domain.models import DatasheetCandidate
from domain.naming import compact

MOCK_SCHEME = "mock://samples/"


class MockSearchProvider:
    def __init__(
        self,
        samples_dir: Path,
        fixtures: dict[str, list[DatasheetCandidate]] | None = None,
    ) -> None:
        """``fixtures`` maps an exact query to canned results and takes precedence."""
        self._samples_dir = Path(samples_dir)
        self._fixtures = fixtures or {}
        self.queries: list[str] = []  # call log, handy to assert caching later

    def search(self, query: str, *, max_results: int = 10) -> list[DatasheetCandidate]:
        self.queries.append(query)
        if query in self._fixtures:
            return self._fixtures[query][:max_results]
        q = compact(query)
        hits: list[DatasheetCandidate] = []
        for path in sorted(self._samples_dir.glob("*.pdf")):
            manufacturer, _, model = path.stem.partition("_")
            if model and compact(manufacturer) in q and compact(model) in q:
                hits.append(
                    DatasheetCandidate(
                        url=f"{MOCK_SCHEME}{path.name}",
                        title=f"{manufacturer} {model} datasheet",
                        snippet=f"Technical data sheet {manufacturer} {model}",
                        domain=f"{compact(manufacturer)}.example",
                    )
                )
        return hits[:max_results]
