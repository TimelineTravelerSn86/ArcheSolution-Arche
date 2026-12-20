"""The terminal service: sessions, their limits, and one command line at a time.

The shell itself lives in ``interpreter`` and the machine in ``machine``; this module decides
*whether and how much*: who may open a session and how many, when an idle one is forgotten, what
a line may look like, how much output is kept, and that a session runs one command at a time.

A mistake inside the shell (an unknown command, a syntax error) is output with an exit code, as
in a real terminal. Only problems with the session itself are exceptions (see ``errors``).
"""

from __future__ import annotations

import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from arche.core import DeferredLogger, LogTarget
from nixstudio.runner import RunnerProtocol
from nixstudio.terminal.commands import CommandRegistry, Services, builtin_registry
from nixstudio.terminal.errors import (
    InvalidCommandLineError,
    InvalidSessionRequestError,
    SessionBusyError,
    SessionLimitError,
    SessionNotFoundError,
)
from nixstudio.terminal.interpreter import Interpreter
from nixstudio.terminal.machine import Machine
from nixstudio.terminal.models import (
    CommandInfo,
    HistoryEntry,
    SessionInfo,
    TerminalStatus,
    Turn,
)
from nixstudio.terminal.properties import TerminalConfig, valid_name
from nixstudio.terminal.universe import Universe


def new_session_id() -> str:
    return secrets.token_hex(8)


def clip(text: str, limit: int) -> tuple[str, bool]:
    """``text`` cut to ``limit`` UTF-8 bytes, never in the middle of a character."""
    data = text.encode("utf-8")
    if len(data) <= limit:
        return text, False
    return data[:limit].decode("utf-8", errors="ignore"), True


@dataclass(slots=True)
class Session:
    """One open terminal: its machine, the shell running on it, and its bookkeeping."""

    id: str
    owner: str
    machine: Machine
    interpreter: Interpreter
    created_at: float
    last_used_at: float
    commands: int = 0
    busy: bool = field(default=False)

    def info(self) -> SessionInfo:
        machine = self.machine
        return SessionInfo(
            id=self.id,
            user=machine.user,
            hostname=machine.hostname,
            cwd=machine.cwd,
            prompt=machine.prompt(),
            mode=machine.mode,
            shell_depth=len(machine.frames),
            commands=self.commands,
            created_at=self.created_at,
            last_used_at=self.last_used_at,
        )


