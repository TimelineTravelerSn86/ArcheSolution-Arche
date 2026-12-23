"""Resource caps for one cell, applied by a tiny launcher just before the program starts.

Why a launcher and not ``preexec_fn``: the server is multi-threaded, and Python's own documentation
warns that running Python code between ``fork`` and ``exec`` can deadlock when another thread
happens to hold a lock at that moment. The launcher is a fresh interpreter that sets the limits
and then replaces itself with the real program (``execv``), so the process id, the process group
and the pipes are exactly the ones the runner already supervises. It costs a few milliseconds.
One thing it must undo: Python ignores ``SIGPIPE`` and ``SIGXFSZ`` for itself, and an ignored
signal stays ignored across ``exec``. Left alone, ``yes | head`` in a bash cell would fail with
"Broken pipe" errors and the file-size cap would turn into a write error instead of a stop.

What is capped (POSIX resource limits, so Linux; elsewhere nothing is wrapped and the caps are
not enforced, which the runner says when it starts):

* **address space** (``RLIMIT_AS``): a cell that allocates past it fails in its own process with
  an ordinary out-of-memory error, instead of taking the server's memory with it. It limits
  *virtual* memory, which is why the default is generous;
* **CPU time** (``RLIMIT_CPU``): the soft limit sends ``SIGXCPU``, one second later the hard limit
  sends ``SIGKILL``. Unlike the wall-clock timeout this also bounds a program that burns several
  cores at once;
* **the size of any one file** it writes (``RLIMIT_FSIZE``), so a cell cannot fill the disk;
* **core dumps** are always off: a crashed cell must not leave its memory on disk.

A limit is only ever lowered, never raised above what the server itself is allowed, and one that
cannot be applied stops the cell (exit status 125) instead of letting it run uncapped.
"""

from __future__ import annotations

import json
import signal
import sys
from collections.abc import Sequence
from dataclasses import dataclass

from nixstudio.runner.models import Limits

#: Whether this platform can enforce the caps at all.
SUPPORTED = sys.platform.startswith("linux")

#: The signals that mean "a cap stopped this cell" (as opposed to the wall-clock timeout).
CAP_SIGNALS: frozenset[int] = (
    frozenset({signal.SIGXCPU, signal.SIGXFSZ}) if SUPPORTED else frozenset()
)

#: Exit status of the launcher when it could not apply a limit (the cell never started).
LAUNCH_FAILED = 125

_MIB = 1024 * 1024

# Kept as a string because it is run by a *new* interpreter (``python -I -S -c``), which must
# not import anything of ours: just the standard library.
_LAUNCHER = """\
import json, os, resource, signal, sys
limits, argv = json.loads(sys.argv[1]), sys.argv[2:]
for ignored in (signal.SIGPIPE, signal.SIGXFSZ):
    signal.signal(ignored, signal.SIG_DFL)
try:
    for name, soft, hard in limits:
        kind = getattr(resource, name)
        ceiling = resource.getrlimit(kind)[1]
        if ceiling != resource.RLIM_INFINITY:
            soft, hard = min(soft, ceiling), min(hard, ceiling)
        resource.setrlimit(kind, (soft, hard))
except (AttributeError, OSError, ValueError) as exc:
    sys.stderr.write("nixstudio: cannot apply the resource limits (%s); not started\\n" % exc)
    sys.exit(125)
os.execv(argv[0], argv)
"""


@dataclass(frozen=True, slots=True)
class Caps:
    """The caps for one cell. 0 means no cap of that kind."""

    memory_bytes: int = 0
    cpu_seconds: int = 0
    file_bytes: int = 0

    @classmethod
    def of(cls, limits: Limits) -> Caps:
        return cls(limits.max_memory_bytes, limits.max_cpu_seconds, limits.max_file_bytes)

    def rlimits(self) -> list[tuple[str, int, int]]:
        """``(RLIMIT_NAME, soft, hard)`` for each cap that is on. Core dumps are always off."""
        found = [("RLIMIT_CORE", 0, 0)]
        if self.memory_bytes > 0:
            found.append(("RLIMIT_AS", self.memory_bytes, self.memory_bytes))
        if self.cpu_seconds > 0:
            found.append(("RLIMIT_CPU", self.cpu_seconds, self.cpu_seconds + 1))
        if self.file_bytes > 0:
            found.append(("RLIMIT_FSIZE", self.file_bytes, self.file_bytes))
        return found


def wrap(argv: Sequence[str], caps: Caps) -> list[str]:
    """``argv``, started through the launcher so that ``caps`` apply to it. Where caps cannot be
    enforced, ``argv`` unchanged."""
    if not SUPPORTED:
        return list(argv)
    return [sys.executable, "-I", "-S", "-c", _LAUNCHER, json.dumps(caps.rlimits()), *argv]


def adjust_environment(environ: dict[str, str], caps: Caps) -> None:
    """Changes to the cell's environment that a cap needs. glibc gives every thread its own
    memory arena and reserves 64 MiB of address space for each, which a program with many
    threads would count against its address-space cap long before it used the memory."""
    if SUPPORTED and caps.memory_bytes > 0:
        environ.setdefault("MALLOC_ARENA_MAX", "2")


def cap_signal(returncode: int | None, *, sandboxed: bool = False) -> int | None:
    """The cap signal (``SIGXCPU``, ``SIGXFSZ``) that ended a process, if one did. A process
    killed by a signal has a negative status; inside a sandbox the sandbox itself is the process
    we started, and it reports its child's death as 128 plus the signal."""
    if returncode is None or not SUPPORTED:
        return None
    number = -returncode if returncode < 0 else (returncode - 128 if sandboxed else 0)
    return number if number in CAP_SIGNALS else None


def explain(returncode: int | None, caps: Caps, *, sandboxed: bool = False) -> str:
    """A line for the end of stderr when a cap (not the timeout) is why the cell stopped.

    Only the two signals say so unambiguously. Running out of memory shows up as the program's
    own out-of-memory error, which is left as it is."""
    number = cap_signal(returncode, sandboxed=sandboxed)
    if number is None:
        return ""
    if number == signal.SIGXCPU:
        return (
            f"nixstudio: stopped, the cell used more than {caps.cpu_seconds} s of CPU time "
            "(setting runner_cpu_factor)\n"
        )
    if number == signal.SIGXFSZ:
        return (
            f"nixstudio: stopped, the cell tried to write a file larger than "
            f"{caps.file_bytes // _MIB} MiB (setting runner_file_limit_mb)\n"
        )
    return ""
