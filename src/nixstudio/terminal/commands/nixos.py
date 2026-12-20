"""NixOS itself: ``nixos-version``, ``nixos-rebuild`` and ``systemctl``.

The configuration is the text of ``/etc/nixos/configuration.nix`` in the simulated file system
(writable by the user here, so ``echo ... >> /etc/nixos/configuration.nix`` is how to edit it).
``nixos-rebuild`` reads it with the simple reader of ``nixos_config`` and makes a new system
generation when it changed."""

from __future__ import annotations

from collections.abc import Sequence

from nixstudio.terminal.commands.registry import CommandContext, CommandSpec, UsageError
from nixstudio.terminal.machine import NIXOS_VERSION, SystemGeneration
from nixstudio.terminal.models import Outcome
from nixstudio.terminal.nixos_config import SERVICES, ConfigFacts, read_config
from nixstudio.terminal.vfs import FsError

GROUP = "nixos"
CONFIG = "/etc/nixos/configuration.nix"
_ACTIONS = ("switch", "test", "boot", "build", "dry-build", "list-generations")
_ACTIVATION = (
    "activating the configuration...",
    "setting up /etc...",
    "reloading user units for {user}...",
    "setting up tmpfiles",
)


def _units(services: Sequence[str]) -> list[str]:
    return [f"{SERVICES[name]}.service" for name in services if name in SERVICES]


def _check(ctx: CommandContext, facts: ConfigFacts) -> str:
    """The first problem in the configuration, as Nix would say it ('' if none)."""
    for attr in facts.packages:
        if ctx.services.universe.get(attr) is None:
            return f"undefined variable '{attr}'\n       at {CONFIG}"
    for name in facts.services:
        if name not in SERVICES:
            return f"The option `services.{name}.enable' does not exist."
    return ""


async def nixos_version(ctx: CommandContext, args: Sequence[str]) -> Outcome:
    return Outcome.out(NIXOS_VERSION + "\n")


async def nixos_rebuild(ctx: CommandContext, args: Sequence[str]) -> Outcome:
    action = next((arg for arg in args if arg in _ACTIONS), None)
    rollback = "--rollback" in args
    for arg in args:
        if arg.startswith("-") and arg not in ("--rollback", "--show-trace", "--upgrade", "-v"):
            raise UsageError(f"unsupported option '{arg}'")
    if action is None:
        raise UsageError(f"expected an action: {', '.join(_ACTIONS)}")
    machine = ctx.machine
    if action == "list-generations":
        return _list_generations(ctx)
    if not ctx.root:
        return Outcome.fail(f"error: you must run this as root (try: sudo nixos-rebuild {action})")
    notes = ["building the system configuration..."]
    if rollback:
        return _roll_back(ctx, notes)
    try:
        text = machine.fs.read(CONFIG)
    except FsError:
        return Outcome.fail(f"error: file '{CONFIG}' does not exist")
    facts = read_config(text)
    problem = _check(ctx, facts)
    if problem:
        return Outcome.fail(f"error: {problem}")
    packages = (ctx.services.universe.get(attr) for attr in facts.packages)
    fetched = machine.fetch(p for p in packages if p is not None)
    changed = text != machine.profile_generation(machine.system_current).config
    if action == "dry-build":
        return _render(notes)
    if action == "build":
        try:
            machine.fs.symlink(machine.system_path(text), f"{machine.cwd}/result")
        except FsError as error:
            return Outcome.fail(f"error: cannot create symlink 'result': {error}")
        return _render(notes, fetched)
    if action == "boot":
        if changed:
            machine.new_system_generation(text)
        notes.append("(the new configuration is used from the next boot)")
        return _render(notes, fetched)
    previous = machine.current_system()
    if action == "test":
        now = SystemGeneration(machine.system_current, machine.timestamp(), text, facts)
    elif changed:
        now = machine.new_system_generation(text)
    else:
        now = machine.profile_generation(machine.system_current)
    machine.running = now
    return _activate(ctx, previous, now, notes, fetched)


