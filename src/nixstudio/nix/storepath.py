"""Store paths: what they look like, how to take them apart, how to name them for people.

A store path is ``<store dir>/<hash>-<name>``: a 32-character hash in Nix's base-32 alphabet
(no ``e``, ``o``, ``t`` or ``u``), a dash, and a name of letters, digits and ``+-._?=``. The
name usually ends in a version (``glibc-2.38-27``); a derivation's ends in ``.drv``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

STORE_DIR = "/nix/store"
_ALPHABET = "0123456789abcdfghijklmnpqrsvwxyz"
BASE_NAME = re.compile(rf"([{_ALPHABET}]{{32}})-([A-Za-z0-9+\-._?=]+)")


@dataclass(frozen=True, slots=True)
class StorePath:
    store_dir: str
    hash: str
    name: str

    @property
    def base(self) -> str:
        """``<hash>-<name>``: what identifies the path inside its store."""
        return f"{self.hash}-{self.name}"

    @property
    def path(self) -> str:
        return f"{self.store_dir}/{self.base}"

    @property
    def is_derivation(self) -> bool:
        return self.name.endswith(".drv")

    @property
    def package(self) -> tuple[str, str]:
        """``(pname, version)`` of the name, without a trailing ``.drv``."""
        name = self.name[:-4] if self.is_derivation else self.name
        return parse_name(name)


def parse_store_path(text: object, default_store_dir: str = STORE_DIR) -> StorePath | None:
    """A store path, or just its ``<hash>-<name>`` base name. ``None`` for anything else.

    Nothing after the name is allowed: ``/nix/store/<hash>-hello/bin/hello`` is a file in a
    store path, not a store path."""
    if not isinstance(text, str):
        return None
    store_dir, _, base = text.rpartition("/")
    match = BASE_NAME.fullmatch(base)
    if match is None:
        return None
    return StorePath(store_dir or default_store_dir, match.group(1), match.group(2))


def inside_store(text: str, store_dir: str = STORE_DIR) -> StorePath | None:
    """The store path that ``text`` is, or is a file inside of (``/nix/store/<h>-x/bin/y``)."""
    prefix = store_dir.rstrip("/") + "/"
    if not text.startswith(prefix):
        return None
    first = text[len(prefix) :].split("/", 1)[0]
    return parse_store_path(f"{store_dir}/{first}", store_dir)


def parse_name(name: str) -> tuple[str, str]:
    """Split ``name`` into ``(pname, version)`` the way Nix does: the version starts at the
    first dash that is followed by a digit. ``python3.12-numpy-1.26.4`` -> ``python3.12-numpy``
    and ``1.26.4``; ``source`` has no version."""
    for index, char in enumerate(name):
        if char == "-" and index + 1 < len(name) and name[index + 1].isdigit():
            return name[:index], name[index + 1 :]
    return name, ""


def _components(version: str) -> list[str]:
    """Nix's ``splitVersion``: pieces between ``.`` and ``-``, and between digits and letters."""
    pieces: list[str] = []
    current = ""
    for char in version:
        if char in ".-":
            if current:
                pieces.append(current)
            current = ""
        elif current and char.isdigit() != current[-1].isdigit():
            pieces.append(current)
            current = char
        else:
            current += char
    if current:
        pieces.append(current)
    return pieces


def _component_less(first: str, second: str) -> bool:
    if first[:1].isdigit() and second[:1].isdigit():
        return int(first) < int(second)
    if first == "" and second[:1].isdigit():
        return True  # 1.0 < 1.0.1
    if first[:1].isdigit() and second == "":
        return False
    if first == "pre" and second != "pre":
        return True  # a pre-release is older than anything
    if second == "pre":
        return False
    if first[:1].isdigit():
        return False  # a number beats a word: 1.0 > 1.0rc
    if second[:1].isdigit():
        return True
    return first < second


def compare_versions(a: str, b: str) -> int:
    """-1, 0 or 1 like Nix's ``builtins.compareVersions``: ``2.38-27`` < ``2.39-5``,
    ``1.0`` < ``1.0.1``, ``1.0pre`` < ``1.0``."""
    left, right = _components(a), _components(b)
    for index in range(max(len(left), len(right))):
        x = left[index] if index < len(left) else ""
        y = right[index] if index < len(right) else ""
        if _component_less(x, y):
            return -1
        if _component_less(y, x):
            return 1
    return 0


def human_size(size: float) -> str:
    """``29.1 MiB``. Binary units, one decimal, none for plain bytes."""
    value = float(size)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(value) < 1024 or unit == "TiB":
            return f"{int(value)} B" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    raise AssertionError("unreachable")  # pragma: no cover
