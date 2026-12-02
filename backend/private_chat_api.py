"""Authenticated local API for deterministic private-chat evidence analysis."""
from __future__ import annotations
from typing import Any
from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field
try:
    from .auth import require_bearer_token
    from .private_chat_engine import MAX_INPUT_CHARS, analyze_export, redact_text
    from .private_chat_ingestion import ingest_file
except ImportError:
    from auth import require_bearer_token
    from private_chat_engine import MAX_INPUT_CHARS, analyze_export, redact_text
    from private_chat_ingestion import ingest_file
router = APIRouter(prefix="/api/v1/private-chat", tags=["private-chat"])
class ChatAnalysisRequest(BaseModel):
    text: str = Field(min_length=1, max_length=MAX_INPUT_CHARS)
    redact: bool = True
    top_terms: int = Field(default=30, ge=1, le=100)
@router.post("/analyze", dependencies=[Depends(require_bearer_token)])
def analyze_private_chat(payload: ChatAnalysisRequest) -> dict[str, Any]:
    source = redact_text(payload.text) if payload.redact else payload.text
    result = analyze_export(source, top_terms=payload.top_terms)
    result["redacted_before_analysis"] = payload.redact
    return result

@router.post("/upload")
async def upload_private_chat(
    file: UploadFile = File(...),
    redact: bool = True,
    top_terms: int = Query(default=30, ge=1, le=100),
    include_text: bool = Query(default=False),
    _token: str = Depends(require_bearer_token),
) -> dict[str, Any]:
    if not file.filename:
        raise HTTPException(status_code=400, detail="filename is required")
    data = bytearray()
    try:
        while True:
            remaining = MAX_INPUT_CHARS - len(data)
            chunk = await file.read(min(64 * 1024, remaining + 1))
            if not chunk:
                break
            data.extend(chunk)
            if len(data) > MAX_INPUT_CHARS:
                raise HTTPException(
                    status_code=413,
                    detail=f"file exceeds the {MAX_INPUT_CHARS}-byte upload limit",
                )
        ingested = ingest_file(file.filename, bytes(data))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        await file.close()
    source = redact_text(ingested["text"]) if redact else ingested["text"]
    result = analyze_export(source, top_terms=top_terms) if source.strip() else {
        "status": "processed",
        "engine": "kalki.private_chat.offline.v1",
        "mode": "local_deterministic",
        "api_calls": 0,
        "messages_parsed": 0,
        "category_counts": {},
        "evidence": [],
        "top_terms": [],
        "sensitivity": {"sensitive_content_detected": False, "labels": [], "message_count": 0, "scope": "visible_text_only"},
        "inference_policy": {"direct_text_evidence": True, "photo_or_ocr_provenance_required": True, "identity_inference": False, "consent_inference": False, "sexual_activity_inference": False, "unwritten_events": False},
    }
    result["file"] = {k: v for k, v in ingested.items() if k != "text"}
    if include_text:
        result["extracted_text"] = source
    result["redacted_before_analysis"] = redact
    return result
