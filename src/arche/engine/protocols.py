"""Every contract of the engine."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from contextlib import AbstractContextManager
from typing import Protocol, runtime_checkable

from arche.core import ModuleSpec
from arche.engine.models import HealthReport, LifecycleEvent


@runtime_checkable
class ExtensionProtocol(Protocol):
    """What the engine needs from anything you ``use()``. ``arche.core.Connector`` satisfies
    it; lifecycle hooks (``start``, ``stop``, ``health``) are optional extras."""

    @property
    def spec(self) -> ModuleSpec: ...

    def provided(self) -> Mapping[type, object]: ...

    def connect(self, dependencies: Mapping[type, object]) -> None: ...


@runtime_checkable
class SectionSink(Protocol):
    """An extension that can reserve other extensions' settings (``SettingsApi`` is one)."""

    def add_sections(self, sections: Iterable[tuple[type, type | None]]) -> None: ...


class LifecycleListener(Protocol):
    def __call__(self, event: LifecycleEvent) -> None: ...


@runtime_checkable
class EngineProtocol(Protocol):
    """What hosts and other modules should depend on when they need services or health."""

    def get[T](self, protocol: type[T], name: str | None = None) -> T: ...

    def get_optional[T](self, protocol: type[T], name: str | None = None) -> T | None: ...

    def override(
        self, protocol: type, instance: object, name: str | None = None
    ) -> AbstractContextManager[None]: ...

    async def health(self) -> HealthReport: ...

    def subscribe(self, listener: LifecycleListener) -> Callable[[], None]: ...