class TerminalService:
    """Implements ``TerminalProtocol``."""

    def __init__(
        self,
        config: TerminalConfig,
        *,
        universe: Universe | None = None,
        registry: CommandRegistry | None = None,
        runner: RunnerProtocol | None = None,
        logger: LogTarget | None = None,
        clock: Callable[[], float] = time.time,
        session_id: Callable[[], str] = new_session_id,
    ) -> None:
        self._config = config
        self._universe = universe or Universe()
        self._registry = registry or builtin_registry()
        # one set of shared services: connecting a runner later reaches every open session
        self._services = Services(config, self._universe, self._registry, runner)
        self._clock = clock
        self._new_id = session_id
        self._sessions: dict[str, Session] = {}
        self._log = DeferredLogger()
        if logger is not None:
            self._log.attach(logger)

    # -- wiring (modules may be connected after the service exists) -------------------
    def attach_logger(self, logger: LogTarget) -> None:
        self._log.attach(logger)

    def use_runner(self, runner: RunnerProtocol | None) -> None:
        self._services.runner = runner

    # -- sessions ---------------------------------------------------------------------
    def open(self, owner: str, *, hostname: str | None = None) -> SessionInfo:
        self._expire()
        config = self._config
        name = config.hostname
        if hostname is not None:
            if not isinstance(hostname, str):
                raise InvalidSessionRequestError("the host name must be text")
            try:
                name = valid_name(hostname)
            except ValueError as error:
                raise InvalidSessionRequestError(f"the host name {error}") from None
        limit = config.max_sessions
        if sum(1 for s in self._sessions.values() if s.owner == owner) >= limit:
            raise SessionLimitError(f"you already have {limit} terminal sessions open")
        machine = Machine(
            user=config.user,
            hostname=name,
            universe=self._universe,
            max_files=config.max_files,
            max_file_bytes=config.max_file_bytes,
        )
        now = self._clock()
        interpreter = Interpreter(machine, self._services, self._log)
        session = Session(self._new_id(), owner, machine, interpreter, now, now)
        self._sessions[session.id] = session
        self._log.info("terminal session opened", session=session.id, owner=owner)
        return session.info()

    def get(self, owner: str, session_id: str) -> SessionInfo:
        return self._find(owner, session_id).info()

    def sessions(self, owner: str) -> tuple[SessionInfo, ...]:
        self._expire()
        found = [s for s in self._sessions.values() if s.owner == owner]
        return tuple(s.info() for s in sorted(found, key=lambda s: s.created_at))

    def close(self, owner: str, session_id: str) -> None:
        session = self._find(owner, session_id)
        self._drop(session, "closed")

    # -- commands ---------------------------------------------------------------------
    async def execute(self, owner: str, session_id: str, line: str) -> Turn:
        session = self._find(owner, session_id)
        self._check(line)
        if session.busy:
            raise SessionBusyError("a command is still running in this session; wait for it")
        machine, config = session.machine, self._config
        session.busy = True
        started = time.perf_counter()
        try:
            outcome = await session.interpreter.run(line)
        finally:
            session.busy = False
            session.last_used_at = self._clock()
        stdout, cut_out = clip(outcome.stdout, config.max_output_bytes)
        stderr, cut_err = clip(outcome.stderr, config.max_output_bytes)
        if line.strip():
            session.commands += 1
            self._remember(session, line, outcome.code)
        turn = Turn(
            line=line,
            stdout=stdout,
            stderr=stderr,
            exit_code=outcome.code,
            prompt=machine.prompt(),
            cwd=machine.cwd,
            duration_ms=round((time.perf_counter() - started) * 1000, 3),
            truncated=cut_out or cut_err,
            ended=outcome.exit,
        )
        self._log.debug(
            "terminal command",
            session=session.id,
            line_bytes=len(line.encode("utf-8")),
            exit_code=outcome.code,
            truncated=turn.truncated,
        )
        if outcome.exit:
            self._drop(session, "ended by the user")
        return turn

    def history(
        self, owner: str, session_id: str, limit: int | None = None
    ) -> tuple[HistoryEntry, ...]:
        entries = tuple(self._find(owner, session_id).machine.history)
        if limit is None:
            return entries
        return entries[-limit:] if limit > 0 else ()

    # -- the catalogue of commands and the service's own state -----------------------------
    def commands(self) -> tuple[CommandInfo, ...]:
        return self._registry.infos()

    def status(self) -> TerminalStatus:
        self._expire()
        return TerminalStatus(
            sessions=len(self._sessions),
            max_sessions=self._config.max_sessions,
            commands=len(self._registry),
            packages=len(self._universe.packages),
            eval_available=self._config.eval_enabled and self._services.runner is not None,
        )

    # -- internals ------------------------------------------------------------------
    def _find(self, owner: str, session_id: str) -> Session:
        """The session, if it is this owner's and has not expired. Using it keeps it alive."""
        self._expire()
        session = self._sessions.get(session_id)
        if session is None or session.owner != owner:
            raise SessionNotFoundError(f"no terminal session {session_id!r}")
        session.last_used_at = self._clock()
        return session

    def _expire(self) -> None:
        """Forget sessions idle for longer than ``terminal_session_ttl`` (never one mid-command)."""
        cutoff = self._clock() - self._config.session_ttl
        for session in [s for s in self._sessions.values() if not s.busy]:
            if session.last_used_at < cutoff:
                self._drop(session, "idle too long")

    def _drop(self, session: Session, reason: str) -> None:
        if self._sessions.pop(session.id, None) is not None:
            self._log.info(
                "terminal session ended", session=session.id, owner=session.owner, reason=reason
            )

    def _check(self, line: object) -> None:
        if not isinstance(line, str):
            raise InvalidCommandLineError("the command line must be text")
        if "\x00" in line:
            raise InvalidCommandLineError("the command line contains a NUL character")
        size, limit = len(line.encode("utf-8")), self._config.max_line_bytes
        if size > limit:
            raise InvalidCommandLineError(f"the line is {size} bytes; the limit is {limit}")

    def _remember(self, session: Session, line: str, code: int) -> None:
        history = session.machine.history
        history.append(HistoryEntry(session.commands, line, code))
        while len(history) > self._config.history_size:  # read live: a smaller size trims at once
            history.popleft()
