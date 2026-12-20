"""A source held in a dict: for defaults, tests, and values computed in code."""

from __future__ import annotations

from collections.abc import Mapping


class MemorySource:
    """Also satisfies ``WritableSource``, so it can stand in for a persistent store."""

    def __init__(self, values: Mapping[str, object] | None = None, *, name: str = "memory") -> None:
        self.name = name
        self._values: dict[str, object] = dict(values or {})

    def load(self) -> Mapping[str, object]:
        return dict(self._values)

    def save(self, key: str, value: object) -> None:
        self._values[key] = value

    def remove(self, key: str) -> None:
        self._values.pop(key, None)
