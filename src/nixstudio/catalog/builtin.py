"""The curated entries that ship with Nix Studio, and the source that serves them.

Rules the content follows (the service enforces most of them when it loads a source):

* every cell is self-contained, because cells of a notebook do not share bindings;
* an entry that is ``PURE`` never mentions ``<nixpkgs>``, so it runs even where Nix may not
  read files outside its own search path; an entry that needs nixpkgs says so;
* ``expected`` is given only where the output is the same on every machine (no store hashes),
  and only for evaluations: a derivation's ``.drv`` path depends on the whole recipe, so cells
  that instantiate one carry no expected output.
"""

from __future__ import annotations

import textwrap
from collections.abc import Sequence

from nixstudio.catalog.models import Entry, EntryCell, Level, Needs
from nixstudio.notebooks import CellType
from nixstudio.runner import EvalMode


def _text(source: str) -> str:
    return textwrap.dedent(source).strip("\n")


def md(source: str) -> EntryCell:
    return EntryCell(CellType.MARKDOWN, _text(source))


def evaluate(source: str, expected: str | None = None) -> EntryCell:
    """A Nix cell that prints a value (``nix-instantiate --eval --strict``)."""
    return EntryCell(CellType.NIX, _text(source), EvalMode.EVAL, expected=expected)


def instantiate(source: str) -> EntryCell:
    """A Nix cell that must evaluate to a derivation; the output is its ``.drv`` path."""
    return EntryCell(CellType.NIX, _text(source), EvalMode.INSTANTIATE)


_FIRST = Entry(
    id="first-derivation",
    title="The smallest derivation",
    summary="Write a build recipe by hand and see where Nix puts it.",
    level=Level.BEGINNER,
    needs=Needs.PURE,
    tags=("derivation", "basics"),
    cells=(
        md(
            """
            # The smallest derivation

            A **derivation** is a build recipe: a program to run (the *builder*), its arguments
            and the system it runs on. Evaluating one runs nothing. Nix writes the recipe, a
            `.drv` file, into the store and tells you where it is.

            Three attributes are required: `name`, `system` and `builder`.
            """
        ),
        instantiate(
            """
            derivation {
              name = "hello-text";
              system = builtins.currentSystem;
              builder = "/bin/sh";
              args = [ "-c" "echo hello > $out" ];
            }
            """
        ),
        md(
            """
            The output is the path of the `.drv` file. Change anything in the recipe, even one
            letter of the name, and the path changes: a store path is a hash of the recipe.
            """
        ),
        evaluate(
            """
            let
              drv = derivation {
                name = "hello-text";
                system = builtins.currentSystem;
                builder = "/bin/sh";
                args = [ "-c" "echo hello > $out" ];
              };
            in
            drv.name
            """,
            '"hello-text"\n',
        ),
    ),
    related=("derivation-value", "build-dependencies"),
)

_VALUE = Entry(
    id="derivation-value",
    title="What a derivation value contains",
    summary="A derivation is an ordinary attribute set with a few extra attributes.",
    level=Level.BEGINNER,
    needs=Needs.PURE,
    tags=("derivation", "basics", "builtins"),
    cells=(
        md(
            """
            # A derivation is a value

            `derivation { ... }` returns an attribute set: everything you passed in, plus
            `type`, `outputName`, `drvPath`, `outPath` and a few more. Nix is lazy, so reading
            `type` or `outputName` does not need the recipe to be written anywhere.
            """
        ),
        evaluate(
            """
            let
              drv = derivation {
                name = "hello-text";
                system = builtins.currentSystem;
                builder = "/bin/sh";
                args = [ "-c" "echo hello > $out" ];
              };
            in
            {
              type = drv.type;
              output = drv.outputName;
              hasOutPath = builtins.hasAttr "outPath" drv;
            }
            """,
            '{ hasOutPath = true; output = "out"; type = "derivation"; }\n',
        ),
    ),
    related=("first-derivation", "multiple-outputs"),
)

