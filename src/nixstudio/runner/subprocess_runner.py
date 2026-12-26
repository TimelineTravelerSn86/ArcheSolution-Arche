"""Real execution: ``nix-instantiate`` (or ``bash``) as a child process.

What this does about the fact that a cell is arbitrary code:

* the child gets an allow-listed environment (PATH, locale, ``NIX_*``) and a throw-away HOME, so
  it cannot read the server's secrets from the environment (DATABASE_URL, cloud keys, ...);
* it runs in an empty temporary directory, deleted afterwards;
* it runs in its own process group, and the whole group is killed on timeout or cancellation;
* output is capped per stream, and a child that outlives its parent holding the pipes open
  cannot hang us;
* its memory, CPU time and file sizes are capped (``confine``), so one cell cannot starve the
  others or the server.

A bash cell is also confined (``sandbox``): its own namespaces, a read-only view of the system and
no network. That is a container, not a virtual machine, and bash cells are still off unless
``runner_bash_enabled`` is set. If the sandbox cannot be had, bash cells do not run, unless the
operator chose ``runner_sandbox = none``.
"""

from __future__ import annotations

import asyncio
import codecs
import contextlib
import os
import shlex
import shutil
import signal
import tempfile
import time
from collections.abc import Callable, Mapping

from nixstudio.runner import confine, sandbox
from nixstudio.runner.errors import RunnerUnavailableError
from nixstudio.runner.events import Emit
from nixstudio.runner.models import CellKind, EvalMode, Execution, Limits, RunRequest
from nixstudio.runner.properties import RunnerConfig

_KEPT_VARIABLES = frozenset({"PATH", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "TMPDIR", "SSL_CERT_FILE"})
_DRAIN_GRACE = 1.0  # seconds to wait for pipes to close after the process is gone
_POLL = 0.05  # how often to check for an exit that asyncio's wait() would not report yet


def clean_environment(source: Mapping[str, str], home: str) -> dict[str, str]:
    """The environment a cell runs in: what Nix needs, a fresh HOME, and nothing else."""
    kept = {k: v for k, v in source.items() if k in _KEPT_VARIABLES or k.startswith("NIX_")}
    kept["HOME"] = home
    return kept


def kept_cache(path: str) -> str:
    """The folder, made if need be and private to the server, where Nix keeps what it fetched."""
    folder = os.path.abspath(path)
    os.makedirs(folder, mode=0o700, exist_ok=True)
    return folder


class _Capture:
    """Collects one stream up to ``limit`` bytes, then keeps draining and discarding.

    With ``emit`` it also reports each kept chunk as text while the process runs. Bytes are
    decoded incrementally, so a character split across two reads is not mangled."""

    def __init__(self, limit: int, name: str = "", emit: Emit | None = None) -> None:
        self.limit = limit
        self.name = name
        self.emit = emit
        self.data = bytearray()
        self.truncated = False

    async def read(self, stream: asyncio.StreamReader) -> None:
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        while chunk := await stream.read(65_536):
            room = self.limit - len(self.data)
            kept = chunk[:room] if room > 0 else b""
            self.data += kept
            if len(chunk) > room:
                self.truncated = True
            if self.emit is not None and kept:
                self._send(decoder.decode(kept))
        if self.emit is not None:
            self._send(decoder.decode(b"", final=True))  # a character cut off by the limit

    def _send(self, text: str) -> None:
        if text and self.emit is not None:
            self.emit(self.name, text)

    def text(self) -> str:
        return bytes(self.data).decode("utf-8", errors="replace")


def _kill_group(process: asyncio.subprocess.Process) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, signal.SIGKILL)


