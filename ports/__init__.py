"""Ports: the interfaces agents depend on. Adapters implement them and are injected.

Shared contract (Person A + Person B); changes need both approvals.
Agents import only ports and domain, never concrete SDKs.
"""

from ports.downloader import Downloader
from ports.exporter import Exporter
from ports.llm import LLMProvider
from ports.ocr import OCRProvider
from ports.pdf_reader import PDFReader
from ports.search import SearchProvider
from ports.storage import Storage

__all__ = [
    "Downloader",
    "Exporter",
    "LLMProvider",
    "OCRProvider",
    "PDFReader",
    "SearchProvider",
    "Storage",
]
