"""Running the ``nix`` tool: argv only, a clean environment, bounded time and output."""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import shlex
import shutil
import signal
import tempfile
from collections.abc import Mapping, Sequence

from arche.core import DeferredLogger, Health, LogTarget
from nixstudio.nix.errors import (
    NixCommandError,
    NixOutputTooLargeError,
    NixTargetNotAllowedError,
    NixTimeoutError,
    NixUnavailableError,
)
from nixstudio.nix.properties import NixConfig
from nixstudio.nix.storepath import inside_store
from nixstudio.runner import clean_environment

_STDERR_KEPT = 8_192
_POLL = 0.1
_DRAIN_GRACE = 1.0
_VERSION = re.compile(r"\d+(?:\.\d+)+\S*")


def _kill_group(process: asyncio.subprocess.Process) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, signal.SIGKILL)


class NixCli:
    """Implements ``NixProtocol``."""

    def __init__(
        self,
        config: NixConfig,
        *,
        environ: Mapping[str, str] | None = None,
        logger: LogTarget | None = None,
    ) -> None:
        self._config = config
        self._environ = dict(os.environ if environ is None else environ)
        self._version: str | None = None
        self._log = DeferredLogger()
        if logger is not None:
            self._log.attach(logger)

    def attach_logger(self, logger: LogTarget) -> None:
        self._log.attach(logger)

    @property
    def available(self) -> bool:
        return shutil.which(self._config.command, path=self._environ.get("PATH")) is not None

    @property
    def version(self) -> str | None:
        return self._version

    @property
    def allows_installables(self) -> bool:
        return self._config.allow_installables

    def resolve_target(self, target: str) -> str:
        target = target.strip()
        if not target or "\x00" in target or "\n" in target or target.startswith("-"):
            raise NixTargetNotAllowedError("that is not a store path or an installable")
        if target.startswith("/"):
            direct = inside_store(target)
            if direct is not None:
                return direct.path
            if not self._config.resolve_symlinks:
                raise NixTargetNotAllowedError("only store paths are accepted here")
            resolved = inside_store(os.path.realpath(target))
            if resolved is None:
                raise NixTargetNotAllowedError(f"{target} does not point into the Nix store")
            return resolved.path
        if not self._config.allow_installables:
            raise NixTargetNotAllowedError(
                "installables (such as nixpkgs#hello) are switched off: give a store path, or "
                "set nix_allow_installables"
            )
        return target

    async def probe(self) -> None:
        """Learn the nix version (best effort: a missing or broken nix is not an error here)."""
        if not self.available:
            return
        try:
            text = await self.run(["--version"], timeout=5.0)
        except Exception:
            self._log.warning("could not read the nix version")
            return
        found = _VERSION.search(text)
        self._version = found.group(0) if found else text.strip()[:40]
        self._log.info("nix found", version=self._version)

    def health(self) -> Health:
        if not self.available:
            return Health.ok(
                available=False,
                note="nix is not installed here: only pasted data and samples can be analysed",
            )
        return Health.ok(available=True, version=self._version)

    async def run(self, argv: Sequence[str], *, timeout: float | None = None) -> str:
        binary = shutil.which(self._config.command, path=self._environ.get("PATH"))
        if binary is None:
            raise NixUnavailableError(
                f"{self._config.command!r} was not found (is nix installed and on PATH?)"
            )
        try:
            extra = shlex.split(self._config.args)
        except ValueError as exc:
            raise NixUnavailableError(f"nix_args is not valid shell syntax: {exc}") from exc
        budget = self._config.timeout if timeout is None else timeout
        cap = self._config.max_output_bytes
        command = " ".join(shlex.quote(part) for part in (self._config.command, *argv))
        with tempfile.TemporaryDirectory(prefix="nixstudio-nix-") as home:
            process = await asyncio.create_subprocess_exec(
                binary,
                *extra,
                *argv,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=clean_environment(self._environ, home),
                cwd=home,
                start_new_session=True,  # its own process group, so it can be killed whole
            )
            out, err, timed_out, too_big = await self._supervise(process, budget, cap)
        stdout = out.decode("utf-8", errors="replace")
        stderr = err.decode("utf-8", errors="replace").strip()
        if timed_out:
            raise NixTimeoutError(f"`{command}` did not finish within {budget:g} seconds")
        if too_big:
            raise NixOutputTooLargeError(f"`{command}` printed more than {cap} bytes")
        if process.returncode != 0:
            self._log.debug("nix failed", command=command, code=process.returncode)
            raise NixCommandError(
                stderr.splitlines()[-1] if stderr else f"`{command}` failed",
                code=process.returncode,
                stderr=stderr,
            )
        return stdout

    @staticmethod
    async def _supervise(
        process: asyncio.subprocess.Process, budget: float, cap: int
    ) -> tuple[bytearray, bytearray, bool, bool]:
        """Collect stdout (up to ``cap``) and stderr until the process ends, ``budget`` seconds
        pass or stdout outgrows ``cap``. Watches the exit status, not the pipes: a straggler
        that kept a pipe open must not make a finished call look unfinished."""
        assert process.stdout is not None and process.stderr is not None
        out, err = bytearray(), bytearray()
        too_big = asyncio.Event()

        async def pump(
            stream: asyncio.StreamReader, into: bytearray, limit: int, strict: bool
        ) -> None:
            while chunk := await stream.read(65_536):  # keep draining even past the cap, so
                room = limit - len(into)  # the pipe can close and nothing is left dangling
                into += chunk[: max(room, 0)]
                if len(chunk) > room and strict:
                    too_big.set()

        readers = [
            asyncio.ensure_future(pump(process.stdout, out, cap, True)),
            asyncio.ensure_future(pump(process.stderr, err, _STDERR_KEPT, False)),
        ]
        waiter = asyncio.ensure_future(process.wait())
        loop = asyncio.get_running_loop()
        deadline = loop.time() + budget
        timed_out = False
        try:
            while process.returncode is None and not waiter.done():
                remaining = deadline - loop.time()
                if remaining <= 0:
                    timed_out = True
                    _kill_group(process)
                    break
                if too_big.is_set():
                    _kill_group(process)
                    break
                await asyncio.wait({waiter}, timeout=min(_POLL, remaining))
            _done, pending = await asyncio.wait(readers, timeout=_DRAIN_GRACE)
            if pending:
                _kill_group(process)
                await asyncio.wait(pending, timeout=_DRAIN_GRACE)
            await asyncio.wait({waiter}, timeout=_DRAIN_GRACE)
        except asyncio.CancelledError:
            _kill_group(process)
            with contextlib.suppress(Exception):
                await asyncio.wait([waiter, *readers], timeout=2.0)
            raise
        finally:
            for task in (*readers, waiter):
                task.cancel()
        return out, err, timed_out, too_big.is_set()