class SubprocessRunner:
    name = "subprocess"

    def __init__(
        self,
        config: RunnerConfig,
        *,
        environ: Callable[[], Mapping[str, str]] = lambda: os.environ,
        which: Callable[[str], str | None] = shutil.which,
        resolve_sandbox: Callable[..., sandbox.Verdict] = sandbox.resolve,
    ) -> None:
        self._config = config
        self._environ = environ
        self._which = which
        self._resolve_sandbox = resolve_sandbox
        self._verdict: sandbox.Verdict | None = None
        self._verdict_for: tuple[object, ...] = ()

    # -- Runner ---------------------------------------------------------------------
    def available(self, kind: CellKind) -> bool:
        if self._which(self._configured(kind)) is None:
            return False
        return kind is not CellKind.BASH or self.verdict().usable

    def why_not(self, kind: CellKind) -> str | None:
        """Why this adapter cannot run cells of ``kind`` here, in words an operator can act on."""
        configured = self._configured(kind)
        if self._which(configured) is None:
            return f"{configured!r} was not found on PATH"
        if kind is CellKind.BASH and not self.verdict().usable:
            return f"bash cells need a sandbox, and {self.verdict().reason}"
        return None

    def sandbox_status(self) -> str:
        """``bubblewrap``, ``off`` (the operator chose none) or ``unavailable``."""
        return self.verdict().state

    def verdict(self) -> sandbox.Verdict:
        """How bash cells are confined. Worked out by trying it (a few milliseconds), then kept
        for as long as the settings it depends on stay as they were: settings are read live, so a
        changed one applies to the next cell."""
        config = self._config
        bash = self._which(config.bash_binary)
        key = (config.sandbox, config.bwrap_binary, config.sandbox_network, bash)
        if self._verdict is None or key != self._verdict_for:
            self._verdict = self._resolve_sandbox(
                config.sandbox,
                config.bwrap_binary,
                network=config.sandbox_network,
                bash=bash,
                which=self._which,
            )
            self._verdict_for = key
        return self._verdict

    async def run(self, request: RunRequest, limits: Limits) -> Execution:
        return await self._run(request, limits, None)

    async def run_live(self, request: RunRequest, limits: Limits, emit: Emit) -> Execution:
        return await self._run(request, limits, emit)

    async def _run(self, request: RunRequest, limits: Limits, emit: Emit | None) -> Execution:
        configured = self._configured(request.kind)
        if (reason := self.why_not(request.kind)) is not None:
            raise RunnerUnavailableError(reason)
        binary = self._which(configured)
        assert binary is not None  # why_not() just said it exists
        argv, command = self._argv(request, binary, configured)

        caps = confine.Caps.of(limits)
        confined = request.kind is CellKind.BASH and self.verdict().sandbox is not None
        started = time.perf_counter()
        with tempfile.TemporaryDirectory(prefix="nixstudio-run-") as workdir:
            environment = clean_environment(self._environ(), workdir)
            confine.adjust_environment(environment, caps)
            if request.nixpkgs:  # HOME is thrown away, and with it what Nix had already fetched
                environment["XDG_CACHE_HOME"] = kept_cache(self._config.nix_cache)
            if confined:
                assert self._verdict is not None and self._verdict.sandbox is not None
                argv = self._verdict.sandbox.command(argv, workdir)
            try:
                process = await asyncio.create_subprocess_exec(
                    *confine.wrap(argv, caps),
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    cwd=workdir,
                    env=environment,
                    start_new_session=True,  # its own process group, so we can kill the lot
                )
            except (FileNotFoundError, PermissionError) as exc:
                raise RunnerUnavailableError(f"cannot start {configured!r}: {exc}") from exc
            out, err, timed_out = await self._supervise(process, limits, emit)
        stderr = err.text()
        if note := confine.explain(process.returncode, caps, sandboxed=confined):
            stderr += ("" if not stderr or stderr.endswith("\n") else "\n") + note
            if emit is not None:
                emit("stderr", note)
        return Execution(
            runner=self.name,
            command=command,
            stdout=out.text(),
            stderr=stderr,
            exit_code=process.returncode,
            duration_ms=(time.perf_counter() - started) * 1000,
            timed_out=timed_out,
            truncated=out.truncated or err.truncated,
        )

    # -- internals ------------------------------------------------------------------
    def _configured(self, kind: CellKind) -> str:
        return self._config.bash_binary if kind is CellKind.BASH else self._config.nix_instantiate

    def _argv(self, request: RunRequest, binary: str, configured: str) -> tuple[list[str], str]:
        if request.kind is CellKind.BASH:
            return [binary, "--noprofile", "--norc", "-c", request.code], f"{configured} -c <code>"
        try:
            extra = shlex.split(self._config.nix_args)
        except ValueError as exc:
            raise RunnerUnavailableError(
                f"runner_nix_args is not valid shell syntax: {exc}"
            ) from exc
        flags: list[str] = []
        if request.mode is EvalMode.EVAL:
            flags = ["--eval", "--strict", *(["--json"] if request.json_output else [])]
        lock = ["-I", f"nixpkgs={request.nixpkgs}"] if request.nixpkgs else []
        head = [*flags, *extra, *lock]
        command = " ".join([shlex.quote(configured), *map(shlex.quote, head), "--expr", "<code>"])
        return [binary, *head, "--expr", request.code], command

    async def _supervise(
        self, process: asyncio.subprocess.Process, limits: Limits, emit: Emit | None = None
    ) -> tuple[_Capture, _Capture, bool]:
        """Wait for the process within ``limits.timeout``, collecting its output.

        ``process.wait()`` only returns once the process has exited *and* every pipe is closed,
        so a background child still holding a pipe would make a finished cell look like it ran
        until the timeout. The exit status (``returncode``) is available as soon as the process
        exits, so that is what is watched; ``wait()`` is only used to be woken up sooner.
        """
        assert process.stdout is not None and process.stderr is not None
        out = _Capture(limits.max_output_bytes, "stdout", emit)
        err = _Capture(limits.max_output_bytes, "stderr", emit)
        readers = [
            asyncio.ensure_future(out.read(process.stdout)),
            asyncio.ensure_future(err.read(process.stderr)),
        ]
        waiter = asyncio.ensure_future(process.wait())
        loop = asyncio.get_running_loop()
        deadline = loop.time() + limits.timeout
        timed_out = False
        try:
            while process.returncode is None and not waiter.done():
                remaining = deadline - loop.time()
                if remaining <= 0:
                    timed_out = True
                    _kill_group(process)
                    break
                await asyncio.wait({waiter}, timeout=min(_POLL, remaining))
            # The process has exited (or was killed). Its pipes close now, unless something it
            # started still holds them: give the readers a moment, then kill the stragglers.
            # asyncio.wait, unlike wait_for, leaves the readers running when it times out, so
            # they can still see EOF afterwards and close their transports properly.
            _done, pending = await asyncio.wait(readers, timeout=_DRAIN_GRACE)
            if pending:
                _kill_group(process)
                await asyncio.wait(pending, timeout=_DRAIN_GRACE)
            await asyncio.wait({waiter}, timeout=_DRAIN_GRACE)  # let asyncio record the exit
        except asyncio.CancelledError:
            _kill_group(process)
            with contextlib.suppress(Exception):
                await asyncio.wait([waiter, *readers], timeout=2.0)
            raise
        finally:
            for task in (*readers, waiter):
                task.cancel()  # whatever was captured so far is kept in `out` / `err`
        return out, err, timed_out
