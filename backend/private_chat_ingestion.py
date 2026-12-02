"""Safe local ingestion for chat exports and document containers.

This module extracts text locally and reports media inventory. It never performs
image/video interpretation and never sends file bytes to an external service.
"""
from __future__ import annotations

from dataclasses import dataclass
from html.parser import HTMLParser
from io import BytesIO
from pathlib import PurePosixPath
import json
import os
import re
import zipfile
import zlib
from typing import Any
import xml.etree.ElementTree as ET

try:
    from .private_chat_engine import MAX_INPUT_CHARS
except ImportError:
    from private_chat_engine import MAX_INPUT_CHARS

TEXT_EXTENSIONS = {".txt", ".md", ".csv", ".json", ".log", ".srt", ".vtt"}
MEDIA_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".mp4", ".mov",
    ".avi", ".mkv", ".mp3", ".wav", ".opus", ".m4a", ".aac",
}
DOCUMENT_EXTENSIONS = {".pdf", ".docx", ".epub", ".zip"}
SUPPORTED_EXTENSIONS = TEXT_EXTENSIONS | DOCUMENT_EXTENSIONS
MAX_ARCHIVE_DEPTH = 4
MAX_ARCHIVE_ENTRIES = 2_000
MAX_PDF_PAGES = int(os.getenv("PRIVATE_CHAT_MAX_PDF_PAGES", "1000"))


@dataclass
class _ZipBudget:
    uncompressed_bytes: int = 0
    entries: int = 0


class _HTMLText(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        value = data.strip()
        if value:
            self.parts.append(value)

    def text(self) -> str:
        return "\n".join(self.parts)


@dataclass(frozen=True)
class IngestedFile:
    filename: str
    kind: str
    characters: int = 0
    size_bytes: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "filename": self.filename,
            "kind": self.kind,
            "characters": self.characters,
            "size_bytes": self.size_bytes,
        }


def _safe_name(name: str) -> str:
    return PurePosixPath(name.replace("\\", "/")).name


def _kind(filename: str) -> str:
    suffix = PurePosixPath(filename).suffix.casefold()
    if suffix in MEDIA_EXTENSIONS:
        return "media"
    if suffix in TEXT_EXTENSIONS:
        return "text"
    if suffix in {".pdf", ".docx", ".epub"}:
        return "document"
    if suffix == ".zip":
        return "archive"
    return "unsupported"


def _extract_pdf(data: bytes) -> str:
    from pypdf import PdfReader
    from pypdf.errors import PyPdfError
    try:
        reader = PdfReader(BytesIO(data), strict=True)
    except PyPdfError as exc:
        raise ValueError("invalid or unreadable PDF") from exc
    if reader.is_encrypted:
        raise ValueError("encrypted PDFs are not supported")
    if len(reader.pages) > MAX_PDF_PAGES:
        raise ValueError(f"PDF exceeds the {MAX_PDF_PAGES}-page extraction limit")
    parts = []
    char_count = 0
    for page in reader.pages:
        text = page.extract_text() or ""
        char_count += len(text)
        if char_count > MAX_INPUT_CHARS:
            raise ValueError("extracted PDF text exceeds the 10 MB limit")
        parts.append(text)
    text = "\n".join(parts)
    if not text.strip():
        raise ValueError("PDF has no extractable text; scanned PDFs require OCR")
    return text


def _extract_docx(data: bytes) -> str:
    with zipfile.ZipFile(BytesIO(data)) as archive:
        info = archive.getinfo("word/document.xml")
        if info.file_size > MAX_INPUT_CHARS:
            raise ValueError("DOCX document XML exceeds the 10 MB limit")
        xml = archive.read(info)
    root = ET.fromstring(xml)
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    paragraphs = []
    for paragraph in root.findall(".//w:p", ns):
        paragraphs.append("".join(node.text or "" for node in paragraph.findall(".//w:t", ns)))
    return "\n".join(paragraphs)


def _extract_epub(data: bytes) -> str:
    parts: list[str] = []
    total_size = 0
    with zipfile.ZipFile(BytesIO(data)) as archive:
        infos = archive.infolist()
        if len(infos) > MAX_ARCHIVE_ENTRIES:
            raise ValueError("EPUB contains too many archive entries")
        for info in infos:
            suffix = PurePosixPath(info.filename).suffix.casefold()
            if suffix in {".xhtml", ".html", ".htm"}:
                total_size += info.file_size
                if total_size > MAX_INPUT_CHARS:
                    raise ValueError("EPUB text exceeds the 10 MB limit")
                parser = _HTMLText()
                parser.feed(archive.read(info).decode('utf-8', errors='replace'))
                parts.append(parser.text())
    return "\n".join(parts)


