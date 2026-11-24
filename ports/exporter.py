from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Protocol, runtime_checkable


@runtime_checkable
class Exporter(Protocol):
    """Write flat result rows to a file (CSV, Excel, ...)."""

    def export(self, rows: Sequence[Mapping[str, object]], path: Path) -> Path:
        """Write ``rows`` (same keys = columns) to ``path``; return the written path."""
        ...
