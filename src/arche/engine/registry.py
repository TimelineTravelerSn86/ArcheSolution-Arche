"""Who provides what: services keyed by protocol and by the extension that offers them."""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Iterator
from typing import Any

from arche.engine.errors import AmbiguousDependencyError, UnknownServiceError

_MISSING: Any = object()


class Registry:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._items: dict[type, dict[str, object]] = {}
        self._overrides: dict[tuple[type, str | None], object] = {}

    def add(self, owner: str, protocol: type, instance: object) -> None:
        with self._lock:
            self._items.setdefault(protocol, {})[owner] = instance

    def providers(self, protocol: type) -> dict[str, object]:
        """Every extension offering ``protocol``: ``{extension name: service}``."""
        with self._lock:
            return dict(self._items.get(protocol, {}))

    def protocols(self) -> tuple[type, ...]:
        with self._lock:
            return tuple(self._items)

    def __contains__(self, protocol: object) -> bool:
        with self._lock:
            return protocol in self._items

    def _find(self, protocol: type, name: str | None) -> object:
        with self._lock:
            for key in ((protocol, name), (protocol, None)):
                if key in self._overrides:
                    return self._overrides[key]
            providers = self._items.get(protocol, {})
            if name is not None:
                return providers.get(name, _MISSING)
            if len(providers) > 1:
                raise AmbiguousDependencyError(None, protocol, tuple(providers))
            return next(iter(providers.values()), _MISSING)

    def get[T](self, protocol: type[T], name: str | None = None) -> T:
        """The service for ``protocol``. ``name`` picks one extension's service when several
        provide it; it may be omitted when there is exactly one."""
        found = self._find(protocol, name)
        if found is _MISSING:
            raise UnknownServiceError(protocol, name)
        return found  # type: ignore[return-value]

    def get_optional[T](self, protocol: type[T], name: str | None = None) -> T | None:
        found = self._find(protocol, name)
        return None if found is _MISSING else found  # type: ignore[return-value]

    @contextlib.contextmanager
    def override(self, protocol: type, instance: object, name: str | None = None) -> Iterator[None]:
        """Answer ``get(protocol)`` with ``instance`` while the block runs (tests, mostly).

        Like FastAPI's ``dependency_overrides`` this only changes lookups made through the
        registry; extensions that were already handed the real service keep it.
        """
        key = (protocol, name)
        with self._lock:
            previous = self._overrides.get(key, _MISSING)
            self._overrides[key] = instance
        try:
            yield
        finally:
            with self._lock:
                if previous is _MISSING:
                    self._overrides.pop(key, None)
                else:
                    self._overrides[key] = previous
