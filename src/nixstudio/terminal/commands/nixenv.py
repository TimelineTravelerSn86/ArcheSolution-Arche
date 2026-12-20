"""``nix-env``: the user's profile and its generations."""

from __future__ import annotations

import fnmatch
from collections.abc import Sequence

from nixstudio.terminal.commands.registry import CommandContext, CommandSpec, UsageError
from nixstudio.terminal.machine import NIX_VERSION
from nixstudio.terminal.models import Outcome
from nixstudio.terminal.universe import Package, fabricated_hash

GROUP = "nix"
CHANNEL = "nixos"
_LONG = {
    "--query": "q",
    "--available": "a",
    "--install": "i",
    "--attr": "A",
    "--uninstall": "e",
    "--list-generations": "list",
    "--rollback": "rollback",
    "--switch-generation": "G",
    "--version": "version",
    "--attr-path": "P",
}
_SHORT = "qaiAeGP"


def _parse(args: Sequence[str]) -> tuple[set[str], list[str]]:
    flags: set[str] = set()
    operands: list[str] = []
    for arg in args:
        if arg.startswith("--"):
            if arg not in _LONG:
                raise UsageError(f"unrecognised flag '{arg}'")
            flags.add(_LONG[arg])
        elif arg.startswith("-") and len(arg) > 1:
            for letter in arg[1:]:
                if letter not in _SHORT:
                    raise UsageError(f"unrecognised flag '-{letter}'")
                flags.add(letter)
        else:
            operands.append(arg)
    return flags, operands


def _error(text: str) -> Outcome:
    return Outcome.fail(f"error: {text}")


def _attr(text: str) -> tuple[str, str]:
    """``nixos.hello`` -> ``("nixos", "hello")``; ``hello`` -> ``("", "hello")``."""
    channel, dot, attr = text.partition(".")
    return (channel, attr) if dot else ("", text)


async def nix_env(ctx: CommandContext, args: Sequence[str]) -> Outcome:
    flags, operands = _parse(args)
    if "version" in flags:
        return Outcome.out(f"nix-env (Nix) {NIX_VERSION}\n")
    if "list" in flags:
        return _list_generations(ctx)
    if "rollback" in flags:
        return _switch(ctx, None)
    if "G" in flags:
        if len(operands) != 1 or not operands[0].isdigit():
            raise UsageError("--switch-generation needs a generation number")
        return _switch(ctx, int(operands[0]))
    if "q" in flags:
        return _query(ctx, flags, operands)
    if "e" in flags:
        return _uninstall(ctx, operands)
    if "i" in flags:
        return _install(ctx, flags, operands)
    return _error("no operation specified (use -i, -e, -q, --list-generations or --rollback)")


def _list_generations(ctx: CommandContext) -> Outcome:
    machine = ctx.machine
    lines = []
    for generation in machine.profile:
        mark = "(current)" if generation.number == machine.profile_current else ""
        lines.append(f"{generation.number:>4}   {generation.time}   {mark}".rstrip())
    return Outcome.out("".join(line + "\n" for line in lines))


def _switch(ctx: CommandContext, target: int | None) -> Outcome:
    machine = ctx.machine
    current = machine.profile_current
    numbers = [g.number for g in machine.profile]
    if target is None:
        older = [n for n in numbers if n < current]
        if not older:
            return _error(f"no generation older than the current ({current}) exists")
        target = max(older)
    elif target not in numbers:
        return _error(f"generation {target} does not exist")
    machine.profile_current = target
    return Outcome(stderr=f"switching from generation {current} to {target}\n")


def _query(ctx: CommandContext, flags: set[str], operands: Sequence[str]) -> Outcome:
    machine, universe = ctx.machine, ctx.services.universe
    if "A" in flags:
        chosen = [universe.get(_attr(op)[1]) for op in operands]
        packages: list[Package] = [p for p in chosen if p is not None]
    elif "a" in flags:
        packages = (
            [p for pattern in operands for p in universe.match(pattern)]
            if operands
            else list(universe.packages)
        )
    else:
        installed = [universe.get(attr) for attr in machine.profile_packages()]
        packages = [p for p in installed if p is not None]
        if operands:
            packages = [
                p for p in packages if any(fnmatch.fnmatchcase(p.name, o) for o in operands)
            ]
    unique = sorted({p.attr: p for p in packages}.values(), key=lambda p: p.name)
    lines = [f"{CHANNEL}.{p.attr}  {p.name}" if "P" in flags else p.name for p in unique]
    return Outcome.out("".join(line + "\n" for line in lines))


def _install(ctx: CommandContext, flags: set[str], operands: Sequence[str]) -> Outcome:
    machine, universe = ctx.machine, ctx.services.universe
    if not operands:
        return _error("no packages were given to install")
    chosen: list[Package] = []
    for selector in operands:
        if "A" in flags:
            channel, attr = _attr(selector)
            found = universe.get(attr) if channel in ("nixos", "nixpkgs") else None
            if found is None:
                missing = attr or selector
                return _error(f"attribute '{missing}' in selection path '{selector}' not found")
        else:
            found = universe.find(selector)
            if found is None:
                return _error(f"selector '{selector}' matches no derivations")
        chosen.append(found)
    current = list(machine.profile_packages())
    notes: list[str] = []
    for package in chosen:
        if package.attr in current:
            notes.append(f"replacing old '{package.name}'")
        notes.append(f"installing '{package.name}'")
    fetched = machine.fetch(chosen)
    attrs = [*current, *(p.attr for p in chosen)]
    generation = machine.new_profile_generation(attrs)
    drv = fabricated_hash("user-environment", str(generation.number), *generation.packages)
    building = f"building '/nix/store/{drv}-user-environment.drv'..."
    return Outcome(stderr="\n".join(notes) + "\n" + fetched + building + "\n")


def _uninstall(ctx: CommandContext, operands: Sequence[str]) -> Outcome:
    machine, universe = ctx.machine, ctx.services.universe
    if not operands:
        return _error("no packages were given to uninstall")
    current = list(machine.profile_packages())
    removed: list[Package] = []
    for selector in operands:
        matches = [
            p
            for p in (universe.get(attr) for attr in current)
            if p is not None
            and (fnmatch.fnmatchcase(p.attr, selector) or fnmatch.fnmatchcase(p.name, selector))
        ]
        if not matches:
            return _error(f"selector '{selector}' matches no installed derivations")
        removed += matches
    gone = {p.attr for p in removed}
    generation = machine.new_profile_generation(a for a in current if a not in gone)
    lines = [f"uninstalling '{p.name}'" for p in removed]
    drv = fabricated_hash("user-environment", str(generation.number), *generation.packages)
    lines.append(f"building '/nix/store/{drv}-user-environment.drv'...")
    return Outcome(stderr="\n".join(lines) + "\n")


def commands() -> tuple[CommandSpec, ...]:
    return (
        CommandSpec(
            "nix-env",
            GROUP,
            "install, remove and list the packages of your profile",
            "nix-env [-q [-a] [-P] [pattern...]] [-iA nixos.name...] [-i name...] [-e name...] "
            "[--list-generations] [--rollback] [-G n]",
            nix_env,
        ),
    )
