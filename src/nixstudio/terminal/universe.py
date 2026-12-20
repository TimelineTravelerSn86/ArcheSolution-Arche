"""The simulated nixpkgs: a small set of packages, their store paths and closures.

Packages that appear in the closure samples (hello, python3 and the libraries beneath them) use
those samples, so ``nix path-info -r nixpkgs#hello`` here lists exactly the paths the closure
view shows for ``sample:hello``. The others get a believable closure of their own (themselves
plus the C library). Versions, sizes and descriptions are illustrative, not a snapshot of nixpkgs.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import re
import textwrap
from dataclasses import dataclass
from functools import cache

from arche.core.nixhash import compress_hash, nix_base32
from nixstudio.closure import Analysis, Closure, analyze, parse_path_info, sample_json
from nixstudio.terminal.models import Outcome

SYSTEM = "x86_64-linux"
_STORE_ID = re.compile(r"/nix/store/([^/]+)")


@dataclass(frozen=True, slots=True)
class Package:
    attr: str
    version: str
    description: str
    bins: tuple[str, ...] = ()
    size: int = 150_000  # own NAR size, for packages without a sample
    sample: str | None = None  # a closure sample this package is part of ...
    member: str | None = None  # ... and its name there

    @property
    def name(self) -> str:
        return f"{self.attr}-{self.version}"

    @property
    def main(self) -> str | None:
        return self.bins[0] if self.bins else None


def _lib(attr: str, version: str, description: str, sample: str = "python") -> Package:
    return Package(attr, version, description, sample=sample, member=f"{attr}-{version}")


PACKAGES: tuple[Package, ...] = (
    Package(
        "hello",
        "2.12.1",
        "A program that produces a familiar, friendly greeting",
        ("hello",),
        sample="hello",
        member="hello-2.12.1",
    ),
    Package(
        "python3",
        "3.12.1",
        "A high-level dynamically-typed programming language",
        ("python3", "python"),
        sample="python",
        member="python3-3.12.1",
    ),
    Package(
        "bash",
        "5.2p15",
        "GNU Bourne-Again Shell, the de facto standard shell on Linux",
        ("bash",),
        sample="python",
        member="bash-5.2p15",
    ),
    _lib("glibc", "2.38-27", "The GNU C Library", sample="hello"),
    _lib("zlib", "1.3", "Lossless data-compression library"),
    _lib("openssl", "3.0.12", "A cryptographic library that implements the SSL and TLS protocols"),
    _lib("ncurses", "6.4", "Free software emulation of curses in SVR4 and more"),
    _lib("readline", "8.2p1", "Library for interactive line editing"),
    _lib(
        "sqlite", "3.43.2", "A self-contained, serverless, zero-configuration SQL database engine"
    ),
    _lib("xz", "5.4.4", "A general-purpose data compression software, successor of LZMA"),
    _lib("bzip2", "1.0.8", "High-quality data compression program"),
    _lib("expat", "2.5.0", "A stream-oriented XML parser library written in C"),
    _lib("libffi", "3.4.4", "A foreign function call interface library"),
    _lib("libidn2", "2.3.4", "Free software implementation of IDNA2008", sample="hello"),
    _lib("libunistring", "1.1", "Unicode string library", sample="hello"),
    Package(
        "cowsay",
        "3.7.0",
        "A program which generates ASCII pictures of a cow with a message",
        ("cowsay",),
        61_000,
    ),
    Package("git", "2.45.2", "Distributed version control system", ("git",), 9_400_000),
    Package(
        "nodejs",
        "20.15.0",
        "Event-driven I/O framework for the V8 JavaScript engine",
        ("node", "npm", "npx"),
        52_000_000,
    ),
    Package(
        "ripgrep",
        "14.1.0",
        "Utility that combines the usability of The Silver Searcher with the raw speed of grep",
        ("rg",),
        5_100_000,
    ),
    Package(
        "jq", "1.7.1", "A lightweight and flexible command-line JSON processor", ("jq",), 1_100_000
    ),
    Package(
        "curl",
        "8.8.0",
        "A command line tool for transferring files with URL syntax",
        ("curl",),
        1_800_000,
    ),
    Package(
        "wget",
        "1.24.5",
        "Tool for retrieving files using HTTP, HTTPS, and FTP",
        ("wget",),
        1_900_000,
    ),
    Package("htop", "3.3.0", "An interactive process viewer", ("htop",), 380_000),
    Package("vim", "9.1.0", "The most popular clone of the VI editor", ("vim", "vi"), 33_000_000),
    Package("tmux", "3.4", "Terminal multiplexer", ("tmux",), 1_100_000),
    Package(
        "tree", "2.1.1", "Command to produce a depth indented directory listing", ("tree",), 110_000
    ),
    Package(
        "bat",
        "0.24.0",
        "A cat(1) clone with syntax highlighting and Git integration",
        ("bat",),
        4_800_000,
    ),
    Package(
        "fd", "10.1.0", "A simple, fast and user-friendly alternative to find", ("fd",), 2_500_000
    ),
    Package(
        "gcc",
        "13.2.0",
        "GNU Compiler Collection, version 13.2.0",
        ("gcc", "g++", "cc", "c++"),
        190_000_000,
    ),
    Package(
        "gnumake",
        "4.4.1",
        "A tool to control the generation of non-source files from sources",
        ("make",),
        1_500_000,
    ),
)


def fabricated_hash(*parts: str) -> str:
    """A store-path hash made up from ``parts`` (stable, in Nix's alphabet and length)."""
    material = "\0".join(parts).encode()
    return nix_base32(compress_hash(hashlib.sha256(material).digest(), 20))


class Universe:
    """Look up, search and run the simulated packages."""

    def __init__(self, packages: tuple[Package, ...] = PACKAGES) -> None:
        self.packages = packages
        self._by_attr = {package.attr: package for package in packages}
        self._by_bin: dict[str, Package] = {}
        for package in packages:
            for binary in package.bins:
                self._by_bin.setdefault(binary, package)
        self._closures: dict[str, Analysis] = {}

    # -- finding ---------------------------------------------------------------------------
    def get(self, attr: str) -> Package | None:
        return self._by_attr.get(attr)

    def find(self, selector: str) -> Package | None:
        """By attribute (``hello``) or by name (``hello-2.12.1``)."""
        found = self._by_attr.get(selector)
        if found is not None:
            return found
        return next((p for p in self.packages if p.name == selector), None)

    def by_bin(self, binary: str) -> Package | None:
        return self._by_bin.get(binary)

    def by_path(self, path: str) -> Package | None:
        """The package whose store path is ``path`` or contains it (``/nix/store/<id>/bin/x``)."""
        found = _STORE_ID.match(path)
        if found is None:
            return None
        return next((p for p in self.packages if self.path(p).rsplit("/", 1)[-1] == found[1]), None)

    def match(self, pattern: str) -> list[Package]:
        """Packages whose attribute or name matches a shell-style pattern (``py*``)."""
        return [
            p
            for p in self.packages
            if fnmatch.fnmatchcase(p.attr, pattern) or fnmatch.fnmatchcase(p.name, pattern)
        ]

    def search(self, terms: list[str]) -> list[Package]:
        """Packages in whose attribute or description every term appears (case-insensitive)."""
        wanted = [t.casefold() for t in terms]
        return [
            p
            for p in self.packages
            if all(t in f"{p.attr} {p.description}".casefold() for t in wanted)
        ]

    # -- store paths and closures ----------------------------------------------------------
    def closure(self, package: Package) -> Analysis:
        found = self._closures.get(package.attr)
        if found is None:
            found = self._closures[package.attr] = _analysis(package)
        return found

    def path(self, package: Package) -> str:
        analysis = self.closure(package)
        return analysis.closure.packages[analysis.roots[0]].path

    def closure_paths(self, package: Package) -> list[tuple[str, str, int]]:
        """``(id, path, own size)`` of everything the package needs, itself first."""
        analysis = self.closure(package)
        packages = analysis.closure.packages
        return [
            (pid, packages[pid].path, packages[pid].size)
            for layer in analysis.layers
            for pid in layer
        ]

    def base_ids(self) -> tuple[str, ...]:
        """Store paths a fresh machine already has: the C library and what it needs (none
        at all when a custom package set has no C library)."""
        glibc = self.get("glibc")
        if glibc is None:
            return ()
        return tuple(pid for pid, _path, _size in self.closure_paths(glibc))

    # -- running ---------------------------------------------------------------------------
    def run(self, package: Package, binary: str, args: list[str]) -> Outcome:
        """What running one of the package's programs prints. Only a few really do something;
        the rest answer ``--version`` and otherwise say they are simulated."""
        if binary == "hello":
            return _hello(package, args)
        if binary == "cowsay":
            return Outcome.out(_cowsay(" ".join(args)) if args else "")
        if args[:1] in (["--version"], ["-V"], ["version"]):
            return Outcome.out(f"{binary} ({package.attr}) {package.version}\n")
        return Outcome.out(
            f"simulation: {binary} ({package.name}) is installed, but this terminal does not "
            "run it for real\n"
        )


@cache
def _sample_closure(sample: str) -> Closure:
    return parse_path_info(sample_json(sample))


def _analysis(package: Package) -> Analysis:
    if package.sample is not None and package.member is not None:
        closure = _sample_closure(package.sample)
        root = next(pid for pid, item in closure.packages.items() if item.name == package.member)
        return analyze(closure, root=root)
    base = json.loads(sample_json("hello"))
    glibc = next(path for path in base if path.endswith("-glibc-2.38-27"))
    own = f"/nix/store/{fabricated_hash(package.name, str(package.size), glibc)}-{package.name}"
    document = {
        glibc: base[glibc],
        **{p: v for p, v in base.items() if not p.endswith("-hello-2.12.1") and p != glibc},
        own: {"narSize": package.size, "references": [glibc], "deriver": own + ".drv"},
    }
    closure = parse_path_info(document)
    root = next(pid for pid in closure.packages if pid.endswith(f"-{package.name}"))
    return analyze(closure, root=root)


def _hello(package: Package, args: list[str]) -> Outcome:
    if args[:1] in (["--version"],):
        return Outcome.out(f"hello (GNU Hello) {package.version}\n")
    if args[:1] in (["-g"], ["--greeting"]) and len(args) > 1:
        return Outcome.out(args[1] + "\n")
    if args:
        return Outcome.fail(
            f"hello: unrecognized option '{args[0]}'\nTry 'hello --help' for more information.", 1
        )
    return Outcome.out("Hello, world!\n")


_COW = """\
        \\   ^__^
         \\  (oo)\\_______
            (__)\\       )\\/\\
                ||----w |
                ||     ||
"""


def _cowsay(message: str) -> str:
    lines = textwrap.wrap(message, 40) or [""]
    width = max(len(line) for line in lines)
    if len(lines) == 1:
        body = [f"< {lines[0]} >"]
    else:
        body = []
        for number, line in enumerate(lines):
            last = number == len(lines) - 1
            left, right = ("/", "\\") if number == 0 else ("\\", "/") if last else ("|", "|")
            body.append(f"{left} {line.ljust(width)} {right}")
    top, bottom = " " + "_" * (width + 2), " " + "-" * (width + 2)
    return top + "\n" + "\n".join(body) + "\n" + bottom + "\n" + _COW
