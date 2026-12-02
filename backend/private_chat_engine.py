"""Deterministic offline private-chat evidence engine for KALKI.
No external model/API is called. The engine preserves provenance and never infers identity, consent, sexual activity, or unwritten events.
"""
from __future__ import annotations
from collections import Counter
from dataclasses import asdict, dataclass, replace
import re
from typing import Any, Iterable
_MESSAGE_RE = re.compile(r"^(?P<date>\d{1,2}/\d{1,2}/\d{2,4}),\s*(?P<time>\d{1,2}:\d{2}\s*(?:am|pm)?)\s*-\s*(?P<sender>[^:]+):\s*(?P<text>.*)$", re.I)
_TERMS = {
 "travel": ("oyo","mussoorie","msry","nainital","nanitaal","shimla","rishikesh","haridwar","meerut","ddn","dehradun","going to","ghumne","ghoomne","trip"),
 "stay_or_room": ("oyo","hotel","room","rm p","room pe","overnight","subha chale","sham ko aa"),
 "contact_or_phone": ("phone","phn","number","no ","call","whatsapp","sim","memory card","contact"),
 "secrecy_or_deletion": ("delete","dlt","extra","2 whatsapp","new memory card","mt dena","time to time"),
 "relationship_language": ("love","miss you","miss u","yaad","togetherness","dhokha","pyaar"),
 "media": ("media omitted","pic","photo","video","dp"),
}
@dataclass(frozen=True)
class ChatMessage:
 date: str; time: str; sender: str; text: str; line_number: int
 def as_dict(self) -> dict[str, Any]: return asdict(self)
@dataclass(frozen=True)
class EvidenceHit:
 category: str; message: ChatMessage; matched_terms: tuple[str, ...]
 def as_dict(self) -> dict[str, Any]: return {"category": self.category, "matched_terms": list(self.matched_terms), "message": self.message.as_dict()}
def parse_export(text: str) -> list[ChatMessage]:
 if not isinstance(text, str): raise TypeError("text must be a string")
 messages: list[ChatMessage] = []
 for line_number, raw in enumerate(text.splitlines(), 1):
  line = raw.strip()
  if not line: continue
  m = _MESSAGE_RE.match(line)
  if m:
   messages.append(ChatMessage(m["date"], m["time"].strip(), m["sender"].strip(), m["text"].strip(), line_number))
  elif messages:
   previous = messages[-1]
   messages[-1] = replace(previous, text=(previous.text + "\n" + line).strip())
 return messages
def _hits(messages: Iterable[ChatMessage]) -> list[EvidenceHit]:
 out: list[EvidenceHit] = []
 for msg in messages:
  hay = msg.text.casefold()
  for category, terms in _TERMS.items():
   found = tuple(t for t in terms if t.casefold() in hay)
   if found: out.append(EvidenceHit(category, msg, found))
 return out
def analyze_export(text: str, *, top_terms: int = 30) -> dict[str, Any]:
 if not isinstance(text, str) or not text.strip(): raise ValueError("text must be a non-empty string")
 if not 1 <= top_terms <= 100: raise ValueError("top_terms must be between 1 and 100")
 messages = parse_export(text); hits = _hits(messages); dates = sorted({m.date for m in messages})
 return {"engine":"kalki.private_chat.offline.v1","mode":"local_deterministic","api_calls":0,"messages_parsed":len(messages),"date_span":{"first":dates[0] if dates else None,"last":dates[-1] if dates else None},"participants":[{"name":n,"message_count":c} for n,c in Counter(m.sender for m in messages).most_common()],"category_counts":dict(Counter(h.category for h in hits)),"evidence":[h.as_dict() for h in hits],"top_terms":[{"term":t,"count":c} for t,c in Counter(t for h in hits for t in h.matched_terms).most_common(top_terms)],"inference_policy":{"direct_text_evidence":True,"photo_or_ocr_provenance_required":True,"identity_inference":False,"consent_inference":False,"sexual_activity_inference":False,"unwritten_events":False}}
def redact_text(text: str) -> str:
 if not isinstance(text, str): raise TypeError("text must be a string")
 text = re.sub(r"(?<!\d)(?:\+?91[-\s]?)?[6-9]\d{9}(?!\d)", "[PHONE_REDACTED]", text)
 return re.sub(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "[EMAIL_REDACTED]", text)