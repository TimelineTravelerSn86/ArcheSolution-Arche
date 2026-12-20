"""The module's port: one object that provides logging and receives what logging needs."""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

from arche.core import Connector, Health, ModuleSpec
from arche.logging._meta import NAME, VERSION
from arche.logging.factory import create_logger
from arche.logging.logger import Logger
from arche.logging.properties import LoggingConfig
from arche.logging.protocols import LoggerProtocol, LoggingSettings


class LogApi(Connector):
    """Connection point of ``arche.logging``.

    Providing side: ``provided()`` offers a ``LoggerProtocol``. Receiving side: ``connect()``
    accepts a ``LoggingSettings`` (optional: defaults apply without one).

        api = LogApi()
        log = api.logger("settings")            # use directly ...
        other.connect(api.provided())           # ... or hand it to another module
    """

    spec = ModuleSpec(
        name=NAME,
        version=VERSION,
        provides=(LoggerProtocol,),
        optional=(LoggingSettings,),
    )

    sections = ((LoggingConfig, LoggingSettings),)

    def __init__(self, settings: LoggingSettings | None = None) -> None:
        self._settings = settings
        self._root: Logger | None = None

    def connect(self, dependencies: Mapping[type, object]) -> None:
        settings = dependencies.get(LoggingSettings)
        if settings is None:
            return
        self._settings = cast(LoggingSettings, settings)
        if self._root is not None:  # rebuild with the new settings
            self._root.close()
            self._root = None

    def provided(self) -> Mapping[type, object]:
        return {LoggerProtocol: self.logger()}

    def logger(self, name: str | None = None) -> Logger:
        """The root logger, or a child of it named ``arche.<name>``."""
        if self._root is None:
            self._root = create_logger(self._settings)
        return self._root if name is None else self._root.child(name)

    def health(self) -> Health:
        """``ok`` while every record is delivered; ``degraded`` once a queued sink has had to
        drop records because its queue was full (logging never blocks the program it
        observes, so losing records is how it fails)."""
        sinks = self._root.sinks if self._root is not None else ()
        dropped = sum(int(getattr(sink, "dropped", 0) or 0) for sink in sinks)
        if dropped:
            return Health.degraded(
                f"{dropped} log record(s) dropped", dropped=dropped, sinks=len(sinks)
            )
        return Health.ok(sinks=len(sinks))

    async def stop(self) -> None:
        self.close()

    def close(self) -> None:
        if self._root is not None:
            self._root.close()
            self._root = None
