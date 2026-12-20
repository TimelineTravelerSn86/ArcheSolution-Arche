"""Secrets and what is kept of them.

Every secret here is long and random, so a plain fast hash is enough to keep a copy that is
useless if the database leaks (no salt or stretching is needed for 256 random bits).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets

#: Every API token starts with this, so that a leaked one is recognisable (by people and by
#: secret scanners) and so that a session secret is never mistaken for one.
TOKEN_PREFIX = "nxs_"  # noqa: S105


def new_token(nbytes: int = 32) -> str:
    """A URL-safe secret of ``nbytes`` random bytes."""
    return secrets.token_urlsafe(nbytes)


def new_id(nbytes: int = 8) -> str:
    """A short public identifier (hex), for things that are named but not secret."""
    return secrets.token_hex(nbytes)


def hash_token(token: str) -> str:
    """What the database keeps instead of a secret."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def pkce_challenge(verifier: str) -> str:
    """RFC 7636's ``S256`` challenge for a verifier."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def same(first: str, second: str) -> bool:
    """Compare two secrets (or hashes of them) without leaking where they differ."""
    return hmac.compare_digest(first.encode("utf-8"), second.encode("utf-8"))