_VERSIONS = Entry(
    id="names-and-versions",
    title="Names and versions",
    summary="How Nix splits a package name and decides which version is newer.",
    level=Level.BEGINNER,
    needs=Needs.PURE,
    tags=("versions", "builtins", "diff"),
    cells=(
        md(
            """
            # Names and versions

            A store path ends in `<name>-<version>`. Nix finds the version at the first dash that
            is followed by a digit, and compares versions piece by piece, comparing numbers as
            numbers. The closure and diff views use exactly these rules to say "upgraded" or
            "downgraded".
            """
        ),
        evaluate(
            'builtins.parseDrvName "hello-2.12.1"', '{ name = "hello"; version = "2.12.1"; }\n'
        ),
        evaluate('builtins.compareVersions "2.38-27" "2.39-5"', "-1\n"),
        evaluate('builtins.compareVersions "1.9" "1.10"', "-1\n"),
        evaluate('builtins.compareVersions "1.0pre" "1.0"', "-1\n"),
    ),
    related=("hashing",),
)

_HASHING = Entry(
    id="hashing",
    title="Hashes",
    summary="The hash function behind store paths, one call away.",
    level=Level.BEGINNER,
    needs=Needs.PURE,
    tags=("hashes", "builtins"),
    cells=(
        md(
            """
            # Hashes

            The 32 characters at the start of a store path are a hash. `builtins.hashString`
            gives you the same kind of function for any text, in hexadecimal.
            """
        ),
        evaluate(
            'builtins.hashString "sha256" "hello"',
            '"2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824"\n',
        ),
        evaluate('builtins.hashString "md5" ""', '"d41d8cd98f00b204e9800998ecf8427e"\n'),
    ),
    related=("names-and-versions", "fixed-output"),
)

_DEPENDENCIES = Entry(
    id="build-dependencies",
    title="Dependencies come from interpolation",
    summary="Mention one derivation inside another and Nix records a dependency.",
    level=Level.INTERMEDIATE,
    needs=Needs.PURE,
    tags=("derivation", "dependencies"),
    cells=(
        md(
            """
            # Dependencies by interpolation

            When `"${a}"` puts the output path of `a` into a string, Nix remembers where the
            text came from (its *string context*). A derivation whose arguments carry that text
            depends on `a`, so `a` is built first.
            """
        ),
        instantiate(
            """
            let
              a = derivation {
                name = "a";
                system = builtins.currentSystem;
                builder = "/bin/sh";
                args = [ "-c" "echo a > $out" ];
              };
            in
            derivation {
              name = "b";
              system = builtins.currentSystem;
              builder = "/bin/sh";
              args = [ "-c" "cat ${a} > $out" ];
            }
            """
        ),
        md("The context of the interpolated text names exactly one derivation:"),
        evaluate(
            """
            let
              a = derivation {
                name = "a";
                system = builtins.currentSystem;
                builder = "/bin/sh";
                args = [ "-c" "echo a > $out" ];
              };
            in
            builtins.length (builtins.attrNames (builtins.getContext "${a}"))
            """,
            "1\n",
        ),
    ),
    related=("first-derivation", "multiple-outputs"),
)

_OUTPUTS = Entry(
    id="multiple-outputs",
    title="Several outputs",
    summary="One recipe, several store paths: a binary and its documentation.",
    level=Level.INTERMEDIATE,
    needs=Needs.PURE,
    tags=("derivation", "outputs"),
    cells=(
        md(
            """
            # Several outputs

            `outputs = [ "out" "doc" ]` makes the builder receive one environment variable per
            output (`$out`, `$doc`). Each becomes its own store path, so a package can ship its
            manual without forcing everyone who uses it to download the manual.
            """
        ),
        instantiate(
            """
            derivation {
              name = "split";
              system = builtins.currentSystem;
              builder = "/bin/sh";
              outputs = [ "out" "doc" ];
              args = [ "-c" "echo bin > $out; echo manual > $doc" ];
            }
            """
        ),
        evaluate(
            """
            let
              drv = derivation {
                name = "split";
                system = builtins.currentSystem;
                builder = "/bin/sh";
                outputs = [ "out" "doc" ];
                args = [ "-c" "echo bin > $out; echo manual > $doc" ];
              };
            in
            builtins.length drv.outputs
            """,
            "2\n",
        ),
    ),
    related=("derivation-value", "build-dependencies"),
)

