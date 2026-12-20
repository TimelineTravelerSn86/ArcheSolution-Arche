"""Ready-made compositions. Importing this module pulls in the concrete extensions; the
engine itself does not."""

from __future__ import annotations

from typing import Any

from arche.engine.service import Engine
from arche.logging import LogApi, LoggerProtocol
from arche.pool import PoolApi
from arche.settings import SettingsApi


def standard(
    *,
    settings: SettingsApi | None = None,
    log: LogApi | None = None,
    pool: PoolApi | None = None,
    **engine_options: Any,
) -> Engine:
    """Settings, logging and the pool, registered in the order that wires cleanly (settings
    first, so logging is configured before it is first used), plus an engine that logs
    through logging. Add your own extensions with ``.use(...)``."""
    engine = Engine(log_protocol=LoggerProtocol, **engine_options)
    engine.use(settings or SettingsApi())
    engine.use(log or LogApi())
    engine.use(pool or PoolApi())
    return engine
