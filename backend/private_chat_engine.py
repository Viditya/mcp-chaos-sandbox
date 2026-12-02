"""Deterministic offline private-chat evidence engine for KALKI.
No external model/API is called. The engine preserves provenance and never infers
identity, consent, sexual activity, or unwritten events.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass, replace
import re
import unicodedata
from typing import Any, Iterable

_MESSAGE_RE = re.compile(
    r"^(?P<date>\d{1,2}/\d{1,2}/\d{2,4}),\s*"
    r"(?P<time>\d{1,2}:\d{2}\s*(?:am|pm)?)\s*-\s*"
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
        "phone", "phn", "number", "no ", "call", "whatsapp", "sim",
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

# This is classification of visible markers only. It is not an uncensored
# inference path and never claims that a person performed any sexual act.
_SENSITIVE_TERMS = (
    "nsfw",
    "explicit",
    "sexual",
    "adult content",
    "nude",
    "naked",
    "pornographic",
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


def parse_export(text: str) -> list[ChatMessage]:
    if not isinstance(text, str):
        raise TypeError("text must be a string")
    text = _normalize(text)
    messages: list[ChatMessage] = []
    for line_number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line:
            continue
        match = _MESSAGE_RE.match(line)
        if match:
            messages.append(
                ChatMessage(
                    match["date"],
                    match["time"].strip(),
                    match["sender"].strip(),
                    match["text"].strip(),
                    line_number,
                )
            )
        elif messages:
            previous = messages[-1]
            messages[-1] = replace(
                previous,
                text=(previous.text + "\n" + line).strip(),
            )
    return messages


def _hits(messages: Iterable[ChatMessage]) -> list[EvidenceHit]:
    out: list[EvidenceHit] = []
    for message in messages:
        haystack = message.text.casefold()
        for category, terms in _TERMS.items():
            found = tuple(term for term in terms if term.casefold() in haystack)
            if found:
                out.append(EvidenceHit(category, message, found))
    return out


def _sensitivity(messages: Iterable[ChatMessage]) -> dict[str, Any]:
    flagged = []
    for message in messages:
        haystack = message.text.casefold()
        if any(term.casefold() in haystack for term in _SENSITIVE_TERMS):
            flagged.append(message)
    return {
        "sensitive_content_detected": bool(flagged),
        "labels": ["sensitive_text_marker"] if flagged else [],
        "message_count": len(flagged),
        "scope": "visible_text_only",
    }


def analyze_export(text: str, *, top_terms: int = 30) -> dict[str, Any]:
    if not isinstance(text, str):
        raise TypeError("text must be a string")
    if not text.strip():
        raise ValueError("text must be a non-empty string")
    if len(text) > 250_000:
        raise ValueError("text exceeds the 250000 character limit")
    if not 1 <= top_terms <= 100:
        raise ValueError("top_terms must be between 1 and 100")

    messages = parse_export(text)
    hits = _hits(messages)
    dates = sorted({message.date for message in messages})
    return {
        "status": "processed",
        "engine": "kalki.private_chat.offline.v1",
        "mode": "local_deterministic",
        "api_calls": 0,
        "messages_parsed": len(messages),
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
        r"(?<!\d)(?:\+?91[-\s]?)?[6-9]\d{9}(?!\d)",
        "[PHONE_REDACTED]",
        text,
    )
    return re.sub(
        r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}",
        "[EMAIL_REDACTED]",
        text,
    )
