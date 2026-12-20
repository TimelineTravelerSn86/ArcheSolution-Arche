"""Values and snapshots <-> text/bytes, plus the revision token."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from enum import Enum
from pathlib import PurePath
from typing import Any


def normalize(value: object) -> Any:
    """Reduce a typed setting value to JSON-native data (enums by name, paths as text)."""
    if isinstance(value, Enum):
        return value.name
    if value is None or isinstance(value, bool | int | float | str):
        return value
    if isinstance(value, PurePath):
        return str(value)
    if isinstance(value, Mapping):
        return {str(k): normalize(v) for k, v in value.items()}
    if isinstance(value, set | frozenset):
        return sorted((normalize(v) for v in value), key=repr)
    if isinstance(value, list | tuple):
        return [normalize(v) for v in value]
    return str(value)


class JsonValueCodec:
    """One value as compact JSON. Reading back gives JSON-native data; the setting's own
    ``cast`` turns it into the real type (``"DEBUG"`` -> ``Level.DEBUG``, ``"x"`` -> ``Path``).
    """

    def encode(self, value: object) -> str:
        return json.dumps(normalize(value), ensure_ascii=False, separators=(",", ":"))

    def decode(self, text: str) -> object:
        value: object = json.loads(text)
        return value


class JsonSnapshotCodec:
    """A snapshot as pretty, key-sorted JSON (stable, diff-friendly)."""

    def dumps(self, snapshot: Mapping[str, object]) -> bytes:
        payload = json.dumps(normalize(snapshot), ensure_ascii=False, indent=2, sort_keys=True)
        return (payload + "\n").encode("utf-8")

    def loads(self, data: bytes) -> dict[str, object]:
        raw = json.loads(data)
        if not isinstance(raw, dict):
            raise ValueError("a settings snapshot must be a JSON object")
        return {str(k): v for k, v in raw.items()}


def fingerprint(snapshot: Mapping[str, object]) -> str:
    """Short stable hash of effective settings; changes whenever any value changes.

    Consumers can keep it next to anything derived from settings and compare it later to
    know whether that thing is stale. It identifies content, it is not a secret.
    """
    payload = json.dumps(normalize(snapshot), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
