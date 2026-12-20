"""One watchdog thread for every soft timeout, instead of a timer thread per task."""

from __future__ import annotations

import contextlib
import heapq
import itertools
import threading
import time
from collections.abc import Callable
from typing import Any


class Watchdog:
    """Runs callbacks at deadlines. Callbacks must be quick; exceptions are swallowed."""

    def __init__(
        self, clock: Callable[[], float] = time.monotonic, name: str = "arche-pool-watchdog"
    ) -> None:
        self._clock = clock
        self._name = name
        self._cond = threading.Condition()
        self._heap: list[list[Any]] = []
        self._seq = itertools.count()
        self._thread: threading.Thread | None = None
        self._closed = False

    @property
    def pending(self) -> int:
        with self._cond:
            return sum(1 for entry in self._heap if entry[2] is not None)

    def schedule(self, delay: float, callback: Callable[[], None]) -> Callable[[], None]:
        """Call ``callback`` after ``delay`` seconds. Returns a function that cancels it."""
        entry: list[Any] = [self._clock() + delay, next(self._seq), callback]
        with self._cond:
            if self._closed:
                raise RuntimeError("the watchdog is closed")
            heapq.heappush(self._heap, entry)
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name=self._name, daemon=True)
                self._thread.start()
            self._cond.notify()

        def cancel() -> None:
            entry[2] = None  # removed lazily when its deadline comes up

        return cancel

    def close(self, timeout: float | None = 2.0) -> None:
        with self._cond:
            self._closed = True
            self._heap.clear()
            self._cond.notify_all()
            thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)

    def _run(self) -> None:
        while True:
            due: Callable[[], None] | None = None
            with self._cond:
                if self._closed:
                    return
                if not self._heap:
                    self._cond.wait()
                else:
                    deadline, _seq, callback = self._heap[0]
                    if callback is None:
                        heapq.heappop(self._heap)
                    elif (remaining := deadline - self._clock()) > 0:
                        self._cond.wait(remaining)
                    else:
                        heapq.heappop(self._heap)
                        due = callback
            if due is not None:
                with contextlib.suppress(Exception):
                    due()
