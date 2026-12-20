"""Helpers the command modules share: option parsing and finding what an argument names."""

from __future__ import annotations

from collections.abc import Sequence

from nixstudio.terminal.commands.registry import CommandContext, UsageError
from nixstudio.terminal.universe import SYSTEM, Package
from nixstudio.terminal.vfs import FsError, join


def parse_short(args: Sequence[str], allowed: str) -> tuple[set[str], list[str]]:
    """Split ``-abc`` style options from operands. ``--`` ends the options. A lone ``-`` is an
    operand. Raises ``UsageError`` for an option not in ``allowed``."""
    flags: set[str] = set()
    operands: list[str] = []
    options = True
    for arg in args:
        if options and arg == "--":
            options = False
        elif options and arg.startswith("-") and len(arg) > 1 and not arg[1].isdigit():
            for letter in arg[1:]:
                if letter not in allowed:
                    raise UsageError(f"invalid option -- '{letter}'")
                flags.add(letter)
        else:
            operands.append(arg)
    return flags, operands


def installable(ctx: CommandContext, text: str) -> tuple[Package | None, str]:
    """The package ``text`` names, or ``(None, error message)``.

    Understands ``nixpkgs#name``, a store path (or a file inside one, or a symbolic link to
    one), and the profile and system paths ``which`` prints."""
    universe = ctx.services.universe
    if "#" in text:
        flake, _, attr = text.partition("#")
        if flake not in ("nixpkgs", "flake:nixpkgs"):
            return None, f"flake '{flake}' is not available in this simulation (use nixpkgs#name)"
        attr = attr.removeprefix(f"legacyPackages.{SYSTEM}.").removeprefix(f"packages.{SYSTEM}.")
        found = universe.get(attr)
        if found is not None:
            return found, ""
        return None, (
            f"flake 'flake:nixpkgs' does not provide attribute 'packages.{SYSTEM}.{attr}', "
            f"'legacyPackages.{SYSTEM}.{attr}' or '{attr}'"
        )
    if "/" in text:
        machine = ctx.machine
        try:
            resolved = machine.fs.resolve(join(machine.cwd, text))
        except FsError as error:
            return None, f"{text}: {error}"
        found = universe.by_path(resolved)
        if found is not None:
            return found, ""
        program = machine.program(text)
        if program is not None:
            return program[0], ""
        return None, f"path '{resolved}' is not a store path this simulation knows"
    return None, f"'{text}' is not a flake reference or a path (use nixpkgs#{text})"
