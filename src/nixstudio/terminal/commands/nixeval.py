"""Evaluating Nix: ``nix eval``, ``nix-instantiate`` and ``nix repl``.

These are the only commands that reach beyond the simulation: the expression goes to the runner,
with all of its limits (size, time, ``restrict-eval``, simulated mode when Nix is absent), and
nothing else about the terminal changes what runs. ``terminal_eval_enabled`` switches it off."""

from __future__ import annotations

import re
from collections.abc import Sequence

from nixstudio.runner import CellKind, EvalMode, RunnerError, RunRequest
from nixstudio.terminal.commands.registry import CommandContext, CommandSpec, Services, UsageError
from nixstudio.terminal.machine import NIX_VERSION, Machine
from nixstudio.terminal.models import Outcome
from nixstudio.terminal.vfs import FsError, join

GROUP = "nix"
MAX_BINDINGS = 20
_BINDING = re.compile(r"([A-Za-z_][\w'-]*)\s*=(?!=)\s*(.+)", re.DOTALL)
_REPL_HELP = """\
The following commands are available:

  <expr>        Evaluate and print the expression
  <x> = <expr>  Bind the expression to the variable x
  :q            Exit nix-repl
  :?, :h, :help Show this help

(A simulated REPL: each line is evaluated on its own, with your bindings added.)
"""


async def evaluate(
    services: Services, code: str, *, instantiate: bool = False, as_json: bool = False
) -> Outcome:
    """Send one expression to the runner and turn the result into command output."""
    if not services.config.eval_enabled or services.runner is None:
        return Outcome.fail("error: evaluating expressions is not available in this terminal")
    mode = EvalMode.INSTANTIATE if instantiate else EvalMode.EVAL
    try:
        execution = await services.runner.run(RunRequest(code, CellKind.NIX, mode, as_json))
    except RunnerError as error:
        return Outcome.fail(f"error: {error}")
    stderr = execution.stderr
    if execution.timed_out:
        stderr += "error: evaluation timed out\n"
    exit_code = 124 if execution.exit_code is None else execution.exit_code
    return Outcome(execution.stdout, stderr, exit_code)


def _code_from(
    ctx: CommandContext, expr: str | None, files: Sequence[str]
) -> tuple[str | None, str]:
    """The code to evaluate: ``--expr`` text, or the text of a file of the simulated machine."""
    if expr is not None:
        return expr, ""
    if len(files) != 1:
        return None, "give one expression (--expr) or one file"
    machine = ctx.machine
    try:
        return machine.fs.read(join(machine.cwd, files[0])), ""
    except FsError as error:
        return None, f"{files[0]}: {error}"


async def nix_instantiate(ctx: CommandContext, args: Sequence[str]) -> Outcome:
    evaluate_now = as_json = False
    expr: str | None = None
    files: list[str] = []
    items = list(args)
    while items:
        arg = items.pop(0)
        if arg in ("-E", "--expr") and items:
            expr = items.pop(0)
        elif arg == "--eval":
            evaluate_now = True
        elif arg == "--json":
            as_json = True
        elif arg in ("--strict", "--read-write-mode"):
            continue
        elif arg.startswith("-"):
            raise UsageError(f"unsupported option '{arg}'")
        else:
            files.append(arg)
    code, problem = _code_from(ctx, expr, files)
    if code is None:
        return Outcome.fail(f"error: {problem}")
    return await evaluate(ctx.services, code, instantiate=not evaluate_now, as_json=as_json)


async def sub_eval(ctx: CommandContext, args: Sequence[str]) -> Outcome:
    as_json = False
    expr: str | None = None
    files: list[str] = []
    items = list(args)
    while items:
        arg = items.pop(0)
        if arg == "--expr" and items:
            expr = items.pop(0)
        elif arg == "--file" and items:
            files.append(items.pop(0))
        elif arg == "--json":
            as_json = True
        elif arg in ("--impure", "--strict"):
            continue
        elif arg.startswith("-"):
            raise UsageError(f"unsupported option '{arg}'")
        else:
            return Outcome.fail(
                "error: this simulation evaluates --expr or --file only, not installables"
            )
    code, problem = _code_from(ctx, expr, files)
    if code is None:
        return Outcome.fail(f"error: {problem}")
    return await evaluate(ctx.services, code, as_json=as_json)


async def sub_repl(ctx: CommandContext, args: Sequence[str]) -> Outcome:
    services = ctx.services
    if not services.config.eval_enabled or services.runner is None:
        return Outcome.fail("error: evaluating expressions is not available in this terminal")
    ctx.machine.repl = {}
    return Outcome.out(f"Welcome to Nix {NIX_VERSION}. Type :? for help.\n\n")


async def repl_step(services: Services, machine: Machine, line: str) -> Outcome:
    """One line typed at the ``nix-repl>`` prompt."""
    text = line.strip()
    bindings = machine.repl
    assert bindings is not None
    if not text:
        return Outcome()
    if text.startswith(":"):
        command = text.split()[0]
        if command in (":q", ":quit"):
            machine.repl = None
            return Outcome()
        if command in (":?", ":h", ":help"):
            return Outcome.out(_REPL_HELP)
        return Outcome.fail(f"error: unknown command '{command}'")
    binding = _BINDING.fullmatch(text)
    if binding is not None:
        name = binding.group(1)
        if name not in bindings and len(bindings) >= MAX_BINDINGS:
            return Outcome.fail(f"error: at most {MAX_BINDINGS} variables can be bound")
        bindings[name] = binding.group(2)
        return Outcome()
    code = text
    if bindings:
        lets = " ".join(f"{name} = ({value});" for name, value in bindings.items())
        code = f"let {lets} in ({text})"
    return await evaluate(services, code)


def commands() -> tuple[CommandSpec, ...]:
    return (
        CommandSpec(
            "nix-instantiate",
            GROUP,
            "evaluate an expression, or write its derivation",
            "nix-instantiate [--eval] [--json] (-E expression | file.nix)",
            nix_instantiate,
        ),
    )
