"""The runner service: validates, limits, admits and schedules cells, then picks an adapter.

Adapters (``simulated``, ``subprocess``) know *how* to run something. This knows *whether, when
and how much*: size limits, a time budget, at most N cells at once with a short queue behind
them, the bash switch, and the choice between real and simulated execution, all read live from
settings. Execution goes through the pool when one is connected, which adds task accounting,
logging, and cancellation at shutdown.
"""

from __future__ import annotations

import asyncio
import math
import sys
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import nullcontext
from dataclasses import replace
from typing import Any

from arche.core import DeferredLogger, LogTarget
from arche.pool.errors import PoolClosedError, PoolFullError, TaskTimeoutError
from arche.pool.protocols import PoolProtocol
from arche.telemetry import NullSpan, Sample, Span, TelemetryProtocol
from nixstudio.runner import confine
from nixstudio.runner.errors import (
    RunnerBusyError,
    RunnerDisabledError,
    RunnerUnavailableError,
    RunRejectedError,
)
from nixstudio.runner.events import Emit, RunEvent, RunFinished, RunOutput, RunStarted
from nixstudio.runner.models import CellKind, Execution, Limits, RunnerStatus, RunRequest
from nixstudio.runner.properties import RunnerConfig
from nixstudio.runner.protocols import HoldingRunner, Runner, StreamingRunner

SIMULATED = "simulated"
SUBPROCESS = "subprocess"

_MIB = 1024 * 1024


