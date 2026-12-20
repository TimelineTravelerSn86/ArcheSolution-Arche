"""The everyday commands: files, directories, the shell's own state, and ``help``."""

from __future__ import annotations

from collections.abc import Sequence

from nixstudio.terminal.commands.registry import CommandContext, CommandSpec, UsageError
from nixstudio.terminal.commands.support import parse_short
from nixstudio.terminal.machine import Machine
from nixstudio.terminal.models import Outcome
from nixstudio.terminal.vfs import FsError, join

GROUP = "shell"
#: Commands that live inside the shell itself: ``which`` has no file to point at.
SHELL_BUILTINS = frozenset({"cd", "exit", "export", "unset", "history", "help", "true", "false"})
_ASSIGN = "="


def _lines(items: Sequence[str]) -> str:
    return "".join(item + "\n" for item in items)


async def _echo(ctx: CommandContext, args: Sequence[str]) -> Outcome:
    newline = not (args and args[0] == "-n")
    words = args[0 if newline else 1 :]
    return Outcome.out(" ".join(words) + ("\n" if newline else ""))


async def _pwd(ctx: CommandContext, args: Sequence[str]) -> Outcome:
    return Outcome.out(ctx.machine.cwd + "\n")


async def _cd(ctx: CommandContext, args: Sequence[str]) -> Outcome:
    machine = ctx.machine
    target = args[0] if args else machine.home
    try:
        resolved, node = machine.fs.stat(join(machine.cwd, target))
    except FsError as error:
        return Outcome.fail(f"bash: cd: {target}: {error}")
    if node.kind != "dir":
        return Outcome.fail(f"bash: cd: {target}: Not a directory")
    machine.cwd = resolved
    return Outcome()


def _long(machine: Machine, directory: str, name: str) -> str:
    node = machine.fs.node(join(directory, name))
    assert node is not None
    if node.kind == "dir":
        perms = "drwxr-xr-x"
    elif node.kind == "link":
        perms = "lrwxrwxrwx"
    else:
        perms = "-r-xr-xr-x" if node.exe else "-rw-r--r--"
    owner = "root root" if node.readonly else f"{machine.user} users"
    arrow = f" -> {node.target}" if node.kind == "link" else ""
    return f"{perms} 1 {owner} {node.size:>6} Jun 30 09:00 {name}{arrow}"


async def _ls(ctx: CommandContext, args: Sequence[str]) -> Outcome:
    machine = ctx.machine
    flags, paths = parse_short(args, "al1")
    paths = paths or ["."]
    out: list[str] = []
    err: list[str] = []
    for path in paths:
        try:
            resolved, node = machine.fs.stat(join(machine.cwd, path))
        except FsError as error:
            err.append(f"ls: cannot access '{path}': {error}")
            continue
        if node.kind != "dir":
            out.append(_long(machine, machine.cwd, path) if "l" in flags else path)
            continue
        names = machine.fs.listdir(resolved)
        names = [".", "..", *names] if "a" in flags else [n for n in names if not n.startswith(".")]
        if len(paths) > 1:
            out.append(f"{path}:")
        out += [_long(machine, resolved, n) if "l" in flags else n for n in names]
        if len(paths) > 1:
            out.append("")
    return Outcome(_lines(out), _lines(err), 2 if err else 0)


async def _cat(ctx: CommandContext, args: Sequence[str]) -> Outcome:
    if not args:
        return Outcome.out(ctx.stdin)
    out: list[str] = []
    err: list[str] = []
    for arg in args:
        if arg == "-":
            out.append(ctx.stdin)
            continue
        try:
            out.append(ctx.machine.fs.read(join(ctx.machine.cwd, arg)))
        except FsError as error:
            err.append(f"cat: {arg}: {error}")
    return Outcome("".join(out), _lines(err), 1 if err else 0)


async def _mkdir(ctx: CommandContext, args: Sequence[str]) -> Outcome:
    flags, paths = parse_short(args, "p")
    if not paths:
        raise UsageError("missing operand")
    err = []
    for path in paths:
        try:
            ctx.machine.fs.mkdir(join(ctx.machine.cwd, path), parents="p" in flags)
        except FsError as error:
            err.append(f"mkdir: cannot create directory '{path}': {error}")
    return Outcome(stderr=_lines(err), code=1 if err else 0)


