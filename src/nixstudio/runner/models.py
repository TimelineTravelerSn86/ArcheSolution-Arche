"""Plain data the runner passes around. No framework types."""

from __future__ import annotations

import enum
from dataclasses import asdict, dataclass
from typing import Any


class CellKind(enum.StrEnum):
    NIX = "nix"
    BASH = "bash"


class EvalMode(enum.StrEnum):
    EVAL = "eval"  # nix-instantiate --eval --strict: the value, printed
    INSTANTIATE = "instantiate"  # nix-instantiate: the derivation it describes, not built


@dataclass(frozen=True, slots=True)
class RunRequest:
    """One cell to run. ``timeout`` (seconds) may lower or raise the default, up to a ceiling."""

    code: str
    kind: CellKind = CellKind.NIX
    mode: EvalMode = EvalMode.EVAL
    json_output: bool = False
    timeout: float | None = None
    nixpkgs: str = ""  # where <nixpkgs> resolves to; empty leaves the machine's NIX_PATH


@dataclass(frozen=True, slots=True)
class Limits:
    """What an adapter must enforce, already resolved from settings and the request.

    The three caps on what one cell may consume are 0 when switched off. An adapter that does
    not execute anything (the simulated one) has nothing to cap and ignores them."""

    timeout: float
    max_output_bytes: int
    max_memory_bytes: int = 0  # address space of the cell's process
    max_cpu_seconds: int = 0  # CPU time, all threads together
    max_file_bytes: int = 0  # the largest single file the cell may write


@dataclass(frozen=True, slots=True)
class Execution:
    """The outcome of one cell, with the telemetry the notebook shows."""

    runner: str
    command: str
    stdout: str = ""
    stderr: str = ""
    exit_code: int | None = None
    duration_ms: float = 0.0
    timed_out: bool = False
    truncated: bool = False

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out

    @property
    def signal(self) -> int | None:
        """The signal that ended the process, if one did (a negative exit code is minus it)."""
        return -self.exit_code if self.exit_code is not None and self.exit_code < 0 else None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["ok"] = self.ok
        return data


@dataclass(frozen=True, slots=True)
class RunnerStatus:
    """What an operator or the UI wants to know about the runner right now."""

    mode: str
    nix_available: bool
    bash_enabled: bool
    sandbox: str  # how bash cells are confined: bubblewrap, off, unavailable, or n/a
    active: int
    waiting: int
    concurrency: int
    queue_size: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
