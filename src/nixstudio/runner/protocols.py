"""Every contract of the runner module."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager
from typing import Protocol, runtime_checkable

from nixstudio.runner.events import Emit, RunEvent
from nixstudio.runner.models import CellKind, Execution, Limits, RunnerStatus, RunRequest


@runtime_checkable
class RunnerSettings(Protocol):
    """The settings this module reserves (missing keys fall back to ``RunnerConfig`` defaults)."""

    @property
    def runner_mode(self) -> str: ...

    @property
    def runner_timeout(self) -> float: ...

    @property
    def runner_max_timeout(self) -> float: ...

    @property
    def runner_max_code_bytes(self) -> int: ...

    @property
    def runner_max_output_bytes(self) -> int: ...

    @property
    def runner_concurrency(self) -> int: ...

    @property
    def runner_queue_size(self) -> int: ...

    @property
    def runner_memory_limit_mb(self) -> int: ...

    @property
    def runner_cpu_factor(self) -> float: ...

    @property
    def runner_file_limit_mb(self) -> int: ...

    @property
    def runner_sandbox(self) -> str: ...

    @property
    def runner_bwrap_binary(self) -> str: ...

    @property
    def runner_sandbox_network(self) -> bool: ...

    @property
    def runner_nix_instantiate(self) -> str: ...

    @property
    def runner_nix_args(self) -> str: ...

    @property
    def runner_fetch_timeout(self) -> float: ...

    @property
    def runner_nix_cache(self) -> str: ...

    @property
    def runner_bash_enabled(self) -> bool: ...

    @property
    def runner_bash_binary(self) -> str: ...


@runtime_checkable
class Runner(Protocol):
    """An adapter that really executes (or imitates executing) one cell."""

    @property
    def name(self) -> str: ...

    def available(self, kind: CellKind) -> bool:
        """Can this adapter run cells of ``kind`` on this machine?"""
        ...

    async def run(self, request: RunRequest, limits: Limits) -> Execution:
        """Run one cell within ``limits``. Must kill anything it started if cancelled."""
        ...


@runtime_checkable
class StreamingRunner(Runner, Protocol):
    """An adapter that can report output while a cell runs (optional: ``Runner`` is enough, and
    one without ``run_live`` simply reports everything at the end)."""

    async def run_live(self, request: RunRequest, limits: Limits, emit: Emit) -> Execution:
        """Like ``run``, calling ``emit(stream, text)`` as output arrives. Same duty: kill
        anything started if cancelled."""
        ...


@runtime_checkable
class HoldingRunner(Runner, Protocol):
    """An adapter whose environment is costly to start (optional: ``Runner`` is enough)."""

    def held(self) -> AbstractAsyncContextManager[None]:
        """Keep the environment up while several runs follow one another."""
        ...


@runtime_checkable
class RunnerProtocol(Protocol):
    """What the API and other modules depend on: validated, limited, scheduled execution."""

    async def run(self, request: RunRequest) -> Execution: ...

    def stream(self, request: RunRequest) -> AsyncIterator[RunEvent]:
        """Run a cell and report it as it happens: ``RunStarted``, ``RunOutput`` chunks, then
        ``RunFinished``. Refusals (empty cell, busy, disabled) are raised before the first
        event. Closing the iterator early cancels the run and kills what it started."""
        ...

    def status(self) -> RunnerStatus: ...
