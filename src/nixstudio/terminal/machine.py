"""The state of one simulated NixOS machine.

Everything a terminal session can change lives here and nowhere else: the file system, the
user's profile (and its generations), the system configuration (and its generations), nested
``nix-shell`` environments, which store paths are present, shell variables and the virtual
clock. Commands read and change a ``Machine``; nothing in it touches the real computer.
"""

from __future__ import annotations

import posixpath
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from nixstudio.terminal.models import HistoryEntry
from nixstudio.terminal.nixos_config import ConfigFacts, default_config, read_config
from nixstudio.terminal.universe import Package, Universe, fabricated_hash
from nixstudio.terminal.vfs import FsError, Node, VirtualFS, join

_EPOCH = datetime(2024, 6, 30, 9, 0, 0)
_MIB = 1024 * 1024
NIXOS_VERSION = "24.05.20240630.c7def04 (Uakari)"
NIX_VERSION = "2.18.1"


@dataclass(slots=True)
class ProfileGeneration:
    number: int
    time: str
    packages: tuple[str, ...]  # attributes, sorted


@dataclass(slots=True)
class SystemGeneration:
    number: int
    time: str
    config: str
    facts: ConfigFacts


@dataclass(slots=True)
class Frame:
    """A nested ``nix-shell`` or ``nix shell``: packages put on the PATH until ``exit``."""

    packages: tuple[Package, ...]
    interactive: bool  # nix-shell changes the prompt; nix shell does not