_FIXED = Entry(
    id="fixed-output",
    title="Fixed-output derivations",
    summary="Declare the hash of the result up front, as downloads do.",
    level=Level.INTERMEDIATE,
    needs=Needs.PURE,
    tags=("derivation", "hashes", "fixed-output"),
    cells=(
        md(
            """
            # Fixed-output derivations

            Fetching a file from the network is not reproducible by itself, so Nix lets a
            derivation promise the hash of what it produces. The store path then depends on that
            promise, not on the recipe. This one promises the SHA-256 of an empty file, which is
            what `: > $out` writes.
            """
        ),
        instantiate(
            """
            derivation {
              name = "empty-file";
              system = builtins.currentSystem;
              builder = "/bin/sh";
              args = [ "-c" ": > $out" ];
              outputHashMode = "flat";
              outputHashAlgo = "sha256";
              outputHash = "sha256-47DEQpj8HBSa+/TImW+5JCeuQeRkm5NMpJWZG3hSuFU=";
            }
            """
        ),
    ),
    related=("hashing",),
)

_DIFFER = Entry(
    id="why-builds-differ",
    title="Why do two builds differ?",
    summary="A changed compiler flag gives a different recipe, and a different store path.",
    level=Level.INTERMEDIATE,
    needs=Needs.PURE,
    tags=("derivation", "diff"),
    cells=(
        md(
            """
            # Why do two builds differ?

            Every attribute of a derivation that is not special becomes an environment variable
            of the builder. Add a flag to `CFLAGS` and you have a different recipe. Run both
            cells and compare the two paths, then open the diff view to see *what* changed.
            """
        ),
        instantiate(
            """
            derivation {
              name = "app";
              system = builtins.currentSystem;
              builder = "/bin/sh";
              args = [ "-c" "echo app > $out" ];
              CFLAGS = "-O2";
            }
            """
        ),
        instantiate(
            """
            derivation {
              name = "app";
              system = builtins.currentSystem;
              builder = "/bin/sh";
              args = [ "-c" "echo app > $out" ];
              CFLAGS = "-O2 -fstack-protector-strong";
            }
            """
        ),
    ),
    diff=("sample:hello", "sample:hello-patched"),
    related=("first-derivation", "override-attrs"),
)

_MINI = Entry(
    id="mini-mkderivation",
    title="Write your own mkDerivation",
    summary="A function that wraps `derivation`, the way stdenv does at larger scale.",
    level=Level.ADVANCED,
    needs=Needs.PURE,
    tags=("derivation", "functions"),
    cells=(
        md(
            """
            # Your own mkDerivation

            `stdenv.mkDerivation` is a function that fills in the boring attributes of
            `derivation` (the system, the builder, a build script) from the interesting ones. The
            same idea in a few lines: callers give a `name` and a `buildCommand`, the helper adds
            the rest.
            """
        ),
        instantiate(
            """
            let
              mkDerivation =
                { name, buildCommand, ... }@attrs:
                derivation (
                  {
                    system = builtins.currentSystem;
                    builder = "/bin/sh";
                    args = [ "-c" buildCommand ];
                  }
                  // removeAttrs attrs [ "buildCommand" ]
                );
            in
            mkDerivation {
              name = "mini-hello";
              buildCommand = "echo hello > $out";
            }
            """
        ),
    ),
    related=("stdenv-mkderivation", "first-derivation"),
)

_RUN_COMMAND = Entry(
    id="run-command",
    title="runCommand: a derivation from a script",
    summary="The quickest way to turn a shell snippet into a store path with nixpkgs.",
    level=Level.BEGINNER,
    needs=Needs.NIXPKGS,
    tags=("derivation", "nixpkgs"),
    cells=(
        md(
            """
            # runCommand

            `pkgs.runCommand name attrs script` is `derivation` with the builder, the system and
            a standard environment already chosen. It needs `<nixpkgs>` on the Nix search path.
            """
        ),
        instantiate(
            """
            let
              pkgs = import <nixpkgs> { };
            in
            pkgs.runCommand "hello-file" { } ''
              echo hello > $out
            ''
            """
        ),
    ),
    related=("mini-mkderivation", "stdenv-mkderivation"),
)

