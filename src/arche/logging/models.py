"""Plain data the logging module passes around."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from arche.logging.levels import Level

ExcInfo = bool | BaseException | None
Fields = Mapping[str, object]


@dataclass(frozen=True, slots=True)
class Caller:
    module: str
    function: str
    line: int


@dataclass(frozen=True, slots=True)
class LogRecord:
    """One immutable log event. Sinks, formatters and codecs all speak this type."""

    timestamp: float
    level: Level
    logger: str
    message: str
    fields: Fields = field(default_factory=dict)
    exception: str | None = None
    caller: Caller | None = None
    process: int = 0
    thread: str = ""