@dataclass
class Machine:
    user: str
    hostname: str
    universe: Universe
    max_files: int = 200
    max_file_bytes: int = 16_384
    cwd: str = field(init=False)
    last_status: int = 0
    repl: dict[str, str] | None = None
    frames: list[Frame] = field(default_factory=list)
    variables: dict[str, str] = field(default_factory=dict)
    profile: list[ProfileGeneration] = field(default_factory=list)
    profile_current: int = 0  # generation number, 0 = none yet
    system: list[SystemGeneration] = field(default_factory=list)
    system_current: int = 1  # the generation the system profile (the boot default) points to
    running: SystemGeneration = field(init=False)  # what is active now (may be a test config)
    history: deque[HistoryEntry] = field(default_factory=deque)
    store: set[str] = field(default_factory=set)
    _minutes: int = 0

    def __post_init__(self) -> None:
        # The machine's own files are not the user's to limit: seed with room to spare, seal
        # them as the machine's, then apply the configured limits to what the user makes.
        self.fs = VirtualFS(max_files=10**9, max_file_bytes=10**9)
        self.cwd = self.home
        for directory in (self.home, "/tmp", "/etc/nixos"):
            self.fs.mkdir(directory, parents=True)
        config = default_config(self.hostname)
        self.fs.write("/etc/nixos/configuration.nix", config)
        self.fs.write(
            f"{self.home}/README.txt",
            "This is a simulated NixOS terminal. Nothing here runs on a real machine.\n"
            "Try: help, nix-env -iA nixos.hello, nix-shell -p cowsay, "
            "nix path-info -r nixpkgs#hello\n",
        )
        for pid in self.universe.base_ids():
            self.fs.add_readonly(f"/nix/store/{pid}", Node("dir"))
            self.store.add(pid)
        self.fs.seal()
        self.fs.max_files, self.fs.max_file_bytes = self.max_files, self.max_file_bytes
        first = SystemGeneration(1, self.timestamp(), config, read_config(config))
        self.system.append(first)
        self.running = first
        # a fresh system already has what its own configuration lists
        listed = (self.universe.get(attr) for attr in first.facts.packages)
        self.fetch(p for p in listed if p is not None)

    # -- identity ---------------------------------------------------------------------------
    @property
    def home(self) -> str:
        return f"/home/{self.user}"

    def display_cwd(self) -> str:
        if self.cwd == self.home:
            return "~"
        if self.cwd.startswith(self.home + "/"):
            return "~" + self.cwd[len(self.home) :]
        return self.cwd

    @property
    def mode(self) -> str:
        if self.repl is not None:
            return "repl"
        return "nix-shell" if self.frames else "shell"

    def prompt(self) -> str:
        if self.repl is not None:
            return "nix-repl> "
        where = self.display_cwd()
        if any(frame.interactive for frame in self.frames):
            return f"[nix-shell:{where}]$ "
        return f"[{self.user}@{self.hostname}:{where}]$ "

    # -- time -------------------------------------------------------------------------------
    def timestamp(self) -> str:
        """The virtual clock, a minute later each time it is read: output is deterministic."""
        self._minutes += 1
        return (_EPOCH + timedelta(minutes=self._minutes)).strftime("%Y-%m-%d %H:%M:%S")

    # -- environment and PATH ---------------------------------------------------------------
    def scope(self) -> list[tuple[str, Package]]:
        """``(directory, package)`` in the order the PATH searches them."""
        found: list[tuple[str, Package]] = []
        for frame in reversed(self.frames):
            found += [(f"{self.universe.path(p)}/bin", p) for p in frame.packages]
        for attr in self.profile_packages():
            package = self.universe.get(attr)
            if package is not None:
                found.append((f"{self.home}/.nix-profile/bin", package))
        for attr in self.current_system().facts.packages:
            package = self.universe.get(attr)
            if package is not None:
                found.append(("/run/current-system/sw/bin", package))
        return found

    def environment(self) -> dict[str, str]:
        fixed = [f"{self.home}/.nix-profile/bin", "/run/current-system/sw/bin"]
        entered = dict.fromkeys(directory for directory, _ in self.scope())
        directories = [d for d in entered if d not in fixed] + fixed  # nix-shells, profile, system
        env = {
            "HOME": self.home,
            "USER": self.user,
            "LOGNAME": self.user,
            "HOSTNAME": self.hostname,
            "SHELL": "/run/current-system/sw/bin/bash",
            "LANG": "en_US.UTF-8",
            "TERM": "xterm-256color",
            "NIX_PATH": "nixpkgs=/nix/var/nix/profiles/per-user/root/channels/nixos",
            "PWD": self.cwd,
            "PATH": ":".join(directories),
            **self.variables,
        }
        if any(frame.interactive for frame in self.frames):
            env["IN_NIX_SHELL"] = "impure"
        return env

    def which(self, name: str) -> tuple[str, Package] | None:
        for directory, package in self.scope():
            if name in package.bins:
                return f"{directory}/{name}", package
        return None

    def program(self, word: str) -> tuple[Package, str] | None:
        """The simulated program a command word names: by PATH, or by a path to its file."""
        if "/" not in word:
            hit = self.which(word)
            return (hit[1], word) if hit else None
        path = join(self.cwd, word)
        try:
            _, node = self.fs.stat(path)
        except FsError:
            node = None
        if node is not None and node.exe:
            attr, _, binary = node.exe.partition(":")
            package = self.universe.get(attr)
            return (package, binary) if package else None
        name = posixpath.basename(path)
        for directory, package in self.scope():
            if path == f"{directory}/{name}" and name in package.bins:
                return package, name
        return None

    # -- the store --------------------------------------------------------------------------
    def fetch(self, packages: Iterable[Package]) -> str:
        """Make the packages and everything they need present, and describe what had to be
        fetched the way Nix does (it prints this on standard error). Empty if all was there."""
        requested = list(packages)
        missing: list[tuple[str, str, int]] = []
        seen: set[str] = set()
        for package in requested:
            for pid, path, size in self.universe.closure_paths(package):
                if pid not in self.store and pid not in seen:
                    seen.add(pid)
                    missing.append((pid, path, size))
        for pid, path, _size in missing:
            self.fs.add_readonly(path, Node("dir"))
            self.store.add(pid)
        for package in requested:
            base = self.universe.path(package)
            for binary in package.bins:
                node = Node("file", "#!/bin/sh\n# simulated\n", exe=f"{package.attr}:{binary}")
                self.fs.add_readonly(f"{base}/bin/{binary}", node)
        if not missing:
            return ""
        unpacked = sum(size for _, _, size in missing) / _MIB
        head = "this path" if len(missing) == 1 else f"these {len(missing)} paths"
        sizes = f"{unpacked * 0.25:.2f} MiB download, {unpacked:.2f} MiB unpacked"
        lines = [f"{head} will be fetched ({sizes}):"]
        lines += [f"  {path}" for _, path, _ in missing]
        lines += [
            f"copying path '{path}' from 'https://cache.nixos.org'..." for _, path, _ in missing
        ]
        return "\n".join(lines) + "\n"

    # -- the user's profile -----------------------------------------------------------------
    def profile_packages(self) -> tuple[str, ...]:
        for generation in self.profile:
            if generation.number == self.profile_current:
                return generation.packages
        return ()

    def new_profile_generation(self, attrs: Iterable[str]) -> ProfileGeneration:
        number = max((g.number for g in self.profile), default=0) + 1
        generation = ProfileGeneration(number, self.timestamp(), tuple(sorted(set(attrs))))
        self.profile.append(generation)
        self.profile_current = number
        return generation

    # -- the system -------------------------------------------------------------------------
    def current_system(self) -> SystemGeneration:
        """The configuration that is active now."""
        return self.running

    def profile_generation(self, number: int) -> SystemGeneration:
        return next(g for g in self.system if g.number == number)

    def new_system_generation(self, config: str) -> SystemGeneration:
        """Add a generation and point the system profile (the boot default) at it."""
        number = max(g.number for g in self.system) + 1
        generation = SystemGeneration(number, self.timestamp(), config, read_config(config))
        self.system.append(generation)
        self.system_current = number
        return generation

    def system_path(self, config: str) -> str:
        """The store path of the system built from ``config`` (made up, but stable)."""
        name = f"nixos-system-{self.hostname}-{NIXOS_VERSION.split(' ')[0]}"
        return f"/nix/store/{fabricated_hash(name, config)}-{name}"
