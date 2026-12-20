"""Descriptors shared by every arche module.

A module *reserves* its settings here: key, default and coercion live next to the code that
uses them. The settings module can later declare the same keys (for example as
pydantic-settings fields), but nothing breaks until it does.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Self, overload

_MISSING: Any = object()


class SettingRef[T]:
    """Read-only descriptor bound to one key of an external settings object.

    Resolution order on every access: the value on the settings source (coerced with
    ``cast``), otherwise ``default``. Reading is live, so mutating the source is reflected
    immediately. Assignment is refused: change the source, not the view.
    """

    def __init__(
        self,
        key: str,
        default: T,
        cast: Callable[[Any], T] | None = None,
        doc: str = "",
    ) -> None:
        self.key = key
        self.default = default
        self.cast = cast
        self.doc = doc
        self.attr = key

    def __set_name__(self, owner: type, name: str) -> None:
        self.attr = name

    @overload
    def __get__(self, obj: None, owner: type | None = None) -> Self: ...

    @overload
    def __get__(self, obj: SettingsView, owner: type | None = None) -> T: ...

    def __get__(self, obj: SettingsView | None, owner: type | None = None) -> Self | T:
        if obj is None:
            return self
        value = getattr(obj.source, self.key, _MISSING)
        if value is _MISSING or value is None:
            return self.default
        if self.cast is not None:
            return self.cast(value)
        return value  # type: ignore[no-any-return]

    def __set__(self, obj: object, value: object) -> None:
        raise AttributeError(
            f"{self.attr!r} is read-only; change {self.key!r} on the settings source"
        )

    @property
    def annotation(self) -> type:
        """Type a settings class should declare for this key."""
        return type(self.default)


class SettingsView:
    """Typed, defaulted window onto any settings-like object (or onto nothing)."""

    def __init__(self, source: object | None = None) -> None:
        self.source = source

    @classmethod
    def specs(cls) -> tuple[SettingRef[Any], ...]:
        """Every reserved setting, so a settings module can generate matching fields."""
        found: dict[str, SettingRef[Any]] = {}
        for klass in reversed(cls.__mro__):
            for value in vars(klass).values():
                if isinstance(value, SettingRef):
                    found[value.key] = value
        return tuple(found.values())
