from typing import Protocol, runtime_checkable

from domain.models import DatasheetCandidate


@runtime_checkable
class SearchProvider(Protocol):
    """Web search (provider from env SEARCH_PROVIDER). Implementations should cache results."""

    def search(self, query: str, *, max_results: int = 10) -> list[DatasheetCandidate]:
        """Return raw hits as unranked candidates (``score`` is None). Empty list if none."""
        ...
