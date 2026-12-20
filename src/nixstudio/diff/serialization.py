"""``nix derivation show`` text -> a ``DerivationSet``.

The output has been laid out differently over the years; this reads all of these:

* an object keyed by derivation path, each value having ``env``, ``builder``, ``args``,
  ``system``, ``outputs``, ``inputSrcs`` and ``inputDrvs``, where ``inputDrvs`` maps a
  derivation to a list of output names, or to ``{"outputs": [...], "dynamicOutputs": {...}}``;
* the same wrapped as ``{"derivations": {...}}``;
* a newer layout with ``inputs: {"drvs": ..., "srcs": [...]}`` and paths without the store
  directory (``<hash>-<name>.drv``).

Fields it does not know are ignored. With ``--recursive`` the document holds the derivation and
every derivation it needs, which is what lets a diff explain *why* an input changed.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from nixstudio.diff.errors import DiffTooLargeError, InvalidDerivationDataError
from nixstudio.diff.models import Derivation, DerivationSet
from nixstudio.nix import STORE_DIR, StorePath, parse_store_path


def parse_derivations(
    data: str | dict[str, Any], *, max_derivations: int = 10_000
) -> DerivationSet:
    document = _load(data)
    if isinstance(document.get("derivations"), dict):
        document = document["derivations"]
    store_dir = STORE_DIR
    entries: list[tuple[StorePath, dict[str, Any]]] = []
    skipped = 0
    for key, value in document.items():
        parsed = parse_store_path(key, store_dir)
        if parsed is None or not parsed.is_derivation or not isinstance(value, dict):
            skipped += 1
            continue
        store_dir = parsed.store_dir if "/" in key else store_dir
        entries.append((parsed, value))
    if not entries:
        raise InvalidDerivationDataError(
            "no derivations were found: expected the output of `nix derivation show`"
        )
    if len(entries) > max_derivations:
        raise DiffTooLargeError(
            f"the document has {len(entries)} derivations; the limit is {max_derivations}"
        )

    derivations: dict[str, Derivation] = {}
    for parsed, value in entries:
        derivation = _derivation(parsed, value, store_dir)
        derivations.setdefault(derivation.id, derivation)
    warnings = []
    if skipped:
        warnings.append(f"{skipped} entries were not derivations and were skipped")
    used = {dep for d in derivations.values() for dep in d.input_drvs}
    roots = tuple(i for i in derivations if i not in used)
    return DerivationSet(derivations, store_dir, roots, tuple(warnings))


def _load(data: str | dict[str, Any]) -> dict[str, Any]:
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError as exc:
            raise InvalidDerivationDataError(f"not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise InvalidDerivationDataError(
            "expected the output of `nix derivation show` (an object keyed by derivation path)"
        )
    return data


def _derivation(parsed: StorePath, value: Mapping[str, Any], store_dir: str) -> Derivation:
    env = value.get("env")
    env = {str(k): _text(v) for k, v in env.items()} if isinstance(env, dict) else {}
    raw_inputs = value.get("inputs")
    inputs: dict[str, Any] = raw_inputs if isinstance(raw_inputs, dict) else {}
    name = parsed.name[: -len(".drv")]
    pname, version = parsed.package
    return Derivation(
        id=parsed.base,
        path=parsed.path,
        name=name,
        pname=pname,
        version=version,
        system=_text(value.get("system", env.get("system", ""))),
        builder=_text(value.get("builder", "")),
        args=_args(value.get("args")),
        env=env,
        outputs=_outputs(value.get("outputs")),
        input_drvs=_input_drvs(value.get("inputDrvs", inputs.get("drvs")), store_dir),
        input_srcs=_input_srcs(value.get("inputSrcs", inputs.get("srcs")), store_dir),
    )


def _args(value: Any) -> tuple[str, ...]:
    return tuple(_text(item) for item in value) if isinstance(value, list) else ()


def _text(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def _outputs(value: Any) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    found = {}
    for name, info in value.items():
        path = info.get("path") if isinstance(info, dict) else None
        found[str(name)] = path if isinstance(path, str) else ""
    return found


def _input_drvs(value: Any, store_dir: str) -> dict[str, tuple[str, ...]]:
    found: dict[str, tuple[str, ...]] = {}
    if isinstance(value, dict):
        for key, wanted in value.items():
            parsed = parse_store_path(key, store_dir)
            if parsed is None or not parsed.is_derivation:
                continue
            if isinstance(wanted, dict):  # the dynamic-derivations layout
                wanted = wanted.get("outputs", [])
            found[parsed.base] = tuple(str(o) for o in wanted) if isinstance(wanted, list) else ()
    return found


def _input_srcs(value: Any, store_dir: str) -> tuple[str, ...]:
    found = []
    for item in value if isinstance(value, list) else []:
        parsed = parse_store_path(item, store_dir)
        if parsed is not None:
            found.append(parsed.path)
    return tuple(found)
