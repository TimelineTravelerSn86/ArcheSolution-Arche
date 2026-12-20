"""Build a ready-to-use Logger from settings."""

from __future__ import annotations

import atexit
from collections.abc import Iterable

from arche.logging.formatters import JsonFormatter
from arche.logging.logger import Logger
from arche.logging.naming import HashedNameStrategy, PlainNameStrategy
from arche.logging.properties import LoggingConfig
from arche.logging.protocols import Clock, Formatter, LoggingSettings, Sink
from arche.logging.sinks import ConsoleSink, QueuedSink, RotatingFileSink, SqliteSink


def create_logger(
    settings: LoggingSettings | None = None,
    *,
    name: str = "arche",
    clock: Clock | None = None,
    extra_sinks: Iterable[Sink] = (),
) -> Logger:
    """Console/file/sqlite sinks chosen by ``log_*`` settings; closed automatically at exit."""
    config = LoggingConfig(settings)
    if config.format not in {"text", "json"}:
        raise ValueError(f'log_format must be "text" or "json", got {config.format!r}')
    as_json = config.format == "json"

    def formatter() -> Formatter | None:
        return JsonFormatter() if as_json else None

    sinks: list[Sink] = []
    if config.console:
        sinks.append(ConsoleSink(color=None if config.color else False, formatter=formatter()))
    slow: list[Sink] = []
    if config.to_file:
        naming = HashedNameStrategy() if config.hashed_names else PlainNameStrategy()
        slow.append(
            RotatingFileSink(
                config.directory,
                config.file_name,
                max_bytes=config.max_bytes,
                max_files=config.max_files,
                naming=naming,
                formatter=formatter(),
            )
        )
    if config.to_sqlite:
        slow.append(SqliteSink(config.sqlite_path, max_rows=config.sqlite_max_rows))
    sinks.extend(QueuedSink(s, maxsize=config.queue_size) if config.use_queue else s for s in slow)
    sinks.extend(extra_sinks)

    logger = Logger(name, settings, sinks=sinks, clock=clock)
    atexit.register(logger.close)
    return logger
