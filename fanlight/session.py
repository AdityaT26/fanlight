"""The demo's cookie: which reader a browser is, kept across visits.

The cookie holds the reader id and an HMAC of it, so a browser cannot make up
a cookie for someone else's reader. It is HttpOnly (page scripts never see it)
and SameSite=Lax. When accounts arrive, the same signed cookie can carry a user
id instead; nothing else here needs to change.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import os
import secrets
from pathlib import Path
from typing import Any

log = logging.getLogger("fanlight")

COOKIE = "fanlight_demo"
MAX_AGE = 180 * 24 * 3600  # 180 days, renewed on every visit
_VERSION = "v1"


def session_key(settings: Any) -> bytes:
    """The signing key: ``FANLIGHT_SECRET``, else derived from the store's URI
    (stable across restarts on hosts that wipe the disk), else a random key
    saved next to the SQLite database."""
    if settings.session_secret:
        return hashlib.sha256(b"fanlight-session\0" + settings.session_secret.encode()).digest()
    if settings.store_uri:
        return hashlib.sha256(b"fanlight-session-store\0" + settings.store_uri.encode()).digest()
    path = Path(settings.state_dir) / "session.key"
    try:
        if path.exists():
            key = path.read_bytes()
            if len(key) >= 32:
                return key
        path.parent.mkdir(parents=True, exist_ok=True)
        key = secrets.token_bytes(32)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(key)
        return key
    except OSError as exc:  # read-only disk: cookies last until the next restart
        log.warning("Could not keep a session key in %s (%s); demo cookies reset on restart", path, exc)
        return secrets.token_bytes(32)


class Signer:
    def __init__(self, key: bytes) -> None:
        self._key = key

    def _mac(self, value: str) -> str:
        digest = hmac.new(self._key, f"{_VERSION}:{value}".encode(), hashlib.sha256).digest()
        return base64.urlsafe_b64encode(digest[:24]).decode().rstrip("=")

    def sign(self, value: str) -> str:
        return f"{_VERSION}.{value}.{self._mac(value)}"

    def unsign(self, token: str | None) -> str | None:
        """The value inside a token, or None if it is missing, malformed or forged."""
        if not token or len(token) > 200:
            return None
        parts = token.split(".")
        if len(parts) != 3 or parts[0] != _VERSION or not parts[1]:
            return None
        return parts[1] if hmac.compare_digest(parts[2], self._mac(parts[1])) else None