class RunnerService:
    """Implements ``RunnerProtocol``."""

    def __init__(
        self,
        config: RunnerConfig,
        adapters: Mapping[str, Runner],
        *,
        pool: PoolProtocol | None = None,
        logger: LogTarget | None = None,
        backstop_grace: float = 5.0,
    ) -> None:
        self._config = config
        self._adapters = dict(adapters)
        self._pool = pool
        self._grace = backstop_grace
        self._log = DeferredLogger()
        if logger is not None:
            self._log.attach(logger)
        self._telemetry: TelemetryProtocol | None = None
        self._cells: Any = None
        self._cell_seconds: Any = None
        self._semaphore: asyncio.Semaphore | None = None
        self._active = 0
        self._waiting = 0

    # -- wiring (modules may be connected after the service exists) -------------------
    def use_telemetry(self, telemetry: TelemetryProtocol) -> None:
        """Count cells, time them, and trace each run (all of it optional)."""
        if telemetry is self._telemetry:
            return
        self._telemetry = telemetry
        self._cells = telemetry.counter(
            "nixstudio_cells_total",
            "Cells run, by kind, runner and outcome (ok, error, timeout, capped, busy, rejected).",
            ("kind", "runner", "outcome"),
        )
        self._cell_seconds = telemetry.histogram(
            "nixstudio_cell_duration_seconds",
            "How long a cell took to run, by kind and runner.",
            ("kind", "runner"),
            (0.01, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0),
        )
        telemetry.collect(self._samples)

    def _samples(self) -> list[Sample]:
        return [
            Sample("nixstudio_runner_active", self._active, help="Cells running now."),
            Sample("nixstudio_runner_waiting", self._waiting, help="Cells waiting for a slot."),
        ]

    def _count(self, kind: object, runner: str, outcome: str) -> None:
        if self._cells is not None:
            self._cells.inc(kind=str(kind), runner=runner, outcome=outcome)

    def _trace(self, name: str, **attributes: Any) -> Span | NullSpan:
        return (
            self._telemetry.span(name, **attributes) if self._telemetry is not None else NullSpan()
        )

    def attach_logger(self, logger: LogTarget) -> None:
        self._log.attach(logger)

    def use_pool(self, pool: PoolProtocol | None) -> None:
        self._pool = pool

    # -- RunnerProtocol -------------------------------------------------------------
    async def run(self, request: RunRequest) -> Execution:
        self._validate(request)
        adapter = self._choose(request)
        limits = self._limits(request)
        await self._admit()
        try:
            execution = await self._fetched_then(adapter, request, limits)
        finally:
            self._release()
        self._record(request, execution)
        return execution

    async def stream(self, request: RunRequest) -> AsyncIterator[RunEvent]:
        """``run``, reported as it happens. Everything that can refuse the cell (its size, the
        bash switch, a full queue, a full pool) is raised before the first event is yielded,
        so a caller can still answer with a proper error. Closing the iterator early (a client
        that went away) cancels the run: the adapter kills what it started."""
        self._validate(request)
        adapter = self._choose(request)
        limits = self._limits(request)
        await self._admit()
        task: asyncio.Future[Execution] | None = None
        try:
            loop = asyncio.get_running_loop()
            queue: asyncio.Queue[RunOutput | None] = asyncio.Queue()

            def emit(stream: str, text: str) -> None:
                # may be called from the pool's own loop thread: hand it to ours safely
                loop.call_soon_threadsafe(queue.put_nowait, RunOutput(stream, text))

            task = asyncio.ensure_future(self._fetched_then(adapter, request, limits, emit))
            task.add_done_callback(lambda _done: queue.put_nowait(None))
            await asyncio.sleep(0)  # let a refusal at submission (busy, closing) surface first
            if task.done():
                task.result()
            yield RunStarted(adapter.name)
            while (event := await queue.get()) is not None:
                yield event
            execution = task.result()  # what the adapter raised, if it failed
            self._record(request, execution)
            yield RunFinished(execution)
        finally:
            try:
                if task is not None:
                    await self._stop(task)
            finally:
                self._release()

    async def _stop(self, task: asyncio.Future[Execution]) -> None:
        """Make sure the run is over, cancelling it if it is not (bounded: never hangs a caller)."""
        if not task.done():
            task.cancel()
            await asyncio.wait({task}, timeout=self._grace)
        if task.done() and not task.cancelled():
            task.exception()  # mark it retrieved: nobody is left to read it

    def announce(self) -> None:
        """Log how the runner is configured (called once at start-up)."""
        status = self.status()
        config = self._config
        self._log.info(
            "runner ready",
            mode=status.mode,
            nix_available=status.nix_available,
            bash_enabled=status.bash_enabled,
            sandbox=status.sandbox,
            memory_limit_mb=config.memory_limit_mb,
            cpu_factor=config.cpu_factor,
            file_limit_mb=config.file_limit_mb,
            caps_enforced=confine.SUPPORTED,
        )
        if config.bash_enabled and status.sandbox == "unavailable":
            real = self._adapters.get(SUBPROCESS)
            why = getattr(real, "why_not", lambda kind: None)(CellKind.BASH)
            self._log.warning("bash cells are enabled but cannot run", reason=why)
        elif config.bash_enabled and status.sandbox == "off":
            self._log.warning("bash cells are enabled and NOT confined (runner_sandbox = none)")
        wanted = config.memory_limit_mb or config.cpu_factor or config.file_limit_mb
        if wanted and not confine.SUPPORTED and status.mode != "simulated":
            self._log.warning(
                "cell resource caps are configured but this platform cannot enforce them",
                platform=sys.platform,
            )

    def status(self) -> RunnerStatus:
        real = self._adapters.get(SUBPROCESS)
        config = self._config
        sandbox = getattr(real, "sandbox_status", None)
        return RunnerStatus(
            mode=config.mode,
            nix_available=bool(real and real.available(CellKind.NIX)),
            bash_enabled=config.bash_enabled,
            sandbox=sandbox() if sandbox is not None else "n/a",
            active=self._active,
            waiting=self._waiting,
            concurrency=config.concurrency,
            queue_size=config.queue_size,
        )

    # -- rules ----------------------------------------------------------------------
    def _validate(self, request: RunRequest) -> None:
        try:
            self._check(request)
        except RunRejectedError:
            self._count(request.kind, "-", "rejected")
            raise

    def _check(self, request: RunRequest) -> None:
        if not request.code.strip():
            raise RunRejectedError("the cell is empty")
        size, limit = len(request.code.encode("utf-8")), self._config.max_code_bytes
        if size > limit:
            raise RunRejectedError(f"the cell is {size} bytes; the limit is {limit}")
        if request.timeout is not None and not request.timeout > 0:
            raise RunRejectedError("timeout must be greater than 0")

    def _limits(self, request: RunRequest) -> Limits:
        config = self._config
        wanted = request.timeout if request.timeout is not None else config.timeout
        timeout = min(wanted, config.max_timeout)
        # CPU seconds follow the time budget the cell was actually given; at least one
        cpu = max(1, math.ceil(timeout * config.cpu_factor)) if config.cpu_factor > 0 else 0
        return Limits(
            timeout,
            config.max_output_bytes,
            max_memory_bytes=config.memory_limit_mb * _MIB,
            max_cpu_seconds=cpu,
            max_file_bytes=config.file_limit_mb * _MIB,
        )

    workspace: Any = None  # the optional WorkspaceProtocol, set by RunnerApi

    def _choose(self, request: RunRequest) -> Runner:
        """Real or simulated, from ``runner_mode`` (read now, so changes apply to the next cell)."""
        bound: Runner | None = self.workspace.bind() if self.workspace else None
        if bound is not None:
            return bound
        mode = self._config.mode
        simulated, real = self._adapters[SIMULATED], self._adapters.get(SUBPROCESS)
        real_ok = real is not None and real.available(request.kind)
        bash_blocked = request.kind is CellKind.BASH and not self._config.bash_enabled
        if mode == "simulated":
            return simulated
        if mode == "subprocess":
            if bash_blocked:
                raise RunnerDisabledError(
                    "bash cells are disabled; set runner_bash_enabled to run them for real"
                )
            if real is None or not real_ok:
                why = getattr(real, "why_not", lambda kind: None)(request.kind)
                raise RunnerUnavailableError(
                    f"cannot run {request.kind} cells: " + (why or "the program is not installed")
                )
            return real
        # auto: real when it can and may, otherwise the simulation
        if real is not None and real_ok and not bash_blocked:
            return real
        return simulated

    async def _admit(self) -> None:
        """Take a slot, wait briefly for one, or say the runner is busy."""
        config = self._config
        if self._semaphore is None:
            self._semaphore = asyncio.Semaphore(config.concurrency)  # read once, here
        if self._semaphore.locked():
            if self._waiting >= config.queue_size:
                self._log.warning("runner busy", active=self._active, waiting=self._waiting)
                self._count("-", "-", "busy")
                raise RunnerBusyError("too many cells are running; try again in a moment")
            self._waiting += 1
            try:
                await self._semaphore.acquire()
            finally:
                self._waiting -= 1
        else:
            await self._semaphore.acquire()
        self._active += 1

    def _release(self) -> None:
        assert self._semaphore is not None
        self._active -= 1
        self._semaphore.release()

    async def _fetched_then(
        self, adapter: Runner, request: RunRequest, limits: Limits, emit: Emit | None = None
    ) -> Execution:
        """Run the cell, first fetching the nixpkgs it locks under a budget of its own.

        Evaluating ``<nixpkgs>`` alone downloads it, without any of the user's code running under
        the longer limit. On a machine that already has it, this takes a moment."""
        locked = request.nixpkgs and request.kind is CellKind.NIX and adapter.name != SIMULATED
        if not locked:
            return await self._execute(adapter, request, limits, emit)
        async with adapter.held() if isinstance(adapter, HoldingRunner) else nullcontext():
            fetch = RunRequest("<nixpkgs>", nixpkgs=request.nixpkgs)
            # the caps are there for user code, and none runs here; what Nix keeps of a nixpkgs
            # can be larger than any file a cell is allowed to write
            budget = Limits(self._config.fetch_timeout, limits.max_output_bytes)
            fetched = await self._execute_in(adapter, fetch, budget)
            if fetched.ok:
                return await self._execute(adapter, request, limits, emit)
        note = "error: could not fetch the locked nixpkgs\n"
        failed = replace(fetched, stdout="", stderr=note + fetched.stderr)
        if emit is not None:
            emit("stderr", failed.stderr)
        return failed

    async def _execute(
        self, adapter: Runner, request: RunRequest, limits: Limits, emit: Emit | None = None
    ) -> Execution:
        with self._trace(
            "runner.run", **{"cell.kind": str(request.kind), "cell.runner": adapter.name}
        ) as span:
            execution = await self._execute_in(adapter, request, limits, emit)
            span.set(
                **{
                    "cell.exit_code": execution.exit_code,
                    "cell.timed_out": execution.timed_out,
                    "cell.duration_ms": round(execution.duration_ms, 2),
                    "cell.code_bytes": len(request.code.encode("utf-8")),
                }
            )
            if not execution.ok:
                span.fail("timed out" if execution.timed_out else f"exit {execution.exit_code}")
            return execution

    async def _execute_in(
        self, adapter: Runner, request: RunRequest, limits: Limits, emit: Emit | None = None
    ) -> Execution:
        if emit is not None and isinstance(adapter, StreamingRunner):
            return await self._schedule(
                adapter, request, limits, adapter.run_live, request, limits, emit
            )
        execution = await self._schedule(adapter, request, limits, adapter.run, request, limits)
        if emit is not None:  # this adapter can only report when it is done
            for stream, text in (("stdout", execution.stdout), ("stderr", execution.stderr)):
                if text:
                    emit(stream, text)
        return execution

    async def _schedule(
        self,
        adapter: Runner,
        request: RunRequest,
        limits: Limits,
        work: Callable[..., Awaitable[Execution]],
        *args: Any,
    ) -> Execution:
        """Run ``work(*args)`` through the pool when there is one, else right here."""
        pool = self._pool
        if pool is None:
            return await work(*args)
        # the adapter enforces the real limit and reports it properly; the pool's timeout is
        # only a backstop for an adapter that hangs, so it must be longer
        budget = limits.timeout + self._grace
        try:
            view = pool.with_options(name=f"cell:{request.kind}", timeout=budget, retries=0)
            execution: Execution = await view.run(work, *args)
            return execution
        except PoolFullError as exc:
            raise RunnerBusyError("the task pool is full; try again in a moment") from exc
        except PoolClosedError as exc:
            raise RunnerUnavailableError("the server is shutting down") from exc
        except TaskTimeoutError:
            self._log.error("runner backstop fired", adapter=adapter.name, budget=budget)
            return Execution(
                adapter.name,
                "",
                stderr="error: the runner stopped responding and was cancelled\n",
                duration_ms=budget * 1000,
                timed_out=True,
            )

    def _record(self, request: RunRequest, execution: Execution) -> None:
        fields = {
            "runner": execution.runner,
            "kind": str(request.kind),
            "mode": str(request.mode),
            "exit_code": execution.exit_code,
            "duration_ms": round(execution.duration_ms, 2),
            "code_bytes": len(request.code.encode("utf-8")),
            "truncated": execution.truncated,
        }
        capped = None if execution.timed_out else self._cap_signal(request, execution)
        outcome = (
            "timeout"
            if execution.timed_out
            else "capped"
            if capped is not None
            else "ok"
            if execution.ok
            else "error"
        )
        self._count(request.kind, execution.runner, outcome)
        if self._cell_seconds is not None:
            self._cell_seconds.observe(
                execution.duration_ms / 1000, kind=str(request.kind), runner=execution.runner
            )
        if execution.timed_out:
            self._log.warning("cell timed out", **fields)
        elif capped is not None:
            self._log.warning("cell stopped by a resource cap", signal=capped, **fields)
        else:
            self._log.debug("cell finished", **fields)

    def _cap_signal(self, request: RunRequest, execution: Execution) -> int | None:
        real = self._adapters.get(SUBPROCESS)
        status = getattr(real, "sandbox_status", None)
        confined = request.kind is CellKind.BASH and status is not None and status() == "bubblewrap"
        return confine.cap_signal(execution.exit_code, sandboxed=confined)
