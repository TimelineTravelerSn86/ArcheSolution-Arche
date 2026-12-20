"""arche.logging: structured, modular logging.

This file is only the module's public surface; everything is implemented elsewhere.
"""

from arche.logging import laws as laws  # registers the logging laws
from arche.logging._meta import NAME, VERSION
from arche.logging.api import LogApi
from arche.logging.bridge import StdlibBridge, install_stdlib_bridge
from arche.logging.clock import ManualClock, SystemClock
from arche.logging.context import current_context, log_context
from arche.logging.factory import create_logger
from arche.logging.filters import LevelFilter, NameFilter, SamplingFilter
from arche.logging.formatters import JsonFormatter, TextFormatter
from arche.logging.levels import Level, LevelLike
from arche.logging.logger import Logger
from arche.logging.models import Caller, LogRecord
from arche.logging.naming import HashedNameStrategy, PlainNameStrategy, nix_base32
from arche.logging.properties import LoggingConfig
from arche.logging.protocols import (
    Clock,
    Codec,
    Formatter,
    LoggerProtocol,
    LoggingSettings,
    NameStrategy,
    RecordFilter,
    Sink,
)
from arche.logging.serialization import JsonCodec
from arche.logging.sinks import (
    BaseSink,
    ConsoleSink,
    MemorySink,
    QueuedSink,
    RotatingFileSink,
    SqliteSink,
)

__version__ = VERSION

__all__ = [
    "NAME",
    "BaseSink",
    "Caller",
    "Clock",
    "Codec",
    "ConsoleSink",
    "Formatter",
    "HashedNameStrategy",
    "JsonCodec",
    "JsonFormatter",
    "Level",
    "LevelFilter",
    "LevelLike",
    "LogApi",
    "LogRecord",
    "Logger",
    "LoggerProtocol",
    "LoggingConfig",
    "LoggingSettings",
    "ManualClock",
    "MemorySink",
    "NameFilter",
    "NameStrategy",
    "PlainNameStrategy",
    "QueuedSink",
    "RecordFilter",
    "RotatingFileSink",
    "SamplingFilter",
    "Sink",
    "SqliteSink",
    "StdlibBridge",
    "SystemClock",
    "TextFormatter",
    "create_logger",
    "current_context",
    "install_stdlib_bridge",
    "log_context",
    "nix_base32",
]
