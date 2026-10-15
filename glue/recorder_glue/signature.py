"""Attendee signs every webhook: HMAC-SHA256 over canonical JSON (sorted keys, compact separators), keyed with the base64-decoded project secret, base64-encoded in X-Webhook-Signature."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json


def canonical_json(payload: dict) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


def sign(secret_b64: str, payload: dict) -> str:
    key = base64.b64decode(secret_b64)
    digest = hmac.new(key, canonical_json(payload), hashlib.sha256).digest()
    return base64.b64encode(digest).decode("ascii")


def verify(secret_b64: str, payload: dict, header_signature: str | None) -> bool:
    if not header_signature:
        return False
    return hmac.compare_digest(sign(secret_b64, payload), header_signature)
