"""Record -> text."""

from __future__ import annotations

import json

from arche.logging.clock import iso_utc
from arche.logging.levels import Level
from arche.logging.models import LogRecord
from arche.logging.protocols import Codec
from arche.logging.serialization import JsonCodec

_RESET = "\x1b[0m"
_COLORS = {
    Level.TRACE: "\x1b[90m",
    Level.DEBUG: "\x1b[36m",
    Level.INFO: "\x1b[32m",
    Level.WARNING: "\x1b[33m",
    Level.ERROR: "\x1b[31m",
    Level.CRITICAL: "\x1b[1;41m",
}


def _render(value: object) -> str:
    if isinstance(value, str) and value and not any(c.isspace() or c in '"=' for c in value):
        return value
    try:
        return json.dumps(value, default=str, ensure_ascii=False)
    except TypeError, ValueError:
        return repr(value)


class TextFormatter:
    """``2026-09-29T12:00:00.000Z INFO     arche.db message key=value``"""

    def __init__(self, *, color: bool = False, show_caller: bool = True) -> None:
        self.color = color
        self.show_caller = show_caller

    def format(self, record: LogRecord) -> str:
        level = f"{record.level.name:<8}"
        if self.color:
            level = f"{_COLORS[record.level]}{level}{_RESET}"
        parts = [iso_utc(record.timestamp), level, record.logger, record.message]
        if self.show_caller and record.caller is not None:
            parts.append(f"({record.caller.module}:{record.caller.function}:{record.caller.line})")
        if record.fields:
            parts.append(
                " ".join(f"{key}={_render(value)}" for key, value in record.fields.items())
            )
        line = " ".join(parts)
        if record.exception:
            line += "\n" + record.exception
        return line


class JsonFormatter:
    """One JSON object per line, produced by any ``Codec``."""

    def __init__(self, codec: Codec | None = None) -> None:
        self.codec: Codec = codec or JsonCodec()

    def format(self, record: LogRecord) -> str:
        return self.codec.encode(record).decode("utf-8")
