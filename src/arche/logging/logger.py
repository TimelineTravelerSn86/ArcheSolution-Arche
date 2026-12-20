"""The Logger: filtering, enrichment and fan-out to sinks."""

from __future__ import annotations

import contextlib
import os
import sys
import threading
import traceback
from collections.abc import Iterable, Mapping
from types import TracebackType
from typing import Self

from arche.logging.clock import SystemClock
from arche.logging.context import current_context
from arche.logging.levels import Level, LevelLike
from arche.logging.models import Caller, ExcInfo, LogRecord
from arche.logging.properties import LoggingConfig
from arche.logging.protocols import Clock, LoggingSettings, RecordFilter, Sink


class _Hub:
    """State shared by a logger and every logger derived from it."""

    __slots__ = ("clock", "filters", "lock", "sinks")

    def __init__(
        self, sinks: Iterable[Sink], filters: Iterable[RecordFilter], clock: Clock
    ) -> None:
        self.sinks: list[Sink] = list(sinks)
        self.filters: list[RecordFilter] = list(filters)
        self.clock = clock
        self.lock = threading.RLock()


def _render_message(message: str, args: tuple[object, ...]) -> str:
    if not args:
        return str(message)
    try:
        return message % args
    except TypeError, ValueError, KeyError:
        return f"{message} {args!r}"


def _format_exception(exc_info: ExcInfo) -> str | None:
    if exc_info is None or exc_info is False:
        return None
    exc = sys.exc_info()[1] if exc_info is True else exc_info
    if exc is None:
        return None
    return "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)).rstrip("\n")


def _report(sink: object, exc: Exception) -> None:
    with contextlib.suppress(Exception):  # reporting must never raise either
        print(f"arche.logging: {type(sink).__name__} failed: {exc!r}", file=sys.stderr)


class Logger:
    """Structured logger.

    Settings arrive through the constructor (``LoggingSettings`` or anything with ``log_*``
    attributes, or ``None`` for defaults), so this class never needs a settings module.
    ``bind`` and ``child`` return cheap views sharing the same sinks.
    """

    def __init__(
        self,
        name: str = "arche",
        settings: LoggingSettings | None = None,
        *,
        sinks: Iterable[Sink] = (),
        filters: Iterable[RecordFilter] = (),
        clock: Clock | None = None,
    ) -> None:
        self._name = name
        self._config = LoggingConfig(settings)
        self._hub = _Hub(sinks, filters, clock or SystemClock())
        self._bound: Mapping[str, object] = {}

    # -- identity ---------------------------------------------------------------------
    @property
    def name(self) -> str:
        return self._name

    @property
    def config(self) -> LoggingConfig:
        return self._config

    @property
    def sinks(self) -> tuple[Sink, ...]:
        with self._hub.lock:
            return tuple(self._hub.sinks)

    # -- wiring -----------------------------------------------------------------------
    def add_sink(self, sink: Sink) -> None:
        with self._hub.lock:
            self._hub.sinks.append(sink)

    def remove_sink(self, sink: Sink) -> None:
        with self._hub.lock:
            self._hub.sinks.remove(sink)

    def add_filter(self, record_filter: RecordFilter) -> None:
        with self._hub.lock:
            self._hub.filters.append(record_filter)

    # -- derived loggers --------------------------------------------------------------
    def bind(self, **fields: object) -> Logger:
        """Same logger with extra fields on every record."""
        return self._derive(self._name, {**self._bound, **fields})

    def child(self, suffix: str) -> Logger:
        """``arche`` -> ``arche.<suffix>``."""
        return self._derive(f"{self._name}.{suffix}", self._bound)

    def _derive(self, name: str, bound: Mapping[str, object]) -> Logger:
        clone = object.__new__(type(self))
        clone._name = name
        clone._config = self._config
        clone._hub = self._hub
        clone._bound = bound
        return clone

    # -- logging ----------------------------------------------------------------------
    def is_enabled_for(self, level: LevelLike) -> bool:
        return Level.parse(level) >= self._config.level

    def log(
        self,
        level: LevelLike,
        message: str,
        *args: object,
        exc_info: ExcInfo = None,
        **fields: object,
    ) -> None:
        self._emit(Level.parse(level), message, args, exc_info, fields)

    def trace(
        self, message: str, *args: object, exc_info: ExcInfo = None, **fields: object
    ) -> None:
        self._emit(Level.TRACE, message, args, exc_info, fields)

    def debug(
        self, message: str, *args: object, exc_info: ExcInfo = None, **fields: object
    ) -> None:
        self._emit(Level.DEBUG, message, args, exc_info, fields)

    def info(self, message: str, *args: object, exc_info: ExcInfo = None, **fields: object) -> None:
        self._emit(Level.INFO, message, args, exc_info, fields)

    def warning(
        self, message: str, *args: object, exc_info: ExcInfo = None, **fields: object
    ) -> None:
        self._emit(Level.WARNING, message, args, exc_info, fields)

    def error(
        self, message: str, *args: object, exc_info: ExcInfo = None, **fields: object
    ) -> None:
        self._emit(Level.ERROR, message, args, exc_info, fields)

    def critical(
        self, message: str, *args: object, exc_info: ExcInfo = None, **fields: object
    ) -> None:
        self._emit(Level.CRITICAL, message, args, exc_info, fields)

    def exception(
        self, message: str, *args: object, exc_info: ExcInfo = True, **fields: object
    ) -> None:
        """ERROR with the active exception's traceback attached."""
        self._emit(Level.ERROR, message, args, exc_info, fields)

    def _emit(
        self,
        level: Level,
        message: str,
        args: tuple[object, ...],
        exc_info: ExcInfo,
        fields: Mapping[str, object],
    ) -> None:
        if level < self._config.level:
            return
        caller: Caller | None = None
        if self._config.capture_caller:
            frame = sys._getframe(2)
            caller = Caller(
                str(frame.f_globals.get("__name__", "?")), frame.f_code.co_name, frame.f_lineno
            )
        record = LogRecord(
            timestamp=self._hub.clock.now(),
            level=level,
            logger=self._name,
            message=_render_message(message, args),
            fields={**current_context(), **self._bound, **fields},
            exception=_format_exception(exc_info),
            caller=caller,
            process=os.getpid(),
            thread=threading.current_thread().name,
        )
        with self._hub.lock:
            filters = tuple(self._hub.filters)
            sinks = tuple(self._hub.sinks)
        if any(not f.allows(record) for f in filters):
            return
        for sink in sinks:
            try:
                sink.emit(record)
            except Exception as exc:  # logging must never break the caller
                _report(sink, exc)

    # -- lifecycle --------------------------------------------------------------------
    def flush(self) -> None:
        for sink in self.sinks:
            try:
                sink.flush()
            except Exception as exc:
                _report(sink, exc)

    def close(self) -> None:
        """Flush and close every sink. Safe to call more than once."""
        for sink in self.sinks:
            try:
                sink.flush()
                sink.close()
            except Exception as exc:
                _report(sink, exc)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()
