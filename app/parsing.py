"""Turn uploaded files into plain text."""

from __future__ import annotations

import io
import re
import unicodedata


class ParseError(ValueError):
    pass


def extract_text(filename: str, data: bytes) -> str:
    name = (filename or "").lower()
    if not data:
        raise ParseError("The file is empty.")
    if name.endswith(".pdf") or data[:5] == b"%PDF-":
        text = _pdf(data)
    elif name.endswith(".docx"):
        text = _docx(data)
    elif name.endswith((".txt", ".md")) or not name:
        text = _decode(data)
    else:
        raise ParseError("Unsupported file type. Upload a PDF, DOCX, TXT or MD file.")
    text = normalize(text)
    if len(text.strip()) < 200:
        raise ParseError("Couldn't find enough text (is this a scanned PDF?). Try a text-based file.")
    return text


def _decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "utf-16", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    raise ParseError("Couldn't decode the text file.")


def _pdf(data: bytes) -> str:
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(data))
        return "\n".join((page.extract_text() or "") for page in reader.pages)
    except Exception as exc:  # pypdf raises many types
        raise ParseError(f"Couldn't read the PDF: {exc}") from exc


def _docx(data: bytes) -> str:
    from docx import Document

    try:
        doc = Document(io.BytesIO(data))
    except Exception as exc:
        raise ParseError(f"Couldn't read the DOCX: {exc}") from exc
    return "\n".join(p.text for p in doc.paragraphs)


# Zero-width and bidi control characters are kept for the guard scanner to inspect
# (see guard.py) but everything else is normalized.
def normalize(text: str) -> str:
    text = unicodedata.normalize("NFC", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()
