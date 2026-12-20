"""Logging that works before a logger exists.

Every module that logs has the same start-up problem: it runs (and has things to say) before
the logging module is connected, and logging in turn may want settings from a module that is
not up yet. ``DeferredLogger`` breaks the cycle: messages are kept (bounded) until a real
logger is attached, then replayed in order.
"""

from __future__ import annotations

import contextlib
import threading
from collections import deque
from typing import Any, Protocol, runtime_checkable

ExcInfo = bool | BaseException | None


@runtime_checkable
class LogTarget(Protocol):
    """The slice of a logger other modules need. ``arche.logging.LoggerProtocol`` satisfies it."""

    def debug(
        self, message: str, *args: object, exc_info: Any = None, **fields: object
    ) -> None: ...

    def info(self, message: str, *args: object, exc_info: Any = None, **fields: object) -> None: ...

    def warning(
        self, message: str, *args: object, exc_info: Any = None, **fields: object
    ) -> None: ...

    def error(
        self, message: str, *args: object, exc_info: Any = None, **fields: object
    ) -> None: ...


_Pending = tuple[str, str, tuple[object, ...], dict[str, object]]

_CATCH_UP_ROUNDS = 3


class DeferredLogger:
    def __init__(self, limit: int = 200) -> None:
        self._lock = threading.Lock()
        self._pending: deque[_Pending] = deque(maxlen=limit)
        self._target: LogTarget | None = None

    @property
    def attached(self) -> bool:
        return self._target is not None

    @property
    def pending(self) -> int:
        with self._lock:
            return len(self._pending)

    def attach(self, target: LogTarget) -> None:
        """Replay what was held back, then send everything from now on to ``target``.

        Messages logged *during* the replay (by another thread, or by the target itself) queue
        behind the backlog, so the order survives. The number of catch-up rounds is bounded,
        so a chatty source cannot keep the replay going for ever.
        """
        for _ in range(_CATCH_UP_ROUNDS):
            batch = self._drain(publish=None)
            if not batch:
                break
            self._replay(target, batch)
        self._replay(target, self._drain(publish=target))

    def _drain(self, *, publish: LogTarget | None) -> list[_Pending]:
        with self._lock:
            batch = list(self._pending)
            self._pending.clear()
            if publish is not None:
                self._target = publish
            return batch

    def _replay(self, target: LogTarget, batch: list[_Pending]) -> None:
        for level, message, args, fields in batch:
            self._send(target, level, message, args, {**fields, "deferred": True})

    def debug(self, message: str, *args: object, **fields: Any) -> None:
        self._emit("debug", message, args, fields)

    def info(self, message: str, *args: object, **fields: Any) -> None:
        self._emit("info", message, args, fields)

    def warning(self, message: str, *args: object, **fields: Any) -> None:
        self._emit("warning", message, args, fields)

    def error(self, message: str, *args: object, **fields: Any) -> None:
        self._emit("error", message, args, fields)

    def _emit(
        self, level: str, message: str, args: tuple[object, ...], fields: dict[str, Any]
    ) -> None:
        with self._lock:
            target = self._target
            if target is None:
                self._pending.append((level, message, args, fields))
                return
        self._send(target, level, message, args, fields)

    @staticmethod
    def _send(
        target: LogTarget,
        level: str,
        message: str,
        args: tuple[object, ...],
        fields: dict[str, Any],
    ) -> None:
        with contextlib.suppress(Exception):  # reporting must never break the caller
            getattr(target, level)(message, *args, **fields)
