"""Shared bearer-token authentication for FastAPI contracts."""

from __future__ import annotations

import hmac
import os

from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

bearer_scheme = HTTPBearer(auto_error=True)


def configured_bearer_token() -> str | None:
    token = os.getenv("SANDBOX_BEARER_TOKEN")
    if (
        not token
        or token == "replace-with-a-random-local-token"
        or len(token) < 32
        or not token.isascii()
        or token.strip() != token
    ):
        return None
    return token


def require_bearer_token(
    credentials: HTTPAuthorizationCredentials = Depends(bearer_scheme),
) -> str:
    expected = configured_bearer_token()
    if expected is None:
        raise HTTPException(status_code=503, detail="SANDBOX_BEARER_TOKEN is not configured.")
    if not credentials.credentials.isascii() or not hmac.compare_digest(credentials.credentials, expected):
        raise HTTPException(status_code=401, detail="Invalid bearer token.")
    return credentials.credentials
