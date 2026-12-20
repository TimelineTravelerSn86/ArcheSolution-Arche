"""Running a command line against a machine: operators, pipelines, redirection, expansion.

This is the part of the terminal that behaves like a shell. It knows nothing about Nix: it
splits the line, expands words, finds each command (a built-in, or a simulated program on the
PATH) and wires the output of one to the input of the next.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from arche.core import DeferredLogger
from nixstudio.terminal.commands.nixeval import repl_step
from nixstudio.terminal.commands.registry import CommandContext, Services, UsageError
from nixstudio.terminal.machine import Machine
from nixstudio.terminal.models import Outcome
from nixstudio.terminal.shell import (
    Part,
    ShellSyntaxError,
    Word,
    expand_word,
    expand_words,
    is_assignment,
    tokenize,
)
from nixstudio.terminal.shell.expand import Substitute
from nixstudio.terminal.shell.parser import Segment, Stage, parse
from nixstudio.terminal.vfs import FsError, join

MAX_DEPTH = 3
DISCARD = "/dev/null"  # redirecting here throws the output away; it is not a file


def _syntax(message: str) -> Outcome:
    return Outcome.fail(f"bash: syntax error: {message}", 2)


class Interpreter:
    def __init__(
        self, machine: Machine, services: Services, log: DeferredLogger | None = None
    ) -> None:
        self.machine = machine
        self.services = services
        self._log = log or DeferredLogger()

    async def run(self, line: str) -> Outcome:
        """One line as typed. At the ``nix-repl>`` prompt the line goes to the REPL instead."""
        if self.machine.repl is not None:
            outcome = await repl_step(self.services, self.machine, line)
            self.machine.last_status = outcome.code
            return outcome
        return await self._line(line, 0)

    # -- lines ------------------------------------------------------------------------------
    async def _line(self, line: str, depth: int) -> Outcome:
        machine = self.machine
        try:
            segments = parse(tokenize(line))
        except ShellSyntaxError as error:
            machine.last_status = 2
            return _syntax(str(error))
        out: list[str] = []
        err: list[str] = []
        status, ended = machine.last_status, False
        for segment in segments:
            skipped = (segment.operator == "&&" and status != 0) or (
                segment.operator == "||" and status == 0
            )
            if skipped:
                continue
            result = await self._pipeline(segment, depth)
            out.append(result.stdout)
            err.append(result.stderr)
            status = machine.last_status = result.code
            if result.exit:
                ended = True
                break
        return Outcome("".join(out), "".join(err), status, ended)

    # -- pipelines --------------------------------------------------------------------------
    async def _pipeline(self, segment: Segment, depth: int) -> Outcome:
        stdin = ""
        err: list[str] = []
        last = Outcome()
        ended = False
        for stage in segment.stages:
            last = await self._stage(stage, stdin, depth)
            err.append(last.stderr)
            ended = ended or last.exit
            stdin = last.stdout
        return Outcome(last.stdout, "".join(err), last.code, ended)

    async def _stage(self, stage: Stage, stdin: str, depth: int) -> Outcome:
        machine = self.machine
        extra: list[str] = []

        async def substitute(command: str) -> str:
            if depth + 1 > MAX_DEPTH:
                raise ShellSyntaxError("command substitutions are nested too deeply")
            inner = await self._line(command, depth + 1)
            extra.append(inner.stderr)
            return inner.stdout.rstrip("\n")

        words = list(stage.words)
        assignments: dict[str, str] = {}
        try:
            env = machine.environment()
            while words and is_assignment(words[0]):
                name, value = await self._assignment(words.pop(0), env, substitute)
                assignments[name] = value
            argv = await expand_words(words, env, machine.last_status, substitute)
            target = await self._target(stage, env, substitute)
        except ShellSyntaxError as error:
            return Outcome("", "".join(extra) + f"bash: {error}\n", 1)
        if not argv:
            machine.variables.update(assignments)
            return Outcome("", "".join(extra), 0)
        outcome = await self._execute(argv, stdin, False, depth, {**env, **assignments})
        stderr = "".join(extra) + outcome.stderr
        code = outcome.code
        if target is not None:
            path, append = target
            if join(machine.cwd, path) != DISCARD:
                try:
                    machine.fs.write(join(machine.cwd, path), outcome.stdout, append=append)
                except FsError as error:
                    stderr += f"bash: {path}: {error}\n"
                    code = 1
            outcome = Outcome("", stderr, code, outcome.exit)
        else:
            outcome = Outcome(outcome.stdout, stderr, code, outcome.exit)
        return outcome

    async def _assignment(
        self, word: Word, env: Mapping[str, str], substitute: Substitute
    ) -> tuple[str, str]:
        first = word.parts[0]
        name, _, rest = first.text.partition("=")
        value_word = Word((Part(rest, first.quote), *word.parts[1:]))
        fields = await expand_word(value_word, env, self.machine.last_status, substitute)
        return name, " ".join(fields)

    async def _target(
        self, stage: Stage, env: Mapping[str, str], substitute: Substitute
    ) -> tuple[str, bool] | None:
        if stage.redirect is None:
            return None
        word, append = stage.redirect
        names = await expand_word(word, env, self.machine.last_status, substitute)
        if len(names) != 1:
            raise ShellSyntaxError(f"{word.literal}: ambiguous redirect")
        return names[0], append

    # -- commands ---------------------------------------------------------------------------
    async def _execute(
        self, argv: list[str], stdin: str, root: bool, depth: int, env: Mapping[str, str]
    ) -> Outcome:
        name = argv[0]
        services, machine = self.services, self.machine

        async def invoke(command: Sequence[str], as_root: bool) -> Outcome:
            return await self._execute(list(command), stdin, as_root, depth, env)

        async def run_line(text: str) -> Outcome:
            if depth + 1 > MAX_DEPTH:
                return Outcome.fail("bash: commands are nested too deeply", 1)
            return await self._line(text, depth + 1)

        spec = services.registry.get(name)
        if spec is not None:
            ctx = CommandContext(machine, services, env, stdin, root, invoke, run_line)
            try:
                return await spec.handler(ctx, argv[1:])
            except UsageError as error:
                return Outcome.fail(f"{name}: {error}", 2)
            except Exception:  # a bug in a command must not end the session
                self._log.error("terminal command failed", command=name, exc_info=True)
                return Outcome.fail(f"{name}: internal error", 70)
        program = machine.program(name)
        if program is not None:
            package, binary = program
            return services.universe.run(package, binary, argv[1:])
        if "/" in name:
            return Outcome.fail(f"bash: {name}: No such file or directory", 127)
        suggestion = services.universe.by_bin(name)
        if suggestion is not None:
            return Outcome.fail(
                f"The program '{name}' is not in your PATH. You can make it available in an\n"
                f"ephemeral shell by typing:\n  nix-shell -p {suggestion.attr}",
                127,
            )
        return Outcome.fail(f"bash: {name}: command not found", 127)
