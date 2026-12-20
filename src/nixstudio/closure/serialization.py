"""``nix path-info --json`` text -> a ``Closure``.

Nix has printed this in more than one shape, and this reads them all:

* a list of objects, each with a ``path`` (older Nix);
* an object keyed by store path, whose values are the info objects, with ``null`` for a path that
  is not valid (Nix 2.19 and later);
* the same with the store directory left off the keys and references (``--json-format 2``), and
  possibly wrapped as ``{"storeDir": ..., "info": {...}}``.

Only ``path``, ``narSize``, ``references`` and ``deriver`` are used; everything else (hashes,
signatures, times) is ignored, so a field Nix adds later does not break anything. Anything odd
but harmless (a missing size, a reference that is not a store path) is kept out of the result
and reported once as a warning rather than refusing the whole file.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from typing import Any

from nixstudio.closure.errors import ClosureTooLargeError, InvalidClosureDataError
from nixstudio.closure.models import Closure, Package
from nixstudio.nix import STORE_DIR, StorePath, parse_store_path


def parse_path_info(data: str | list[Any] | dict[str, Any], *, max_paths: int = 20_000) -> Closure:
    document = _load(data)
    store_dir, entries = _entries(document)
    if not entries:
        raise InvalidClosureDataError("no store paths were found in this data")
    if len(entries) > max_paths:
        raise ClosureTooLargeError(
            f"the closure has {len(entries)} store paths; the limit is {max_paths}"
        )

    warnings: list[str] = []
    parsed: dict[str, tuple[StorePath, dict[str, Any]]] = {}
    unreadable = duplicates = 0
    for key, info in entries:
        raw = info.get("path") if isinstance(info.get("path"), str) else key
        store_path = parse_store_path(raw, store_dir)
        if store_path is None:
            unreadable += 1
            continue
        if store_path.base in parsed:
            duplicates += 1
            continue
        parsed[store_path.base] = (store_path, info)
    if unreadable:
        warnings.append(f"{unreadable} entries were not store paths and were skipped")
    if duplicates:
        warnings.append(f"{duplicates} repeated entries were ignored")
    if not parsed:
        raise InvalidClosureDataError("none of the entries is a store path")

    packages: dict[str, Package] = {}
    no_size = bad_refs = 0
    for base, (store_path, info) in parsed.items():
        size = info.get("narSize")
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            size, no_size = 0, no_size + 1
        refs: list[str] = []
        missing: list[str] = []
        self_reference = False
        for ref in _as_list(info.get("references")):
            target = parse_store_path(ref, store_dir)
            if target is None:
                bad_refs += 1
            elif target.base == base:
                self_reference = True
            elif target.base in parsed:
                if target.base not in refs:
                    refs.append(target.base)
            elif target.base not in missing:
                missing.append(target.base)
        deriver = parse_store_path(info.get("deriver"), store_dir)
        pname, version = store_path.package
        packages[base] = Package(
            id=base,
            path=store_path.path,
            hash=store_path.hash,
            name=store_path.name,
            pname=pname,
            version=version,
            size=size,
            references=tuple(refs),
            self_reference=self_reference,
            missing=tuple(missing),
            deriver=deriver.path if deriver else None,
        )
    if no_size:
        warnings.append(f"{no_size} paths have no size (narSize); they count as 0 bytes")
    if bad_refs:
        warnings.append(f"{bad_refs} references were not store paths and were skipped")
    absent = {m for package in packages.values() for m in package.missing}
    if absent:
        warnings.append(
            f"{len(absent)} referenced paths are not in the data: the closure is incomplete "
            "(was --recursive used?)"
        )
    return Closure(packages, store_dir, _fingerprint(packages.values()), tuple(warnings))


def _load(data: str | list[Any] | dict[str, Any]) -> Any:
    if not isinstance(data, str):
        return data
    try:
        return json.loads(data)
    except ValueError as exc:
        raise InvalidClosureDataError(f"not valid JSON: {exc}") from exc


def _entries(document: Any) -> tuple[str, list[tuple[str, dict[str, Any]]]]:
    """``(store dir, [(key, info object), ...])`` whichever shape the document has."""
    store_dir = STORE_DIR
    if isinstance(document, dict):
        if isinstance(document.get("storeDir"), str):
            store_dir = document["storeDir"]
        if isinstance(document.get("info"), dict):  # the wrapped, base-name form
            document = document["info"]
    if isinstance(document, list):
        items = [("", item) for item in document if isinstance(item, dict)]
        return _store_dir_of(items, store_dir), items
    if isinstance(document, dict):
        if isinstance(document.get("path"), str) and "references" in document:
            return store_dir, [("", document)]  # a single info object, not a map
        items = [(key, value) for key, value in document.items() if isinstance(value, dict)]
        return _store_dir_of(items, store_dir), items
    raise InvalidClosureDataError(
        "expected the output of `nix path-info --json` (a list or an object)"
    )


def _store_dir_of(items: list[tuple[str, dict[str, Any]]], default: str) -> str:
    """The store directory the data uses, learned from the first full path in it."""
    for key, info in items:
        for candidate in (info.get("path"), key):
            if isinstance(candidate, str) and "/" in candidate:
                parsed = parse_store_path(candidate)
                if parsed is not None:
                    return parsed.store_dir
    return default


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _fingerprint(packages: Iterable[Package]) -> str:
    """Identifies a closure by what is in it, not by how its JSON happened to be formatted."""
    digest = hashlib.sha256()
    for package in sorted(packages, key=lambda p: p.id):
        refs = ",".join(sorted(package.references))
        digest.update(f"{package.id}\0{package.size}\0{refs}\n".encode())
    return digest.hexdigest()[:20]