def _list_generations(ctx: CommandContext) -> Outcome:
    machine = ctx.machine
    version = NIXOS_VERSION.split(" ")[0]
    lines = ["Generation  Build-date           NixOS version"]
    for generation in machine.system:
        mark = "  current" if generation.number == machine.system_current else ""
        lines.append(f"{generation.number:<11} {generation.time}  {version}{mark}")
    return Outcome.out("".join(line + "\n" for line in lines))


def _roll_back(ctx: CommandContext, notes: list[str]) -> Outcome:
    machine = ctx.machine
    current = machine.system_current
    older = [g.number for g in machine.system if g.number < current]
    if not older:
        return Outcome.fail(f"error: no generation older than the current ({current}) exists")
    target = machine.profile_generation(max(older))
    notes.append(f"switching profile from version {current} to version {target.number}")
    previous = machine.current_system()
    machine.system_current, machine.running = target.number, target
    return _activate(ctx, previous, target, notes)


def _render(notes: Sequence[str], fetched: str = "") -> Outcome:
    """The first note (the build announcement), what was fetched, then the other notes."""
    head, rest = notes[0], notes[1:]
    return Outcome(stderr=head + "\n" + fetched + "".join(line + "\n" for line in rest))


def _activate(
    ctx: CommandContext,
    previous: SystemGeneration,
    now: SystemGeneration,
    notes: list[str],
    fetched: str = "",
) -> Outcome:
    machine = ctx.machine
    notes = [*notes, *(line.format(user=machine.user) for line in _ACTIVATION)]
    old, new = set(_units(previous.facts.services)), set(_units(now.facts.services))
    if new - old:
        notes.append("the following new units were started: " + ", ".join(sorted(new - old)))
    if old - new:
        notes.append("stopping the following units: " + ", ".join(sorted(old - new)))
    if now.facts.hostname:
        machine.hostname = now.facts.hostname
    return _render(notes, fetched)


async def systemctl(ctx: CommandContext, args: Sequence[str]) -> Outcome:
    action, units = (args[0], list(args[1:])) if args else ("", [])
    if action not in ("status", "is-active") or not units:
        raise UsageError("usage: systemctl status|is-active <unit>")
    active = {"systemd-journald.service", *_units(ctx.machine.current_system().facts.services)}
    out: list[str] = []
    err: list[str] = []
    code = 0
    for unit in units:
        name = unit if "." in unit else f"{unit}.service"
        known = name in active or name in {f"{u}.service" for u in SERVICES.values()}
        if action == "is-active":
            out.append("active" if name in active else "inactive")
            code = code or (0 if name in active else 3)
        elif name in active:
            out += [
                f"● {name} - {name.removesuffix('.service')}",
                f"     Loaded: loaded (/etc/systemd/system/{name}; enabled; preset: enabled)",
                "     Active: active (running) since Sun 2024-06-30 09:00:00 UTC",
            ]
        elif known:
            out += [f"○ {name}", "     Loaded: loaded", "     Active: inactive (dead)"]
            code = code or 3
        else:
            err.append(f"Unit {name} could not be found.")
            code = 4
    return Outcome("".join(line + "\n" for line in out), "".join(line + "\n" for line in err), code)


def commands() -> tuple[CommandSpec, ...]:
    return (
        CommandSpec(
            "nixos-version", GROUP, "print the NixOS version", "nixos-version", nixos_version
        ),
        CommandSpec(
            "nixos-rebuild",
            GROUP,
            "build and activate /etc/nixos/configuration.nix (needs sudo)",
            "sudo nixos-rebuild switch|test|boot|build|dry-build [--rollback]"
            " | nixos-rebuild list-generations",
            nixos_rebuild,
        ),
        CommandSpec(
            "systemctl",
            GROUP,
            "show the state of a service",
            "systemctl status|is-active <unit>",
            systemctl,
        ),
    )