async def _touch(ctx: CommandContext, args: Sequence[str]) -> Outcome:
    if not args:
        raise UsageError("missing file operand")
    err = []
    for path in args:
        try:
            ctx.machine.fs.touch(join(ctx.machine.cwd, path))
        except FsError as error:
            err.append(f"touch: cannot touch '{path}': {error}")
    return Outcome(stderr=_lines(err), code=1 if err else 0)


async def _rm(ctx: CommandContext, args: Sequence[str]) -> Outcome:
    flags, paths = parse_short(args, "rRf")
    if not paths and "f" not in flags:
        raise UsageError("missing operand")
    err = []
    for path in paths:
        try:
            ctx.machine.fs.remove(join(ctx.machine.cwd, path), recursive=bool({"r", "R"} & flags))
        except FsError as error:
            if "f" in flags and str(error) == "No such file or directory":
                continue
            err.append(f"rm: cannot remove '{path}': {error}")
    return Outcome(stderr=_lines(err), code=1 if err else 0)


async def _readlink(ctx: CommandContext, args: Sequence[str]) -> Outcome:
    flags, paths = parse_short(args, "f")
    if len(paths) != 1:
        raise UsageError("expected exactly one operand")
    machine = ctx.machine
    try:
        if "f" in flags:
            return Outcome.out(machine.fs.resolve(join(machine.cwd, paths[0])) + "\n")
        return Outcome.out(machine.fs.readlink(join(machine.cwd, paths[0])) + "\n")
    except FsError:
        return Outcome(code=1)


async def _whoami(ctx: CommandContext, args: Sequence[str]) -> Outcome:
    return Outcome.out(("root" if ctx.root else ctx.machine.user) + "\n")


async def _hostname(ctx: CommandContext, args: Sequence[str]) -> Outcome:
    return Outcome.out(ctx.machine.hostname + "\n")


async def _uname(ctx: CommandContext, args: Sequence[str]) -> Outcome:
    flags, _ = parse_short(args, "asrnm")
    host = ctx.machine.hostname
    fields = {"s": "Linux", "n": host, "r": "6.6.35", "m": "x86_64"}
    if "a" in flags:
        return Outcome.out(f"Linux {host} 6.6.35 #1-NixOS SMP PREEMPT_DYNAMIC x86_64 GNU/Linux\n")
    chosen = [value for key, value in fields.items() if key in flags] or [fields["s"]]
    return Outcome.out(" ".join(chosen) + "\n")


async def _env(ctx: CommandContext, args: Sequence[str]) -> Outcome:
    return Outcome.out(_lines([f"{k}={v}" for k, v in sorted(ctx.env.items())]))


async def _printenv(ctx: CommandContext, args: Sequence[str]) -> Outcome:
    if not args:
        return await _env(ctx, args)
    values = [ctx.env[name] for name in args if name in ctx.env]
    return Outcome(_lines(values), "", 0 if len(values) == len(args) else 1)


async def _export(ctx: CommandContext, args: Sequence[str]) -> Outcome:
    if not args:
        shown = [f'declare -x {k}="{v}"' for k, v in sorted(ctx.machine.variables.items())]
        return Outcome.out(_lines(shown))
    err = []
    for arg in args:
        name, has_value, value = arg.partition(_ASSIGN)
        if not name.isidentifier():
            err.append(f"bash: export: `{arg}': not a valid identifier")
        elif has_value:
            ctx.machine.variables[name] = value
    return Outcome(stderr=_lines(err), code=1 if err else 0)


async def _unset(ctx: CommandContext, args: Sequence[str]) -> Outcome:
    for name in args:
        ctx.machine.variables.pop(name, None)
    return Outcome()


