"""Shared bearer-token authentication for FastAPI contracts."""

from __future__ import annotations

import hmac
import os

from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

bearer_scheme = HTTPBearer(auto_error=True)


def require_bearer_token(
    credentials: HTTPAuthorizationCredentials = Depends(bearer_scheme),
) -> str:
    expected = os.getenv("SANDBOX_BEARER_TOKEN")
    if not expected or expected == "replace-with-a-random-local-token" or len(expected) < 32:
        raise HTTPException(status_code=503, detail="SANDBOX_BEARER_TOKEN is not configured.")
    if not hmac.compare_digest(credentials.credentials, expected):
        raise HTTPException(status_code=401, detail="Invalid bearer token.")
    return credentials.credentials
