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

## Integration

The authenticated FastAPI route is `/api/v1/private-chat/analyze`. The same function is exposed through the local stdio MCP server as `analyze_private_chat`. Any model call remains an optional operator-side OCR step; the core evidence engine remains offline and deterministic.

## Example

```python
from backend.private_chat_engine import analyze_export
report = analyze_export(exported_text)
```