"""Deterministic offline private-chat evidence engine for KALKI.
No external model/API is called. The engine preserves provenance and never infers
identity, consent, sexual activity, or unwritten events.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass, replace
from datetime import datetime
import re
import unicodedata
from typing import Any, Iterable

MAX_INPUT_CHARS = 50_000_000

_MESSAGE_RE = re.compile(
    r"^\[?(?P<date>\d{1,2}[/-]\d{1,2}[/-]\d{2,4}),\s*"
    r"(?P<time>\d{1,2}:\d{2}\s*(?:am|pm)?)\]?\s*-\s*"
    r"(?P<sender>[^:]+):\s*(?P<text>.*)$",
    re.I,
)

_TERMS = {
    "travel": (
        "oyo", "mussoorie", "msry", "nainital", "nanitaal", "shimla",
        "rishikesh", "haridwar", "meerut", "ddn", "dehradun", "going to",
        "ghumne", "ghoomne", "trip",
    ),
    "stay_or_room": (
        "oyo", "hotel", "room", "rm p", "room pe", "overnight",
        "subha chale", "sham ko aa",
    ),
    "contact_or_phone": (
        "phone", "phn", "number", "no", "call", "whatsapp", "sim",
        "memory card", "contact",
    ),
    "secrecy_or_deletion": (
        "delete", "dlt", "extra", "2 whatsapp", "new memory card",
        "mt dena", "time to time",
    ),
    "relationship_language": (
        "love", "miss you", "miss u", "yaad", "togetherness", "dhokha",
        "pyaar",
    ),
    "media": ("media omitted", "pic", "photo", "video", "dp"),
}

_SENSITIVE_TERMS = (
    "nsfw", "explicit", "sexual", "adult content", "nude", "naked", "pornographic",
)


@dataclass(frozen=True)
class ChatMessage:
    date: str
    time: str
    sender: str
    text: str
    line_number: int

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class EvidenceHit:
    category: str
    message: ChatMessage
    matched_terms: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "category": self.category,
            "matched_terms": list(self.matched_terms),
            "message": self.message.as_dict(),
        }


def _normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text)


def _parse_lines(text: str) -> tuple[list[ChatMessage], int, int]:
    messages: list[ChatMessage] = []
    continuation_lines = 0
    ignored_lines = 0
    for line_number, raw in enumerate(_normalize(text).splitlines(), 1):
        line = raw.strip()
        if not line:
            continue
        match = _MESSAGE_RE.match(line)
        if match:
            messages.append(
                ChatMessage(
                    match["date"].replace("-", "/"),
                    match["time"].strip(),
                    match["sender"].strip(),
                    match["text"].strip(),
                    line_number,
                )
            )
        elif messages:
            previous = messages[-1]
            messages[-1] = replace(previous, text=(previous.text + "\n" + line).strip())
            continuation_lines += 1
        else:
            ignored_lines += 1
    return messages, continuation_lines, ignored_lines


def parse_export(text: str) -> list[ChatMessage]:
    if not isinstance(text, str):
        raise TypeError("text must be a string")
    return _parse_lines(text)[0]


def _term_present(haystack: str, term: str) -> bool:
    escaped = re.escape(term.casefold().strip())
    return re.search(rf"(?<!\w){escaped}(?!\w)", haystack) is not None


def _hits(messages: Iterable[ChatMessage]) -> list[EvidenceHit]:
    out: list[EvidenceHit] = []
    for message in messages:
        haystack = message.text.casefold()
        for category, terms in _TERMS.items():
            found = tuple(term for term in terms if _term_present(haystack, term))
            if found:
                out.append(EvidenceHit(category, message, found))
    return out


def _sensitivity(messages: Iterable[ChatMessage]) -> dict[str, Any]:
    flagged = [
        message for message in messages
        if any(_term_present(message.text.casefold(), term) for term in _SENSITIVE_TERMS)
    ]
    return {
        "sensitive_content_detected": bool(flagged),
        "labels": ["sensitive_text_marker"] if flagged else [],
        "message_count": len(flagged),
        "scope": "visible_text_only",
    }


def _date_key(value: str) -> tuple[int, int, int, str]:
    for fmt in ("%d/%m/%Y", "%d/%m/%y", "%m/%d/%Y", "%m/%d/%y"):
        try:
            parsed = datetime.strptime(value, fmt)
            year = parsed.year if parsed.year >= 100 else parsed.year + 2000
            return (year, parsed.month, parsed.day, value)
        except ValueError:
            continue
    return (9999, 12, 31, value)


def analyze_export(text: str, *, top_terms: int = 30) -> dict[str, Any]:
    if not isinstance(text, str):
        raise TypeError("text must be a string")
    if not text.strip():
        raise ValueError("text must be a non-empty string")
    if len(text) > MAX_INPUT_CHARS:
        raise ValueError(f"text exceeds the {MAX_INPUT_CHARS} character limit")
    if not 1 <= top_terms <= 100:
        raise ValueError("top_terms must be between 1 and 100")

    messages, continuation_lines, ignored_lines = _parse_lines(text)
    hits = _hits(messages)
    dates = sorted((message.date for message in messages), key=_date_key)
    nonblank_lines = sum(bool(line.strip()) for line in _normalize(text).splitlines())
    return {
        "status": "processed",
        "engine": "kalki.private_chat.offline.v1",
        "mode": "local_deterministic",
        "api_calls": 0,
        "messages_parsed": len(messages),
        "parse_quality": {
            "nonblank_lines": nonblank_lines,
            "continuation_lines": continuation_lines,
            "ignored_lines": ignored_lines,
            "unparsed_line_count": ignored_lines,
            "warning": (
                "Some non-message lines were ignored"
                if ignored_lines else None
            ),
        },
        "date_span": {
            "first": dates[0] if dates else None,
            "last": dates[-1] if dates else None,
        },
        "participants": [
            {"name": name, "message_count": count}
            for name, count in Counter(message.sender for message in messages).most_common()
        ],
        "category_counts": dict(Counter(hit.category for hit in hits)),
        "evidence": [hit.as_dict() for hit in hits],
        "top_terms": [
            {"term": term, "count": count}
            for term, count in Counter(
                term for hit in hits for term in hit.matched_terms
            ).most_common(top_terms)
        ],
        "sensitivity": _sensitivity(messages),
        "inference_policy": {
            "direct_text_evidence": True,
            "photo_or_ocr_provenance_required": True,
            "identity_inference": False,
            "consent_inference": False,
            "sexual_activity_inference": False,
            "unwritten_events": False,
        },
    }


def redact_text(text: str) -> str:
    if not isinstance(text, str):
        raise TypeError("text must be a string")
    text = _normalize(text)
    text = re.sub(
        r"(?<!\d)(?:\+?91[-\s]?)?[6-9]\d{4}[-\s]?\d{5}(?!\d)",
        "[PHONE_REDACTED]",
        text,
    )
    if "@" not in text:
        return text
    return re.sub(
        r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]{1,64}"
        r"@[A-Za-z0-9.-]{1,253}\.[A-Za-z]{2,}(?![A-Za-z0-9.-])",
        "[EMAIL_REDACTED]",
        text,
    )
