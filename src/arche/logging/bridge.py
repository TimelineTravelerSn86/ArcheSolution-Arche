"""Route the standard library's logging into an arche logger."""

from __future__ import annotations

import logging as stdlib

from arche.logging.levels import Level
from arche.logging.protocols import LoggerProtocol


class StdlibBridge(stdlib.Handler):
    """A ``logging.Handler`` that forwards records, so third-party libraries share your sinks."""

    def __init__(self, target: LoggerProtocol, level: int = stdlib.NOTSET) -> None:
        super().__init__(level)
        self._target = target

    def emit(self, record: stdlib.LogRecord) -> None:
        try:
            level = Level.from_number(record.levelno)
            target = self._target.child(record.name)
            if not target.is_enabled_for(level):
                return
            exc = record.exc_info[1] if record.exc_info else None
            target.log(level, record.getMessage(), exc_info=exc)
        except Exception:
            self.handleError(record)


def install_stdlib_bridge(
    target: LoggerProtocol,
    *,
    level: int = stdlib.NOTSET,
    root_level: int | None = None,
    root: stdlib.Logger | None = None,
) -> StdlibBridge:
    """Attach a bridge to the root logger (or ``root``). Remove it with ``root.removeHandler``."""
    bridge = StdlibBridge(target, level)
    destination = root if root is not None else stdlib.getLogger()
    destination.addHandler(bridge)
    if root_level is not None:
        destination.setLevel(root_level)
    return bridge
