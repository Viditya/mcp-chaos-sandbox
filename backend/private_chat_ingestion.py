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
import re
import zipfile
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
    return "\n".join(page.extract_text() or "" for page in PdfReader(BytesIO(data)).pages)


def _extract_docx(data: bytes) -> str:
    with zipfile.ZipFile(BytesIO(data)) as archive:
        xml = archive.read("word/document.xml")
    root = ET.fromstring(xml)
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    paragraphs = []
    for paragraph in root.findall(".//w:p", ns):
        paragraphs.append("".join(node.text or "" for node in paragraph.findall(".//w:t", ns)))
    return "\n".join(paragraphs)


def _extract_epub(data: bytes) -> str:
    parts: list[str] = []
    with zipfile.ZipFile(BytesIO(data)) as archive:
        for info in archive.infolist():
            suffix = PurePosixPath(info.filename).suffix.casefold()
            if suffix in {".xhtml", ".html", ".htm"}:
                parser = _HTMLText()
                parser.feed(archive.read(info).decode('utf-8', errors='replace'))
                parts.append(parser.text())
    return "\n".join(parts)


def _ingest_zip(data: bytes, display_name: str) -> tuple[str, list[IngestedFile]]:
    texts: list[str] = []
    inventory: list[IngestedFile] = []
    total_uncompressed = 0
    with zipfile.ZipFile(BytesIO(data)) as archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            safe = PurePosixPath(info.filename.replace("\\", "/"))
            if safe.is_absolute() or ".." in safe.parts:
                raise ValueError("archive contains an unsafe path")
            total_uncompressed += info.file_size
            if total_uncompressed > MAX_INPUT_CHARS:
                raise ValueError("archive uncompressed content exceeds the 10 MB limit")
            kind = _kind(info.filename)
            if kind == "media":
                inventory.append(IngestedFile(info.filename, "media", size_bytes=info.file_size))
                continue
            if kind == "unsupported":
                inventory.append(IngestedFile(info.filename, "unsupported", size_bytes=info.file_size))
                continue
            content = archive.read(info)
            if kind == "archive":
                nested_text, nested_inventory = _ingest_zip(content, info.filename)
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
            "warning": "Media is inventoried only; no image/video interpretation is performed.",
        }
    if kind == "archive":
        text, inventory = _ingest_zip(data, filename)
        files = [item.as_dict() for item in inventory]
        return {
            "filename": safe_filename,
            "text": text,
            "files": files,
            "media_files": sum(item.kind == "media" for item in inventory),
            "warning": "Media is inventoried only; no image/video interpretation is performed.",
        }
    text = _extract_by_name(filename, data)
    if len(text) > MAX_INPUT_CHARS:
        raise ValueError("extracted text exceeds the 10 MB limit")
    return {
        "filename": safe_filename,
        "text": text,
        "files": [IngestedFile(safe_filename, kind, len(text), len(data)).as_dict()],
        "media_files": 0,
        "warning": None,
    }
