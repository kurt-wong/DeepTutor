"""Short-lived submission proof shared with the QCore Student API.

Kept dependency-free so the wire format can be tested without the full
DeepTutor runtime.
"""
from __future__ import annotations

import hashlib
import hmac
import time

TOKEN_VERSION = "v1"


def mint_submission_token(
    secret: str,
    question_id: str,
    revision_id: str,
    *,
    ttl_seconds: int = 300,
    now: int | None = None,
) -> str | None:
    secret = (secret or "").strip()
    if not secret:
        return None
    expires_at = int(time.time() if now is None else now) + ttl_seconds
    payload = f"{question_id}|{revision_id}|{expires_at}"
    signature = hmac.new(
        secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    return f"{TOKEN_VERSION}.{expires_at}.{signature}"