def _ingest_zip(
    data: bytes,
    display_name: str,
    *,
    depth: int = 0,
    budget: _ZipBudget | None = None,
) -> tuple[str, list[IngestedFile]]:
    if depth >= MAX_ARCHIVE_DEPTH:
        raise ValueError("archive nesting exceeds the supported depth")
    budget = budget or _ZipBudget()
    texts: list[str] = []
    inventory: list[IngestedFile] = []
    with zipfile.ZipFile(BytesIO(data)) as archive:
        infos = archive.infolist()
        budget.entries += len(infos)
        if budget.entries > MAX_ARCHIVE_ENTRIES:
            raise ValueError("archive contains too many files")
        for info in infos:
            if info.is_dir():
                continue
            safe = PurePosixPath(info.filename.replace("\\", "/"))
            if safe.is_absolute() or ".." in safe.parts:
                raise ValueError("archive contains an unsafe path")
            budget.uncompressed_bytes += info.file_size
            if budget.uncompressed_bytes > MAX_INPUT_CHARS:
                raise ValueError("archive uncompressed content exceeds the 10 MB limit")
            kind = _kind(info.filename)
            if kind == "media":
        return {
            "filename": safe_filename,
            "text": "",
            "files": [IngestedFile(safe_filename, "media", size_bytes=len(data)).as_dict()],
            "media_files": 1,
            "warning": "Media is inventoried only; no image/video interpretation is performed.",
            "text_source": "none",
        }
    if kind == "archive":
                nested_text, nested_inventory = _ingest_zip(
                    content, info.filename, depth=depth + 1, budget=budget
                )
                texts.append(nested_text)
                inventory.extend(nested_inventory)
            else:
                extracted = _extract_by_name(info.filename, content)
                texts.append(extracted)
                inventory.append(IngestedFile(info.filename, kind, len(extracted), info.file_size))
    return "\n".join(part for part in texts if part), inventory


def _extract_by_name(filename: str, data: bytes) -> str:
    suffix = PurePosixPath(filename).suffix.casefold()
    if suffix in TEXT_EXTENSIONS:
        if suffix == ".json":
            try:
                return json.dumps(json.loads(data.decode("utf-8-sig")), ensure_ascii=False)
            except (UnicodeDecodeError, json.JSONDecodeError):
                pass
        return data.decode("utf-8-sig", errors="replace")
    if suffix == ".pdf":
        return _extract_pdf(data)
    if suffix == ".docx":
        return _extract_docx(data)
    if suffix == ".epub":
        return _extract_epub(data)
    if suffix == ".zip":
        return _ingest_zip(data, filename)[0]
    raise ValueError(f"unsupported file format: {suffix or 'unknown'}")


def ingest_file(filename: str, data: bytes) -> dict[str, Any]:
    if not filename or not isinstance(data, bytes):
        raise TypeError("filename and data are required")
    if len(data) > MAX_INPUT_CHARS:
        raise ValueError("file exceeds the 10 MB limit")
    safe_filename = _safe_name(filename)
    kind = _kind(filename)
    if kind == "media":
        return {
            "filename": safe_filename,
            "text": "",
            "files": [IngestedFile(safe_filename, "media", size_bytes=len(data)).as_dict()],
            "media_files": 1,
            "warning": "Media is inventoried only; no image/video interpretation is performed.",\n            "text_source": "embedded_text_or_container",\n            "text_source": "none",
        }
    if kind == "archive":
        try:
            text, inventory = _ingest_zip(data, filename)
        except (zipfile.BadZipFile, KeyError, ET.ParseError, RuntimeError, OSError, EOFError, zlib.error) as exc:
            raise ValueError("invalid or unreadable archive") from exc
        if len(text) > MAX_INPUT_CHARS:
            raise ValueError("extracted text exceeds the 10 MB limit")
        files = [item.as_dict() for item in inventory]
        return {
            "filename": safe_filename,
            "text": text,
            "files": files,
            "media_files": sum(item.kind == "media" for item in inventory),
            "warning": "Media is inventoried only; no image/video interpretation is performed.",
            "text_source": "embedded_text_or_container",
        }
    try:
        text = _extract_by_name(filename, data)
    except (zipfile.BadZipFile, KeyError, ET.ParseError, RuntimeError, OSError, EOFError, zlib.error) as exc:
        raise ValueError("invalid or unreadable document container") from exc
    if len(text) > MAX_INPUT_CHARS:
        raise ValueError("extracted text exceeds the 10 MB limit")
    return {
        "filename": safe_filename,
        "text": text,
        "files": [IngestedFile(safe_filename, kind, len(text), len(data)).as_dict()],
        "media_files": 0,
        "warning": None,
        "text_source": "embedded_text",
    }
