"""What the providers share: building URLs and reading the usual OAuth token answer."""

from __future__ import annotations

from collections.abc import Mapping
from urllib.parse import urlencode

from nixstudio.auth.errors import ProviderError
from nixstudio.auth.models import HttpReply


def build_url(base: str, params: Mapping[str, str]) -> str:
    return f"{base}?{urlencode(params)}"


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def access_token(reply: HttpReply, provider: str) -> str:
    """The ``access_token`` of a token endpoint's answer. Providers refuse a bad code with an
    HTTP error (Google) or with a 200 that carries an ``error`` field (GitHub); both end up
    as one ``ProviderError`` naming only the provider's short error code."""
    data = reply.data
    if reply.status == 200 and isinstance(data, dict):
        token = data.get("access_token")
        if isinstance(token, str) and token:
            return token
    reason = ""
    if isinstance(data, dict) and isinstance(data.get("error"), str):
        reason = f": {data['error'][:60]}"
    raise ProviderError(f"{provider} did not accept the sign-in{reason}")


def text_of(value: object) -> str | None:
    """A non-empty string, or None."""
    return value.strip() if isinstance(value, str) and value.strip() else None


def https_url(value: object) -> str | None:
    """An https address (avatars), or None: anything else is not shown."""
    text = text_of(value)
    return text if text is not None and text.startswith("https://") and len(text) <= 500 else None
