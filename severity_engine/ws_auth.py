"""ws_auth.py — short-lived, single-use WebSocket tickets for the browser-facing
AI WebSockets (/ws/voice, /ws/dispatcher, /ws/chat).

The Next.js server (same origin as the page, CSRF/Origin-checked and
rate-limited — src/app/api/ws-ticket/route.ts) mints a ticket with the shared
WS_TICKET_SECRET; the browser passes it as ?ticket=… when opening the socket;
this module verifies it. That keeps the expensive Novita/Sarvam pipelines
from being driven by anything other than the deployed app (direct scripted
use needs a fresh ticket from the rate-limited endpoint for every connection).

Ticket format: base64url(json payload) + "." + base64url(HMAC-SHA256(payload)).
Payload: {"scope": "voice"|"dispatcher"|"chat", "exp": unix_seconds,
"nonce": random, "sub": optional user id}. Each nonce is accepted once.

WS_AUTH=off disables the check (local development only — never in the
deployed stack, where docker-compose sets WS_TICKET_SECRET).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import threading
import time
from typing import Optional

_used: dict = {}
_lock = threading.Lock()
_MAX_TTL_S = 300


def _b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def auth_enabled() -> bool:
    if os.environ.get("WS_AUTH", "on").strip().lower() in ("off", "false", "0"):
        return False
    return True


def verify_ticket(ticket: Optional[str], scope: str) -> Optional[dict]:
    """Return the payload if the ticket is authentic, unexpired, for this scope
    and not used before; else None."""
    secret = os.environ.get("WS_TICKET_SECRET", "")
    if not secret or not ticket or "." not in ticket:
        return None
    body, sig = ticket.rsplit(".", 1)
    expected = hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest()
    try:
        if not hmac.compare_digest(expected, _b64d(sig)):
            return None
        payload = json.loads(_b64d(body))
    except Exception:
        return None
    now = time.time()
    exp = payload.get("exp")
    nonce = payload.get("nonce")
    if payload.get("scope") != scope or not isinstance(exp, (int, float)) or not isinstance(nonce, str):
        return None
    if exp < now or exp > now + _MAX_TTL_S:
        return None
    with _lock:
        for k in [k for k, v in _used.items() if v < now]:
            del _used[k]
        if nonce in _used:
            return None
        _used[nonce] = exp
    return payload
