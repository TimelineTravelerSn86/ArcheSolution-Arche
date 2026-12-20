"""Record <-> bytes."""

from __future__ import annotations

import json
from typing import Any

from arche.logging.clock import iso_utc
from arche.logging.levels import Level
from arche.logging.models import Caller, LogRecord


def _fallback(value: object) -> str:
    return str(value)


class JsonCodec:
    """Compact JSON, one object per record. Unknown value types are stringified."""

    def encode(self, record: LogRecord) -> bytes:
        payload: dict[str, Any] = {
            "ts": record.timestamp,
            "time": iso_utc(record.timestamp),
            "level": record.level.name,
            "logger": record.logger,
            "message": record.message,
            "fields": dict(record.fields),
            "exception": record.exception,
            "caller": None
            if record.caller is None
            else {
                "module": record.caller.module,
                "function": record.caller.function,
                "line": record.caller.line,
            },
            "process": record.process,
            "thread": record.thread,
        }
        return json.dumps(
            payload, default=_fallback, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")

    def decode(self, data: bytes) -> LogRecord:
        raw = json.loads(data)
        caller = raw.get("caller")
        return LogRecord(
            timestamp=float(raw["ts"]),
            level=Level.parse(raw["level"]),
            logger=raw["logger"],
            message=raw["message"],
            fields=dict(raw.get("fields") or {}),
            exception=raw.get("exception"),
            caller=Caller(**caller) if caller else None,
            process=int(raw.get("process", 0)),
            thread=str(raw.get("thread", "")),
        )
