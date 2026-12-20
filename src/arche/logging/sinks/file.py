"""Size-rotated log files with retention across runs."""

from __future__ import annotations

from pathlib import Path
from typing import TextIO, Unpack

from arche.logging.models import LogRecord
from arche.logging.naming import PlainNameStrategy
from arche.logging.protocols import NameStrategy
from arche.logging.sinks.base import BaseSink, SinkOptions


class RotatingFileSink(BaseSink):
    """Writes ``<directory>/<name>``; beyond ``max_bytes`` shifts it to ``.1``, ``.2`` ...

    ``max_files`` counts the active file plus rotated ones. At start-up, older files of the
    same family (as defined by the naming strategy, which matters for hashed names because
    every run gets a new file) are pruned so that at most ``max_files`` remain.
    """

    def __init__(
        self,
        directory: Path | str,
        base_name: str = "app.log",
        *,
        max_bytes: int = 10 * 1024 * 1024,
        max_files: int = 10,
        naming: NameStrategy | None = None,
        encoding: str = "utf-8",
        **options: Unpack[SinkOptions],
    ) -> None:
        super().__init__(**options)
        if max_bytes < 1 or max_files < 1:
            raise ValueError("max_bytes and max_files must be >= 1")
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.naming: NameStrategy = naming or PlainNameStrategy()
        self.base_name = base_name
        self.path = self.directory / self.naming.filename(base_name)
        self.max_bytes = max_bytes
        self.max_files = max_files
        self.encoding = encoding
        self._stream: TextIO | None = None
        self._size = 0
        self._prune()
        self._open()

    def _rotated(self, index: int) -> Path:
        return self.path.with_name(f"{self.path.name}.{index}")

    def _prune(self) -> None:
        keep = self.max_files if self.path.exists() else self.max_files - 1
        family = sorted(
            (p for p in self.directory.glob(self.naming.pattern(self.base_name)) if p.is_file()),
            key=lambda p: (p.stat().st_mtime_ns, p.name),
            reverse=True,
        )
        for stale in family[keep:]:
            stale.unlink(missing_ok=True)

    def _open(self) -> TextIO:
        if self._stream is None:
            self._stream = self.path.open("a", encoding=self.encoding, newline="\n")
            self._size = self.path.stat().st_size
        return self._stream

    def _close_stream(self) -> None:
        if self._stream is not None:
            self._stream.close()
            self._stream = None

    def _rotate(self) -> None:
        self._close_stream()
        if self.max_files == 1:
            self.path.unlink(missing_ok=True)
        else:
            self._rotated(self.max_files - 1).unlink(missing_ok=True)
            for index in range(self.max_files - 2, 0, -1):
                source = self._rotated(index)
                if source.exists():
                    source.replace(self._rotated(index + 1))
            if self.path.exists():
                self.path.replace(self._rotated(1))

    def _write(self, record: LogRecord) -> None:
        line = self.formatter.format(record) + "\n"
        size = len(line.encode(self.encoding))
        if self._size and self._size + size > self.max_bytes:
            self._rotate()
        stream = self._open()
        stream.write(line)
        stream.flush()
        self._size += size

    def flush(self) -> None:
        with self._lock:
            if self._stream is not None:
                self._stream.flush()

    def close(self) -> None:
        with self._lock:
            self._close_stream()
        super().close()
