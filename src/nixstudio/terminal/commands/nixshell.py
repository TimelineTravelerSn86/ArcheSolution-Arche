"""Entering environments: ``nix-shell``, ``nix shell`` and ``nix run``."""

from __future__ import annotations

from collections.abc import Sequence

from nixstudio.terminal.commands.registry import CommandContext, CommandSpec, UsageError
from nixstudio.terminal.commands.support import installable
from nixstudio.terminal.machine import Frame
from nixstudio.terminal.models import Outcome
from nixstudio.terminal.universe import Package

GROUP = "nix"
MAX_DEPTH = 8  # environments inside environments: bounded like everything else in a session


async def _enter(
    ctx: CommandContext,
    packages: Sequence[Package],
    *,
    interactive: bool,
    command: Sequence[str] | str | None,
) -> Outcome:
    """Put the packages on the PATH. With a command, run it inside and leave again; without
    one, stay until ``exit``."""
    machine = ctx.machine
    if len(machine.frames) >= MAX_DEPTH:
        return Outcome.fail(
            f"error: environments are nested too deeply (at most {MAX_DEPTH} levels)"
        )
    fetched = machine.fetch(packages)
    machine.frames.append(Frame(tuple(packages), interactive))
    if command is None:
        return Outcome(stderr=fetched)
    try:
        if isinstance(command, str):
            result = await ctx.run_line(command)
        else:
            result = await ctx.invoke(list(command), ctx.root)
    finally:
        machine.frames.pop()
    return Outcome(result.stdout, fetched + result.stderr, result.code, result.exit)


async def nix_shell(ctx: CommandContext, args: Sequence[str]) -> Outcome:
    names: list[str] = []
    others: list[str] = []
    command: str | None = None
    collecting = False
    items = list(args)
    while items:
        arg = items.pop(0)
        if arg in ("-p", "--packages"):
            collecting = True
        elif arg in ("--run", "--command"):
            if not items:
                raise UsageError(f"{arg} needs a command")
            command, collecting = items.pop(0), False
        elif arg in ("--pure", "--impure"):
            continue
        elif arg.startswith("-"):
            raise UsageError(f"unsupported option '{arg}'")
        elif collecting:
            names.append(arg)
        else:
            others.append(arg)
    if others or not names:
        machine = ctx.machine
        files = ("shell.nix", "default.nix")
        has_file = any(machine.fs.exists(f"{machine.cwd}/{name}") for name in files)
        if not others and not has_file:
            return Outcome.fail(
                "error: no argument specified and no 'shell.nix' or 'default.nix' file found "
                "in the working directory"
            )
        return Outcome.fail(
            "error: this simulation cannot evaluate a .nix file; use nix-shell -p <packages>"
        )
    packages: list[Package] = []
    for name in names:
        package = ctx.services.universe.get(name)
        if package is None:
            return Outcome.fail(f"error: undefined variable '{name}'")
        packages.append(package)
    return await _enter(ctx, packages, interactive=True, command=command)


def _split_command(args: Sequence[str]) -> tuple[list[str], list[str] | None]:
    """``(installables, command)`` for ``nix shell A B -c cmd args``."""
    for index, arg in enumerate(args):
        if arg in ("-c", "--command"):
            return list(args[:index]), list(args[index + 1 :])
    return list(args), None


async def sub_shell(ctx: CommandContext, args: Sequence[str]) -> Outcome:
    names, command = _split_command(args)
    if command is not None and not command:
        raise UsageError("--command needs a command")
    packages: list[Package] = []
    for name in names:
        if name.startswith("-"):
            raise UsageError(f"unsupported option '{name}'")
        package, problem = installable(ctx, name)
        if package is None:
            return Outcome.fail(f"error: {problem}")
        packages.append(package)
    if not packages:
        raise UsageError("expected at least one package, such as nixpkgs#hello")
    return await _enter(ctx, packages, interactive=False, command=command)


async def sub_run(ctx: CommandContext, args: Sequence[str]) -> Outcome:
    items = list(args)
    if "--" in items:
        split = items.index("--")
        items, rest = items[:split], items[split + 1 :]
    else:
        rest = []
    names = [item for item in items if not item.startswith("-")]
    if len(names) != 1:
        raise UsageError("expected exactly one installable, such as nixpkgs#hello")
    package, problem = installable(ctx, names[0])
    if package is None:
        return Outcome.fail(f"error: {problem}")
    fetched = ctx.machine.fetch([package])
    binary = package.main
    if binary is None:
        path = ctx.services.universe.path(package)
        target = f"{path}/bin/{package.attr}"
        missing = f"error: unable to execute '{target}': No such file or directory\n"
        return Outcome(stderr=fetched + missing, code=1)
    result = ctx.services.universe.run(package, binary, rest)
    return Outcome(result.stdout, fetched + result.stderr, result.code)


def commands() -> tuple[CommandSpec, ...]:
    return (
        CommandSpec(
            "nix-shell",
            GROUP,
            "start a shell with packages on the PATH (until `exit`)",
            "nix-shell -p package... [--run 'command']",
            nix_shell,
        ),
    )
