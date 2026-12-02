"""Authenticated local API for deterministic private-chat evidence analysis."""
from __future__ import annotations
from typing import Any
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
try:
    from .auth import require_bearer_token
    from .private_chat_engine import MAX_INPUT_CHARS, analyze_export, redact_text
except ImportError:
    from auth import require_bearer_token
    from private_chat_engine import MAX_INPUT_CHARS, analyze_export, redact_text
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