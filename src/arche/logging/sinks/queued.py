"""Wrapper that moves slow sinks off the calling thread."""

from __future__ import annotations

import queue
import sys
import threading

from arche.logging.models import LogRecord
from arche.logging.protocols import Sink

_STOP = object()


class QueuedSink:
    """Decorates any ``Sink``: ``emit`` enqueues, a worker thread writes.

    When the queue is full the record is dropped and counted in ``dropped`` (or the caller
    blocks, with ``block=True``). ``flush`` waits until everything queued so far is written.
    """

    def __init__(
        self,
        inner: Sink,
        *,
        maxsize: int = 10_000,
        block: bool = False,
        name: str = "arche-log-writer",
    ) -> None:
        self.inner = inner
        self.dropped = 0
        self._block = block
        self._closed = False
        self._lock = threading.Lock()
        self._queue: queue.Queue[object] = queue.Queue(maxsize)
        self._thread = threading.Thread(target=self._run, name=name, daemon=True)
        self._thread.start()

    def emit(self, record: LogRecord) -> None:
        if self._closed:
            return
        try:
            if self._block:
                self._queue.put(record)
            else:
                self._queue.put_nowait(record)
        except queue.Full:
            with self._lock:
                self.dropped += 1

    def _run(self) -> None:
        while True:
            item = self._queue.get()
            try:
                if item is _STOP:
                    return
                if isinstance(item, LogRecord):
                    self.inner.emit(item)
            except Exception as exc:  # a broken sink must not kill the worker
                print(
                    f"arche.logging: {type(self.inner).__name__} failed: {exc!r}", file=sys.stderr
                )
            finally:
                self._queue.task_done()

    def flush(self) -> None:
        if not self._closed:
            self._queue.join()
        self.inner.flush()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._queue.put(_STOP)
        self._thread.join()
        self.inner.close()
