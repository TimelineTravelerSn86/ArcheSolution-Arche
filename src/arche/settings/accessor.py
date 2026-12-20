"""Read-only attribute windows onto a settings service.

``LogApi`` and friends expect "an object with ``log_*`` attributes". An accessor is exactly
that, backed live by the service. Properties are real class attributes, so ``isinstance``
checks against runtime-checkable protocols and ``dir()`` both work.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any, Protocol

from arche.settings.models import SettingSpec


class _Gettable(Protocol):
    def get(self, key: str) -> object: ...


class _Accessor:
    __slots__ = ()
    _name: str = "settings"
    _keys: tuple[str, ...] = ()

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError("settings are read-only here; change them through Settings.set()")

    def __delattr__(self, name: str) -> None:
        raise AttributeError("settings are read-only here; change them through Settings.reset()")

    def __repr__(self) -> str:
        return f"<{self._name}: {', '.join(self._keys)}>"


def _reader(get: Callable[[str], object], key: str) -> Callable[[Any], object]:
    def read(_self: object) -> object:
        return get(key)

    return read


def make_accessor(settings: _Gettable, name: str, specs: Iterable[SettingSpec]) -> object:
    """An object exposing ``specs`` as read-only attributes, each read live from ``settings``."""
    members: dict[str, Any] = {"__slots__": (), "_name": name}
    keys: list[str] = []
    for spec in specs:
        members[spec.key] = property(_reader(settings.get, spec.key), doc=spec.doc or None)
        keys.append(spec.key)
    members["_keys"] = tuple(keys)
    return type(f"{name}Accessor", (_Accessor,), members)()
