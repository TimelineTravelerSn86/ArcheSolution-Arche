"""Stats and task records <-> JSON bytes."""

from __future__ import annotations

import json
from typing import Any

from arche.pool.models import PoolStats, TaskInfo


class JsonStatsCodec:
    """Pretty, key-sorted JSON (stable and diff-friendly)."""

    def dumps(self, value: PoolStats | TaskInfo) -> bytes:
        payload = json.dumps(value.to_dict(), indent=2, sort_keys=True)
        return (payload + "\n").encode("utf-8")

    def loads(self, data: bytes) -> dict[str, Any]:
        raw = json.loads(data)
        if not isinstance(raw, dict):
            raise ValueError("pool stats must be a JSON object")
        return {str(key): value for key, value in raw.items()}
