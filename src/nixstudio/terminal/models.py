"""Plain data of the terminal module."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class Outcome:
    """What one command produced. ``exit`` asks to leave the shell (or end the session)."""

    stdout: str = ""
    stderr: str = ""
    code: int = 0
    exit: bool = False

    @classmethod
    def out(cls, text: str = "", code: int = 0) -> Outcome:
        return cls(stdout=text, code=code)

    @classmethod
    def fail(cls, text: str, code: int = 1) -> Outcome:
        return cls(stderr=text if text.endswith("\n") else text + "\n", code=code)


@dataclass(frozen=True, slots=True)
class Turn:
    """One line sent to a session and everything that came of it."""

    line: str
    stdout: str
    stderr: str
    exit_code: int
    prompt: str
    cwd: str
    duration_ms: float
    truncated: bool
    ended: bool

    @property
    def ok(self) -> bool:
        return self.exit_code == 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "line": self.line,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "exit_code": self.exit_code,
            "ok": self.ok,
            "prompt": self.prompt,
            "cwd": self.cwd,
            "duration_ms": self.duration_ms,
            "truncated": self.truncated,
            "ended": self.ended,
        }


@dataclass(frozen=True, slots=True)
class SessionInfo:
    id: str
    user: str
    hostname: str
    cwd: str
    prompt: str
    mode: str  # "shell", "nix-shell" or "repl"
    shell_depth: int
    commands: int
    created_at: float
    last_used_at: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "user": self.user,
            "hostname": self.hostname,
            "cwd": self.cwd,
            "prompt": self.prompt,
            "mode": self.mode,
            "shell_depth": self.shell_depth,
            "commands": self.commands,
            "created_at": self.created_at,
            "last_used_at": self.last_used_at,
        }


@dataclass(frozen=True, slots=True)
class HistoryEntry:
    number: int
    line: str
    exit_code: int

    def to_dict(self) -> dict[str, Any]:
        return {"number": self.number, "line": self.line, "exit_code": self.exit_code}


@dataclass(frozen=True, slots=True)
class CommandInfo:
    name: str
    group: str
    summary: str
    usage: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "group": self.group,
            "summary": self.summary,
            "usage": self.usage,
        }


@dataclass(frozen=True, slots=True)
class TerminalStatus:
    sessions: int
    max_sessions: int
    commands: int
    packages: int
    eval_available: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "sessions": self.sessions,
            "max_sessions": self.max_sessions,
            "commands": self.commands,
            "packages": self.packages,
            "eval_available": self.eval_available,
        }
