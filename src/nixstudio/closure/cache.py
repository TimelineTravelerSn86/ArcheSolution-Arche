"""A small cache of analyses, so clicking around a closure does not redo the work.

A closure of a given store path never changes (the path names its content), so entries are only
dropped for size and age, never because they went stale. Size and age are read from the settings
at each use, so changing them takes effect at once.
"""

from __future__ import annotations

import time
from collections import OrderedDict
from collections.abc import Callable

from nixstudio.closure.graph import Analysis
from nixstudio.closure.properties import ClosureConfig


class AnalysisCache:
    def __init__(self, config: ClosureConfig, clock: Callable[[], float] = time.monotonic) -> None:
        self._config = config
        self._clock = clock
        self._items: OrderedDict[str, tuple[float, Analysis]] = OrderedDict()

    def __len__(self) -> int:
        self._expire()
        return len(self._items)

    def get(self, key: str) -> Analysis | None:
        self._expire()
        entry = self._items.get(key)
        if entry is None:
            return None
        self._items.move_to_end(key)  # most recently used goes last
        return entry[1]

    def put(self, key: str, analysis: Analysis) -> None:
        if self._config.cache_size <= 0:
            return
        self._items[key] = (self._clock(), analysis)
        self._items.move_to_end(key)
        while len(self._items) > self._config.cache_size:
            self._items.popitem(last=False)  # the least recently used

    def clear(self) -> None:
        self._items.clear()

    def _expire(self) -> None:
        limit = self._clock() - self._config.cache_ttl
        for key in [k for k, (stored, _) in self._items.items() if stored < limit]:
            del self._items[key]
        while len(self._items) > max(self._config.cache_size, 0):
            self._items.popitem(last=False)