_STDENV = Entry(
    id="stdenv-mkderivation",
    title="stdenv.mkDerivation",
    summary="The standard way to package software, reduced to an install phase.",
    level=Level.INTERMEDIATE,
    needs=Needs.NIXPKGS,
    tags=("derivation", "nixpkgs", "stdenv"),
    cells=(
        md(
            """
            # stdenv.mkDerivation

            Packages in nixpkgs are `stdenv.mkDerivation` calls. The standard environment runs
            named *phases* in order (unpack, patch, configure, build, install...). Here nothing
            needs unpacking or building, so only the install phase is written.
            """
        ),
        instantiate(
            """
            let
              pkgs = import <nixpkgs> { };
            in
            pkgs.stdenv.mkDerivation {
              pname = "hello-script";
              version = "0.1.0";
              dontUnpack = true;
              installPhase = ''
                mkdir -p $out/bin
                echo 'echo hello from stdenv' > $out/bin/hello-script
                chmod +x $out/bin/hello-script
              '';
            }
            """
        ),
    ),
    related=("mini-mkderivation", "dev-shell"),
)

_SHELL = Entry(
    id="dev-shell",
    title="A development shell",
    summary="Describe the tools a project needs; `nix-shell` puts them on your PATH.",
    level=Level.INTERMEDIATE,
    needs=Needs.NIXPKGS,
    tags=("shell", "nixpkgs"),
    cells=(
        md(
            """
            # A development shell

            `mkShell` makes a derivation whose only job is to describe an environment. Entering
            it with `nix-shell` puts `hello` and `cowsay` on your PATH without installing them.
            Try it in the terminal: `nix-shell -p hello cowsay`.
            """
        ),
        instantiate(
            """
            let
              pkgs = import <nixpkgs> { };
            in
            pkgs.mkShell {
              packages = [
                pkgs.hello
                pkgs.cowsay
              ];
            }
            """
        ),
    ),
    related=("stdenv-mkderivation",),
)

_OVERRIDE = Entry(
    id="override-attrs",
    title="Change a package with overrideAttrs",
    summary="Rebuild hello with another configure flag, then compare it with the original.",
    level=Level.ADVANCED,
    needs=Needs.NIXPKGS,
    tags=("nixpkgs", "overrides", "closure", "diff"),
    cells=(
        md(
            """
            # overrideAttrs

            `overrideAttrs` rebuilds a package with some attributes changed. Everything that
            depends on a changed package is rebuilt too, which is why one flag can touch many
            store paths. The closure view shows what `hello` needs; the diff view shows what
            changes when it is built differently.
            """
        ),
        instantiate(
            """
            let
              pkgs = import <nixpkgs> { };
            in
            pkgs.hello.overrideAttrs (old: {
              configureFlags = (old.configureFlags or [ ]) ++ [ "--enable-hardening" ];
            })
            """
        ),
    ),
    closure="sample:hello",
    diff=("sample:hello", "sample:hello-patched"),
    related=("why-builds-differ", "stdenv-mkderivation"),
)

ENTRIES: tuple[Entry, ...] = (
    _FIRST,
    _VALUE,
    _VERSIONS,
    _HASHING,
    _DEPENDENCIES,
    _OUTPUTS,
    _FIXED,
    _DIFFER,
    _MINI,
    _RUN_COMMAND,
    _STDENV,
    _SHELL,
    _OVERRIDE,
)


class BuiltinSource:
    """Implements ``CatalogSource`` with the entries above."""

    name = "builtin"

    def __init__(self, entries: Sequence[Entry] = ENTRIES) -> None:
        self._entries = tuple(entries)

    def entries(self) -> Sequence[Entry]:
        return self._entries
