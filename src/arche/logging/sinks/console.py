"""Console output."""

from __future__ import annotations

import contextlib
import os
import sys
from typing import TextIO, Unpack

from arche.logging.formatters import TextFormatter
from arche.logging.models import LogRecord
from arche.logging.sinks.base import BaseSink, SinkOptions


class ConsoleSink(BaseSink):
    """Writes to ``stream`` (stderr by default).

    Without an explicit ``stream`` the sink looks up ``sys.stderr`` each time it writes, not
    once at construction. That matters wherever stderr is swapped while the program runs
    (pytest's capture, ``contextlib.redirect_stderr``, a daemon replacing its streams): a sink
    that kept the old object would keep writing into a stream that has since been closed.

    ``color``: ``None`` = automatic (TTY and no NO_COLOR), ``True`` = force, ``False`` = off.
    Ignored when you pass your own ``formatter``.
    """

    def __init__(
        self,
        stream: TextIO | None = None,
        *,
        color: bool | None = None,
        **options: Unpack[SinkOptions],
    ) -> None:
        self._stream = stream
        if color is None:
            isatty = getattr(self.stream, "isatty", None)
            color = bool(isatty and isatty()) and "NO_COLOR" not in os.environ
        options["formatter"] = options.pop("formatter", None) or TextFormatter(color=color)
        super().__init__(**options)

    @property
    def stream(self) -> TextIO:
        """The explicit stream if one was given, otherwise whatever ``sys.stderr`` is now."""
        return self._stream if self._stream is not None else sys.stderr

    @stream.setter
    def stream(self, value: TextIO | None) -> None:
        self._stream = value

    def _write(self, record: LogRecord) -> None:
        stream = self.stream
        stream.write(self.formatter.format(record) + "\n")
        stream.flush()

    def flush(self) -> None:
        # a stream closed under us (end of a pytest session, say) has nothing left to flush
        with self._lock, contextlib.suppress(ValueError):
            self.stream.flush()
