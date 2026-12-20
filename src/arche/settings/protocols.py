"""Every contract of the settings module. Implementations depend on these, never on each other."""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from typing import Protocol, runtime_checkable

from arche.core import SettingsView
from arche.settings.models import Explanation, HistoryEntry, SettingChange, SettingSpec


@runtime_checkable
class SettingsSource(Protocol):
    """A read-only layer. Keys are setting keys (lowercase); values are raw, uncoerced."""

    @property
    def name(self) -> str: ...

    def load(self) -> Mapping[str, object]: ...


@runtime_checkable
class WritableSource(SettingsSource, Protocol):
    """A layer that can remember values between runs."""

    def save(self, key: str, value: object) -> None: ...

    def remove(self, key: str) -> None: ...


@runtime_checkable
class HistorySource(Protocol):
    """A store that also keeps an audit trail of its changes."""

    def history(self, key: str | None = None, limit: int = 50) -> tuple[HistoryEntry, ...]: ...


@runtime_checkable
class ValueCodec(Protocol):
    """One setting value <-> text. Used by persistent stores."""

    def encode(self, value: object) -> str: ...

    def decode(self, text: str) -> object: ...


@runtime_checkable
class SnapshotCodec(Protocol):
    """A whole settings snapshot <-> bytes. Used by export/import and transports."""

    def dumps(self, snapshot: Mapping[str, object]) -> bytes: ...

    def loads(self, data: bytes) -> dict[str, object]: ...


class SettingsListener(Protocol):
    def __call__(self, change: SettingChange) -> None: ...


@runtime_checkable
class SettingsProtocol(Protocol):
    """What other modules should depend on when they need to read or change settings."""

    @property
    def revision(self) -> str: ...

    def get(self, key: str) -> object: ...

    def set(self, key: str, value: object, *, persist: bool = False) -> None: ...

    def update(self, values: Mapping[str, object], *, persist: bool = False) -> None: ...

    def reset(self, key: str) -> None: ...

    def reload(self) -> None: ...

    def snapshot(self) -> Mapping[str, object]: ...

    def explain(self, key: str) -> Explanation: ...

    def specs(self) -> tuple[SettingSpec, ...]: ...

    def subscribe(
        self, listener: SettingsListener, keys: Collection[str] | None = None
    ) -> Callable[[], None]: ...

    def view[V: SettingsView](self, section: type[V]) -> V: ...
