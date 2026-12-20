"""Every contract of the logging module. Implementations depend on these, never on each other."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol, runtime_checkable

from arche.logging.levels import Level, LevelLike
from arche.logging.models import ExcInfo, LogRecord


@runtime_checkable
class Clock(Protocol):
    def now(self) -> float: ...


@runtime_checkable
class Formatter(Protocol):
    def format(self, record: LogRecord) -> str: ...


@runtime_checkable
class RecordFilter(Protocol):
    def allows(self, record: LogRecord) -> bool: ...


@runtime_checkable
class Codec(Protocol):
    """Record <-> bytes. Used by JSON output, sqlite storage and any future transport."""

    def encode(self, record: LogRecord) -> bytes: ...

    def decode(self, data: bytes) -> LogRecord: ...


@runtime_checkable
class NameStrategy(Protocol):
    """Decides log file names, including which sibling files belong to the same family."""

    def filename(self, base: str) -> str: ...

    def pattern(self, base: str) -> str: ...


@runtime_checkable
class Sink(Protocol):
    """A destination for records."""

    def emit(self, record: LogRecord) -> None: ...

    def flush(self) -> None: ...

    def close(self) -> None: ...


@runtime_checkable
class LoggerProtocol(Protocol):
    """What other modules should depend on when they need to log."""

    @property
    def name(self) -> str: ...

    def is_enabled_for(self, level: LevelLike) -> bool: ...

    def log(
        self,
        level: LevelLike,
        message: str,
        *args: object,
        exc_info: ExcInfo = None,
        **fields: object,
    ) -> None: ...

    def trace(
        self, message: str, *args: object, exc_info: ExcInfo = None, **fields: object
    ) -> None: ...

    def debug(
        self, message: str, *args: object, exc_info: ExcInfo = None, **fields: object
    ) -> None: ...

    def info(
        self, message: str, *args: object, exc_info: ExcInfo = None, **fields: object
    ) -> None: ...

    def warning(
        self, message: str, *args: object, exc_info: ExcInfo = None, **fields: object
    ) -> None: ...

    def error(
        self, message: str, *args: object, exc_info: ExcInfo = None, **fields: object
    ) -> None: ...

    def critical(
        self, message: str, *args: object, exc_info: ExcInfo = None, **fields: object
    ) -> None: ...

    def exception(
        self, message: str, *args: object, exc_info: ExcInfo = True, **fields: object
    ) -> None: ...

    def bind(self, **fields: object) -> LoggerProtocol: ...

    def child(self, suffix: str) -> LoggerProtocol: ...


@runtime_checkable
class LoggingSettings(Protocol):
    """The settings this module reserves.

    A future settings module (for example pydantic-settings) satisfies this by declaring
    fields with these names. At runtime a partial source is fine: missing keys fall back to
    the defaults declared in ``properties.LoggingConfig``.
    """

    @property
    def log_level(self) -> str: ...

    @property
    def log_format(self) -> str: ...

    @property
    def log_console(self) -> bool: ...

    @property
    def log_color(self) -> bool: ...

    @property
    def log_to_file(self) -> bool: ...

    @property
    def log_dir(self) -> Path: ...

    @property
    def log_file_name(self) -> str: ...

    @property
    def log_max_bytes(self) -> int: ...

    @property
    def log_max_files(self) -> int: ...

    @property
    def log_hashed_names(self) -> bool: ...

    @property
    def log_to_sqlite(self) -> bool: ...

    @property
    def log_sqlite_path(self) -> Path: ...

    @property
    def log_sqlite_max_rows(self) -> int: ...

    @property
    def log_use_queue(self) -> bool: ...

    @property
    def log_queue_size(self) -> int: ...

    @property
    def log_capture_caller(self) -> bool: ...


__all__ = [
    "Clock",
    "Codec",
    "Formatter",
    "Level",
    "LoggerProtocol",
    "LoggingSettings",
    "NameStrategy",
    "RecordFilter",
    "Sink",
]
