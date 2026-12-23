"""Confining a bash cell: its own namespaces and a read-only view of the system, nothing else.

``confine`` limits how much a cell may *use*. This limits what it may *see and reach*. A bash
cell runs under bubblewrap (``bwrap``, the tool Flatpak is built on), which gives it:

* new user, PID, IPC, UTS and (unless ``runner_sandbox_network``) network namespaces: it cannot
  signal the server's processes, see them, or open a connection to anything;
* a root file system made only of what it needs to run programs: the system directories, read
  only, an empty ``/tmp``, a fresh ``/proc`` and ``/dev``, and its own working directory. The
  server's data, settings, home and ``.env`` are simply not there;
* no capabilities, a session of its own (no terminal to inject keystrokes into), and death with
  the server (``--die-with-parent``).

Honest limits: this is a container, not a virtual machine. It relies on the kernel's namespace
isolation, on ``bwrap`` being the version the distribution ships, and it does not filter system
calls (no seccomp profile); a kernel bug can still be an escape. It is a large step up from a
cell that can do whatever the server's user can, not a reason to give strangers a shell.

A sandbox that cannot be had is not skipped: bash cells then do not run at all (see
``resolve``), unless the operator chose ``runner_sandbox = none`` knowing what that means.
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass

#: What a program needs to start: the system's own directories, bound read-only when they exist.
SYSTEM_DIRS = ("/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/nix", "/run/current-system")
SYSTEM_FILES = ("/etc/ld.so.cache",)

BUBBLEWRAP = "bubblewrap"
OFF = "off"
UNAVAILABLE = "unavailable"


@dataclass(frozen=True, slots=True)
class Bubblewrap:
    """The ``bwrap`` command line for one cell."""

    binary: str
    network: bool = False

    def command(self, argv: Sequence[str], workdir: str) -> list[str]:
        """``argv``, started inside the sandbox with ``workdir`` (the cell's own folder, at the
        same path, so the environment that mentions it stays true) as the only writable place
        besides ``/tmp``."""
        flags = [
            "--die-with-parent",
            "--new-session",
            "--unshare-user",
            "--unshare-pid",
            "--unshare-ipc",
            "--unshare-uts",
            "--unshare-cgroup-try",
            *([] if self.network else ["--unshare-net"]),
            "--cap-drop",
            "ALL",
            "--hostname",
            "nixstudio",
            "--proc",
            "/proc",
            "--dev",
            "/dev",
            "--tmpfs",
            "/tmp",  # noqa: S108 (inside the sandbox)
        ]
        for path in SYSTEM_DIRS + SYSTEM_FILES:
            flags += ["--ro-bind-try", path, path]
        flags += ["--bind", workdir, workdir, "--chdir", workdir]
        return [self.binary, *flags, "--", *argv]


@dataclass(frozen=True, slots=True)
class Verdict:
    """What the runner decided about confinement, once."""

    state: str  # BUBBLEWRAP, OFF (chosen by the operator) or UNAVAILABLE
    sandbox: Bubblewrap | None = None
    reason: str | None = None  # why it is unavailable, in words an operator can act on

    @property
    def usable(self) -> bool:
        return self.state != UNAVAILABLE


def _first_line(text: str) -> str:
    return next((line.strip() for line in text.splitlines() if line.strip()), "no message")


def resolve(
    mode: str,
    binary: str,
    *,
    network: bool,
    bash: str | None,
    which: Callable[[str], str | None] = shutil.which,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> Verdict:
    """Decide how bash cells will be confined, by trying it once.

    ``mode`` is ``none`` (the operator chose to run cells unconfined) or ``bubblewrap``. For the
    latter the tool must exist *and work*: user namespaces are often switched off (in a container
    without the right permissions, on a hardened kernel), and finding that out on the first
    visitor's cell is too late."""
    if mode == "none":
        return Verdict(OFF)
    found = which(binary)
    if found is None:
        return Verdict(
            UNAVAILABLE,
            reason=f"{binary!r} (bubblewrap) was not found; install it, or set "
            "runner_sandbox = none to run bash cells unconfined",
        )
    if bash is None:
        return Verdict(UNAVAILABLE, reason="bash was not found")
    sandbox = Bubblewrap(found, network)
    with tempfile.TemporaryDirectory(prefix="nixstudio-probe-") as probe:
        try:
            done = run(
                sandbox.command([bash, "-c", "exit 0"], probe),
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return Verdict(UNAVAILABLE, reason=f"bubblewrap could not be started: {exc}")
    if done.returncode != 0:
        return Verdict(
            UNAVAILABLE,
            reason=f"bubblewrap does not work here: {_first_line(done.stderr)}",
        )
    return Verdict(BUBBLEWRAP, sandbox)
