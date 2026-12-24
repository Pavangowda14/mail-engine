"""One API key for now (later: a key per customer)."""

import secrets

from fastapi import Header, HTTPException

from engine.config import get_settings


def require_api_key(authorization: str = Header(default="")) -> None:
    settings = get_settings()
    if not settings.api_key:
        if settings.app_env != "local":
            raise HTTPException(503, "API_KEY is not configured")
        return
    token = authorization.removeprefix("Bearer ").strip()
    if not secrets.compare_digest(token, settings.api_key):
        raise HTTPException(401, "Invalid API key")
