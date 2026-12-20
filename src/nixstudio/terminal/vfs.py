"""A small in-memory file system for one simulated machine.

Paths are POSIX, absolute inside this class (callers join with the current directory first).
Nodes are files, directories and symbolic links. Store paths under ``/nix/store`` are read-only.
Everything a user may create is bounded (``max_files``, ``max_file_bytes``), so a session cannot
grow without limit.
"""

from __future__ import annotations

import posixpath
from dataclasses import dataclass

_MAX_LINK_HOPS = 16


class FsError(Exception):
    """A file-system failure. ``str(error)`` is the phrase a real tool would print."""


@dataclass(slots=True)
class Node:
    kind: str  # "file", "dir" or "link"
    content: str = ""
    target: str = ""
    readonly: bool = False
    exe: str = ""  # "<attr>:<bin>": running this file runs that simulated program
    seeded: bool = False  # part of the machine itself: never counted against the user's budget

    @property
    def size(self) -> int:
        if self.kind == "dir":
            return 4096
        return len((self.target if self.kind == "link" else self.content).encode("utf-8"))


def join(base: str, path: str) -> str:
    """``path`` made absolute against ``base``, with ``.`` and ``..`` folded away."""
    return posixpath.normpath(path if path.startswith("/") else posixpath.join(base, path))


class VirtualFS:
    def __init__(self, *, max_files: int = 200, max_file_bytes: int = 16_384) -> None:
        self.max_files = max_files
        self.max_file_bytes = max_file_bytes
        self._nodes: dict[str, Node] = {"/": Node("dir", seeded=True)}  # the root is never theirs

    # -- reading ---------------------------------------------------------------------------
    def node(self, path: str) -> Node | None:
        """The node at exactly ``path`` (a link is returned as the link)."""
        return self._nodes.get(path)

    def resolve(self, path: str, *, follow: bool = True) -> str:
        """``path`` with every symbolic link on the way followed (the last one only if
        ``follow``). Raises ``FsError`` for a loop."""
        queue = [part for part in path.split("/") if part]
        resolved: list[str] = []
        hops = 0
        while queue:
            part = queue.pop(0)
            if part == ".":
                continue
            if part == "..":
                if resolved:
                    resolved.pop()
                continue
            resolved.append(part)
            node = self._nodes.get("/" + "/".join(resolved))
            if node is not None and node.kind == "link" and (follow or queue):
                hops += 1
                if hops > _MAX_LINK_HOPS:
                    raise FsError("Too many levels of symbolic links")
                resolved.pop()
                if node.target.startswith("/"):
                    resolved = []
                queue = [p for p in node.target.split("/") if p] + queue
        return "/" + "/".join(resolved)

    def exists(self, path: str) -> bool:
        return self._nodes.get(self.resolve(path)) is not None

    def is_dir(self, path: str) -> bool:
        node = self._nodes.get(self.resolve(path))
        return node is not None and node.kind == "dir"

    def stat(self, path: str) -> tuple[str, Node]:
        """``(resolved path, node)``; raises ``FsError`` if there is nothing there."""
        resolved = self.resolve(path)
        node = self._nodes.get(resolved)
        if node is None:
            raise FsError("No such file or directory")
        return resolved, node

    def read(self, path: str) -> str:
        _, node = self.stat(path)
        if node.kind == "dir":
            raise FsError("Is a directory")
        return node.content

    def listdir(self, path: str) -> list[str]:
        resolved, node = self.stat(path)
        if node.kind != "dir":
            raise FsError("Not a directory")
        prefix = "/" if resolved == "/" else resolved + "/"
        names = {
            key[len(prefix) :].split("/", 1)[0]
            for key in self._nodes
            if key != resolved and key.startswith(prefix)
        }
        return sorted(names)

    def readlink(self, path: str) -> str:
        node = self._nodes.get(self.resolve(path, follow=False))
        if node is None:
            raise FsError("No such file or directory")
        if node.kind != "link":
            raise FsError("Invalid argument")
        return node.target

    # -- writing ---------------------------------------------------------------------------
    @property
    def user_files(self) -> int:
        """How many files and directories the user has made (the machine's own are not counted)."""
        return sum(1 for node in self._nodes.values() if not node.readonly and not node.seeded)

    def _parent(self, resolved: str) -> Node:
        parent = self._nodes.get(posixpath.dirname(resolved) or "/")
        if parent is None:
            raise FsError("No such file or directory")
        if parent.kind != "dir":
            raise FsError("Not a directory")
        if parent.readonly:
            raise FsError("Permission denied")
        return parent

    def _room(self) -> None:
        if self.user_files >= self.max_files:
            raise FsError("No space left on device")

    def write(self, path: str, text: str, *, append: bool = False) -> None:
        resolved = self.resolve(path)
        node = self._nodes.get(resolved)
        if node is not None:
            if node.kind == "dir":
                raise FsError("Is a directory")
            if node.readonly:
                raise FsError("Permission denied")
            text = node.content + text if append else text
        else:
            self._parent(resolved)
            self._room()
        if len(text.encode("utf-8")) > self.max_file_bytes:
            raise FsError("File too large")
        if node is None:
            self._nodes[resolved] = Node("file", text)
        else:
            node.content = text

    def touch(self, path: str) -> None:
        resolved = self.resolve(path)
        if resolved not in self._nodes:
            self.write(resolved, "")

    def mkdir(self, path: str, *, parents: bool = False) -> None:
        resolved = self.resolve(path)
        if resolved in self._nodes:
            if parents and self._nodes[resolved].kind == "dir":
                return
            raise FsError("File exists")
        if parents:
            parent = posixpath.dirname(resolved) or "/"
            if parent not in self._nodes:
                self.mkdir(parent, parents=True)
        self._parent(resolved)
        self._room()
        self._nodes[resolved] = Node("dir")

    def symlink(self, target: str, path: str) -> None:
        resolved = self.resolve(path, follow=False)
        existing = self._nodes.get(resolved)
        if existing is not None:
            if existing.kind != "link":
                raise FsError("File exists")
            if existing.readonly:
                raise FsError("Permission denied")
        else:
            self._parent(resolved)
            self._room()
        seeded = existing is not None and existing.seeded
        self._nodes[resolved] = Node("link", target=target, seeded=seeded)

    def remove(self, path: str, *, recursive: bool = False) -> None:
        resolved = self.resolve(path, follow=False)
        node = self._nodes.get(resolved)
        if node is None:
            raise FsError("No such file or directory")
        if node.kind == "dir" and not recursive:
            raise FsError("Is a directory")
        if node.readonly or resolved == "/":
            raise FsError("Permission denied")
        if node.kind == "dir":
            below = [key for key in self._nodes if key.startswith(resolved + "/")]
            if any(self._nodes[key].readonly for key in below):
                raise FsError("Permission denied")
            for key in below:
                del self._nodes[key]
        del self._nodes[resolved]

    def seal(self) -> None:
        """Declare everything that exists now to be the machine's own: it can still be edited,
        but it does not use up the budget of ``max_files``."""
        for node in self._nodes.values():
            node.seeded = True

    # -- the store (not subject to the user's limits) --------------------------------------
    def add_readonly(self, path: str, node: Node) -> None:
        """Place a read-only node, creating missing parent directories (read-only too)."""
        parts = [p for p in path.split("/") if p]
        for depth in range(1, len(parts)):
            parent = "/" + "/".join(parts[:depth])
            self._nodes.setdefault(parent, Node("dir", readonly=True))
        node.readonly = True
        self._nodes[path] = node
