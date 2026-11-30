"""Small security helpers: ids, keyed hashes for short secrets, constant-time compare."""

from __future__ import annotations

import hashlib
import hmac
import secrets


def new_id() -> str:
    """Opaque random id. Mongo adapters store it as the document _id (string)."""
    return secrets.token_hex(12)


def numeric_code(digits: int) -> str:
    return str(secrets.randbelow(10**digits)).zfill(digits)


def keyed_hash(value: str, pepper: str) -> str:
    """HMAC-SHA256 of a short secret (OTP, refresh token). Store this, never the raw value."""
    return hmac.new(pepper.encode(), value.encode(), hashlib.sha256).hexdigest()


def safe_equal(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


def derived_code(pepper: str, *parts: str, digits: int = 4) -> str:
    """Deterministic numeric code derived from secret pepper + parts.

    Used for the meeting start code: the backend can show it to the customer and
    verify it from the companion without ever storing the code itself.
    """
    mac = hmac.new(pepper.encode(), ":".join(parts).encode(), hashlib.sha256).digest()
    return str(int.from_bytes(mac[:8], "big") % 10**digits).zfill(digits)
