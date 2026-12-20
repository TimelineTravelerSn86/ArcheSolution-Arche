"""What a command is, how commands are collected, and what a command is given to work with."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass

from nixstudio.runner import RunnerProtocol
from nixstudio.terminal.machine import Machine
from nixstudio.terminal.models import CommandInfo, Outcome
from nixstudio.terminal.properties import TerminalConfig
from nixstudio.terminal.universe import Universe


class UsageError(Exception):
    """A command was called wrongly; the interpreter prints ``<name>: <message>``, exit code 2."""


@dataclass(slots=True)
class Services:
    """What the commands of one terminal share."""

    config: TerminalConfig
    universe: Universe
    registry: CommandRegistry
    runner: RunnerProtocol | None = None


@dataclass(slots=True)
class CommandContext:
    machine: Machine
    services: Services
    env: Mapping[str, str]
    stdin: str
    root: bool
    #: Run another command (``sudo`` and ``nix shell -c`` use it): ``(argv, root) -> Outcome``.
    invoke: Callable[[Sequence[str], bool], Awaitable[Outcome]]
    #: Run a whole command line in the current machine (``nix-shell --run`` uses it).
    run_line: Callable[[str], Awaitable[Outcome]]


Handler = Callable[[CommandContext, Sequence[str]], Awaitable[Outcome]]


@dataclass(frozen=True, slots=True)
class CommandSpec:
    name: str
    group: str
    summary: str
    usage: str
    handler: Handler

    def info(self) -> CommandInfo:
        return CommandInfo(self.name, self.group, self.summary, self.usage)


class CommandRegistry:
    """The commands a terminal knows, by name. Build one with ``builtin_registry()`` or your
    own; two commands with one name are refused."""

    def __init__(self, specs: Iterable[CommandSpec] = ()) -> None:
        self._specs: dict[str, CommandSpec] = {}
        for spec in specs:
            self.add(spec)

    def add(self, spec: CommandSpec) -> None:
        if spec.name in self._specs:
            raise ValueError(f"a command named {spec.name!r} is already registered")
        self._specs[spec.name] = spec

    def get(self, name: str) -> CommandSpec | None:
        return self._specs.get(name)

    def __contains__(self, name: object) -> bool:
        return name in self._specs

    def __len__(self) -> int:
        return len(self._specs)

    def names(self) -> tuple[str, ...]:
        return tuple(self._specs)

    def infos(self) -> tuple[CommandInfo, ...]:
        return tuple(spec.info() for spec in self._specs.values())
