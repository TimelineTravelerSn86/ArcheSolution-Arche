"""Hide secrets that travel inside strings."""

from __future__ import annotations

import re

_URL_PASSWORD = re.compile(r"(?P<scheme>[A-Za-z][A-Za-z0-9+.\-]*://)(?P<user>[^/\s:@]*):[^/\s@]+@")


def redact_url(text: str) -> str:
    """``redis://user:hunter2@host`` -> ``redis://user:***@host`` (any URL inside ``text``)."""
    return _URL_PASSWORD.sub(lambda match: f"{match['scheme']}{match['user']}:***@", text)
