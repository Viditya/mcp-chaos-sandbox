# KALKI Private Chat Offline Engine

`backend/private_chat_engine.py` is a deterministic local evidence layer for private chat exports and OCR text.

## Properties

- No network calls, API keys, cloud model, or hosted inference.
- Parses WhatsApp-style lines while retaining line number, sender, date, and time.
- Emits bounded categories for travel, rooms/stays, phone/contact, secrecy/deletion, relationship language, and media.
- Redacts phone numbers and email addresses before optional display.
- Keeps direct text evidence separate from interpretation.
- Explicitly disables identity, consent, sexual-activity, and unwritten-event inference.

## Local vision handoff

A local VLM can OCR a photographed chat screen. Pass the resulting text to `analyze_export`; the OCR image itself is not uploaded by KALKI. The VLM output should preserve the image id and page/frame metadata outside the message text so evidence remains traceable.

## Upload and archive bounds

The upload endpoint reads in bounded chunks and rejects files over 50 MB before parsing. ZIP input is limited to four nested archive levels, 2,000 aggregate entries, and 50 MB of declared uncompressed data. PDF extraction is limited to 1000 pages and 50 MB of extracted text; encrypted, scanned, malformed, or empty PDFs fail with a validation error. ZIP paths are validated and media files are inventoried only; their bytes are not interpreted or sent to an external service.

## Integration

The authenticated FastAPI route is `/api/v1/private-chat/analyze`. The same function is exposed through the local stdio MCP server as `analyze_private_chat`. Any model call remains an optional operator-side OCR step; the core evidence engine remains offline and deterministic.

## Example

```python
from backend.private_chat_engine import analyze_export
report = analyze_export(exported_text)
```

## Resilience loop

The engine normalizes Unicode, preserves multiline OCR/export continuations, and classifies
visible sensitivity markers without stopping analysis. A sensitivity result is a bounded label
(sensitive_text_marker) with a message count and visible_text_only scope. It does not describe
intimate content, identify people, infer consent or sexual activity, or invent events.

Malformed OCR lines are retained as continuations of the preceding message when possible. Input
is bounded to 10,000,000 characters so local processing remains predictable. The API and MCP
surfaces keep the same local deterministic contract and report api_calls: 0.

This resilience is intentionally different from an uncensored inference bypass: the system can
process sensitive text safely, but only reports what is visibly present in the supplied text.