async def _which(ctx: CommandContext, args: Sequence[str]) -> Outcome:
    if not args:
        raise UsageError("missing operand")
    out: list[str] = []
    err: list[str] = []
    for name in args:
        found = ctx.machine.which(name)
        if found is not None:
            out.append(found[0])
        elif name in ctx.services.registry and name not in SHELL_BUILTINS:
            out.append(f"/run/current-system/sw/bin/{name}")
        else:
            err.append(f"which: no {name} in ({ctx.env.get('PATH', '')})")
    return Outcome(_lines(out), _lines(err), 1 if err else 0)


async def _history(ctx: CommandContext, args: Sequence[str]) -> Outcome:
    return Outcome.out(_lines([f"{e.number:>5}  {e.line}" for e in ctx.machine.history]))


async def _exit(ctx: CommandContext, args: Sequence[str]) -> Outcome:
    if ctx.machine.frames:
        ctx.machine.frames.pop()
        return Outcome(stderr="exit\n")
    return Outcome(stdout="logout\n", exit=True)


async def _sudo(ctx: CommandContext, args: Sequence[str]) -> Outcome:
    if not args:
        raise UsageError("usage: sudo command [arguments...]")
    return await ctx.invoke(list(args), True)


async def _true(ctx: CommandContext, args: Sequence[str]) -> Outcome:
    return Outcome()


async def _false(ctx: CommandContext, args: Sequence[str]) -> Outcome:
    return Outcome(code=1)


async def _help(ctx: CommandContext, args: Sequence[str]) -> Outcome:
    registry = ctx.services.registry
    if args:
        spec = registry.get(args[0])
        if spec is None:
            return Outcome.fail(f"help: no help for '{args[0]}'")
        return Outcome.out(f"{spec.usage}\n  {spec.summary}\n")
    lines = ["This is a simulated NixOS terminal: nothing here runs on a real machine.", ""]
    groups: dict[str, list[str]] = {}
    for info in registry.infos():
        groups.setdefault(info.group, []).append(info.name)
    for group, names in groups.items():
        lines.append(f"{group}: {' '.join(sorted(names))}")
    lines += ["", "Type 'help <command>' for details. Pipes, redirection, $VAR and $(...) work."]
    return Outcome.out(_lines(lines))


def commands() -> tuple[CommandSpec, ...]:
    def spec(name: str, summary: str, usage: str, handler: object) -> CommandSpec:
        return CommandSpec(name, GROUP, summary, usage, handler)  # type: ignore[arg-type]

    return (
        spec("echo", "print the arguments", "echo [-n] [text...]", _echo),
        spec("pwd", "print the current directory", "pwd", _pwd),
        spec("cd", "change directory", "cd [directory]", _cd),
        spec("ls", "list files", "ls [-a] [-l] [path...]", _ls),
        spec("cat", "print files", "cat [file...]", _cat),
        spec("mkdir", "make directories", "mkdir [-p] directory...", _mkdir),
        spec("touch", "create empty files", "touch file...", _touch),
        spec("rm", "remove files", "rm [-r] [-f] path...", _rm),
        spec("readlink", "print where a symbolic link points", "readlink [-f] path", _readlink),
        spec("whoami", "print the user name", "whoami", _whoami),
        spec("hostname", "print the host name", "hostname", _hostname),
        spec("uname", "print system information", "uname [-a] [-s] [-r] [-n] [-m]", _uname),
        spec("env", "print the environment", "env", _env),
        spec("printenv", "print environment variables", "printenv [name...]", _printenv),
        spec("export", "set shell variables", "export [NAME=value...]", _export),
        spec("unset", "remove shell variables", "unset NAME...", _unset),
        spec("which", "show where a command comes from", "which command...", _which),
        spec("history", "show the commands of this session", "history", _history),
        spec("exit", "leave the current shell (or end the session)", "exit", _exit),
        spec("sudo", "run a command as root", "sudo command [arguments...]", _sudo),
        spec("true", "do nothing, successfully", "true", _true),
        spec("false", "do nothing, unsuccessfully", "false", _false),
        spec("help", "list commands, or explain one", "help [command]", _help),
    )


__all__ = ["SHELL_BUILTINS", "commands"]
