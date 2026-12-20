"""Does every call that used to work still work, and still mean the same?

Proposition 9.2. Whether a call binds to a signature depends only on how many positional
arguments it has and which keyword names it uses. So if any call accepted by the old
signature is rejected by the new one, then one with the old signature's compulsory keywords
and at most one more name is. Trying just those decides compatibility exactly.

Proof. A rejection has one of four causes: too many positionals, an unknown name, a name
already filled by position, or a compulsory parameter left empty. Dropping the optional
keywords that are not the cause keeps the call valid before and rejected after.
"""

from __future__ import annotations

import inspect
from collections.abc import Sequence
from dataclasses import dataclass

from arche.form.model import ParameterForm, ParameterKind

_KINDS = {
    ParameterKind.POSITIONAL: inspect.Parameter.POSITIONAL_ONLY,
    ParameterKind.EITHER: inspect.Parameter.POSITIONAL_OR_KEYWORD,
    ParameterKind.ARGS: inspect.Parameter.VAR_POSITIONAL,
    ParameterKind.KEYWORD: inspect.Parameter.KEYWORD_ONLY,
    ParameterKind.KWARGS: inspect.Parameter.VAR_KEYWORD,
}
_BY_POSITION = (ParameterKind.POSITIONAL, ParameterKind.EITHER)
_BY_NAME = (ParameterKind.EITHER, ParameterKind.KEYWORD)
_OTHER = "any_other_name"


@dataclass(frozen=True, slots=True)
class Call:
    """A call, reduced to what decides whether it binds."""

    positionals: int
    keywords: tuple[str, ...] = ()

    def __str__(self) -> str:
        parts = ["_"] * self.positionals + [f"{name}=_" for name in self.keywords]
        return f"({', '.join(parts)})"


def signature(parameters: Sequence[ParameterForm]) -> inspect.Signature:
    empty = inspect.Parameter.empty
    return inspect.Signature(
        [
            inspect.Parameter(p.name, _KINDS[p.kind], default=None if p.default else empty)
            for p in parameters
        ]
    )


def _binds(target: inspect.Signature, call: Call) -> bool:
    try:
        target.bind(*range(call.positionals), **dict.fromkeys(call.keywords))
    except TypeError:
        return False
    return True


def _has(parameters: Sequence[ParameterForm], kind: ParameterKind) -> bool:
    return any(p.kind is kind for p in parameters)


def rejected_call(old: Sequence[ParameterForm], new: Sequence[ParameterForm]) -> Call | None:
    """A call ``old`` accepts and ``new`` rejects, or ``None`` when there is none."""
    before, after = signature(old), signature(new)
    positional = [p for p in old if p.kind in _BY_POSITION]
    most = len(positional)
    if _has(old, ParameterKind.ARGS):
        most = max(most, sum(p.kind in _BY_POSITION for p in new)) + 1
    plain = (ParameterKind.ARGS, ParameterKind.KWARGS)
    names = [*sorted({p.name for p in (*old, *new) if p.kind not in plain}), _OTHER]
    for count in range(most + 1):
        forced = {
            p.name for p in positional[count:] if p.kind is ParameterKind.EITHER and not p.default
        }
        forced |= {p.name for p in old if p.kind is ParameterKind.KEYWORD and not p.default}
        for extra in (None, *names):
            keywords = forced if extra is None else forced | {extra}
            call = Call(count, tuple(sorted(keywords)))
            if _binds(before, call) and not _binds(after, call):
                return call
    return None


def redirected(old: Sequence[ParameterForm], new: Sequence[ParameterForm]) -> str | None:
    """An argument that still binds but now arrives somewhere else, or ``None``."""
    before = [p for p in old if p.kind in _BY_POSITION]
    after = [p for p in new if p.kind in _BY_POSITION]
    old_names = {p.name for p in old}
    for index, (was, now) in enumerate(zip(before, after, strict=False), start=1):
        if now.name != was.name and (was.kind is ParameterKind.EITHER or now.name in old_names):
            return f"positional argument {index} now goes to `{now.name}`, not `{was.name}`"
    if len(before) > len(after) and _has(new, ParameterKind.ARGS):
        return f"the argument for `{before[len(after)].name}` is now swallowed by *args"
    if len(after) > len(before) and _has(old, ParameterKind.ARGS):
        return f"a surplus argument now goes to `{after[len(before)].name}`, not *args"
    if _has(new, ParameterKind.KWARGS):
        named = {p.name for p in new if p.kind in _BY_NAME}
        for was in old:
            if was.kind in _BY_NAME and was.name not in named:
                return f"`{was.name}=` is now silently swallowed by **kwargs"
    return None
