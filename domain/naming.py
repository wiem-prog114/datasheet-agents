"""Pure helpers shared by adapters and agents (no I/O)."""

import re

PDF_MAGIC = b"%PDF-"


def looks_like_pdf(head: bytes) -> bool:
    """True if the first bytes are a PDF header (tolerates leading whitespace/BOM junk)."""
    return PDF_MAGIC in head[:1024]


def safe_token(text: str) -> str:
    """Filesystem-safe token: keeps letters, digits, '-' and '.'; spaces -> '-'."""
    token = re.sub(r"\s+", "-", text.strip())
    token = re.sub(r"[^A-Za-z0-9.\-]", "", token)
    return token.strip(".-") or "unknown"


def datasheet_filename(manufacturer: str, model: str) -> str:
    """Canonical download name: ``Manufacturer_Model.pdf``."""
    return f"{safe_token(manufacturer)}_{safe_token(model)}.pdf"


def compact(text: str) -> str:
    """Lowercase alphanumerics only, for loose name matching ('SunMax 5000' -> 'sunmax5000')."""
    return re.sub(r"[^a-z0-9]", "", text.lower())
