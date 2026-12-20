"""Contracts, made checkable.

A contract is a ``typing.Protocol``. ``arche.core.ports.contract_of`` fingerprints its member
*names*; this module goes further in two directions.

``surface_of`` and ``strict_contract_of`` describe the whole shape of a protocol (what kind
each member is and what a call to it looks like), so a change of signature changes the
fingerprint even when no name changed.

``conformance`` is the other half: it asks whether a given *service* really has that shape,
and says member by member what is missing or does not fit. The Engine runs it while wiring,
so a service that does not honour the protocol it is registered under is reported at start-up
with the names involved (principles P1 and P7), not as an ``AttributeError`` in a request.

A shape includes two things a signature does not show but every caller depends on: whether
a method is ``async`` (its *colour*) and whether a member is a value or a method.

Types are not compared unless asked (``annotations=True``): they are the business of a static
type checker, and comparing them at run time would make the answer depend on how a file
spells its imports.
"""

from __future__ import annotations

import enum
import hashlib
import inspect
import re
import types
import typing
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from arche.core.ports import protocol_members


class Kind(enum.StrEnum):
    METHOD = "method"
    ASYNC_METHOD = "async method"
    PROPERTY = "property"
    ATTRIBUTE = "attribute"


@dataclass(frozen=True, slots=True)
class Member:
    """One public member of a protocol: its name, its kind and, for a method, its parameters."""

    name: str
    kind: Kind
    parameters: tuple[inspect.Parameter, ...] = ()
    callable: bool = False

    def shape(self) -> str:
        """A compact, stable text for the member, used in fingerprints and messages."""
        if not self.callable:
            return f"{self.name}:{self.kind}"
        return f"{self.name}:{self.kind}({', '.join(_param_shape(p) for p in self.parameters)})"


@dataclass(frozen=True, slots=True)
class Surface:
    """The whole public shape of a protocol."""

    protocol: str  # ``module:qualified name``: two protocols of one name in two modules differ
    members: tuple[Member, ...]

    def fingerprint(self) -> str:
        payload = self.protocol + "|" + "|".join(m.shape() for m in self.members)
        return hashlib.sha256(payload.encode()).hexdigest()[:16]


@dataclass(frozen=True, slots=True)
class Violation:
    """One way in which a service does not honour a protocol."""

    member: str
    problem: str
    #: ``shape`` (missing, not callable, cannot be called as promised), ``annotation`` (the
    #: types do not fit) or ``law`` (a behavioural law of the protocol failed).
    kind: str = "shape"

    def __str__(self) -> str:
        return f"{self.member}: {self.problem}"


_KIND_LETTER = {
    inspect.Parameter.POSITIONAL_ONLY: "p",
    inspect.Parameter.POSITIONAL_OR_KEYWORD: "k",
    inspect.Parameter.VAR_POSITIONAL: "*",
    inspect.Parameter.KEYWORD_ONLY: "o",
    inspect.Parameter.VAR_KEYWORD: "**",
}


def _param_shape(parameter: inspect.Parameter) -> str:
    default = "=" if parameter.default is not inspect.Parameter.empty else ""
    return f"{_KIND_LETTER[parameter.kind]}:{parameter.name}{default}"


def is_protocol(cls: object) -> bool:
    """True for a ``typing.Protocol`` class. Any other class is an opaque token with no
    contract to check."""
    checker = getattr(typing, "is_protocol", None)  # Python 3.13+
    if checker is not None:
        return bool(checker(cls))
    return bool(getattr(cls, "_is_protocol", False)) and isinstance(cls, type)


def signature_of(function: Callable[..., Any]) -> inspect.Signature:
    """``inspect.signature`` that never evaluates annotations it has no use for. Under Python
    3.14's deferred annotations a name imported only for type checking would otherwise raise
    while a *shape* is being read."""
    try:
        from annotationlib import Format  # Python 3.14+
    except ImportError:
        return inspect.signature(function)
    return inspect.signature(function, annotation_format=Format.FORWARDREF)


def _declared(protocol: type, name: str) -> Any:
    """What the protocol class body says about ``name``, or ``inspect.Parameter.empty`` for a
    bare annotation (``spec: ModuleSpec``)."""
    for klass in protocol.__mro__:
        if name in vars(klass):
            return vars(klass)[name]
    return inspect.Parameter.empty


def _describe(protocol: type, name: str) -> Member:
    value = _declared(protocol, name)
    if isinstance(value, (staticmethod, classmethod)):
        value = value.__func__
    if isinstance(value, property):
        return Member(name, Kind.PROPERTY)
    if inspect.isfunction(value):
        try:
            parameters = tuple(signature_of(value).parameters.values())
        except TypeError, ValueError:  # pragma: no cover - a function always has a signature
            parameters = ()
        if parameters and parameters[0].name in {"self", "cls"}:
            parameters = parameters[1:]
        kind = Kind.ASYNC_METHOD if inspect.iscoroutinefunction(value) else Kind.METHOD
        return Member(name, kind, parameters, callable=True)
    return Member(name, Kind.ATTRIBUTE)


def surface_of(protocol: type) -> Surface:
    """The shape of ``protocol``: its public members, sorted by name, with kinds and
    parameters. A class that is not a Protocol has an empty surface."""
    if not is_protocol(protocol):
        return Surface(f"{protocol.__module__}:{protocol.__qualname__}", ())
    members = tuple(_describe(protocol, name) for name in sorted(protocol_members(protocol)))
    return Surface(f"{protocol.__module__}:{protocol.__qualname__}", members)


def strict_contract_of(protocol: type) -> str:
    """A fingerprint of the *whole* surface (module, kinds, parameters), 16 hex digits.

    ``contract_of`` is the compatibility label that travels in a ``Handle``; this one is
    stricter and is meant for audits: it changes when a method gains or loses a parameter,
    turns async, or becomes a property, none of which ``contract_of`` can see.
    """
    return surface_of(protocol).fingerprint()


# -- conformance ---------------------------------------------------------------------------


def conformance(
    protocol: type, service: object, *, annotations: bool = False
) -> tuple[Violation, ...]:
    """What is wrong with ``service`` as an implementation of ``protocol`` (empty: nothing).

    For every public member of the protocol:

    * it must exist on the service (found without running properties, so checking has no side
      effects; a service that answers attributes dynamically through ``__getattr__`` is asked
      with ``hasattr``);
    * a property or attribute must be a value, not a method that the reader would be handed
      instead;
    * a method must be callable, with the promised *colour* (``async`` stays ``async`` and a
      plain method does not turn into a coroutine), and callable *the way the protocol
      promises*: every call the protocol allows (only its required arguments, or all of them,
      by position or by name) must be accepted by the service's signature.

    Where it cannot tell (a decorated function, an unresolvable return type, a callable
    object) it says nothing, so a finding is a promise that really is broken.

    With ``annotations=True`` the declared types are compared too, in the way a type checker
    would for an implementation of a protocol: a parameter must accept at least what the
    protocol promises (contravariance) and a result must be at most what the protocol promises
    (covariance). The comparison is deliberately conservative: anything it cannot resolve (a
    name only imported for type checking, a ``TypeVar``, ``Literal``, a protocol that cannot be
    used with ``issubclass``) is treated as compatible, so it never reports what a checker
    would accept. Such findings have ``kind == "annotation"``.

    A class that is not a Protocol carries no contract and always conforms.
    """
    if not is_protocol(protocol):
        return ()
    found: list[Violation] = []
    for member in surface_of(protocol).members:
        problems = _check_member(protocol, member, service)
        if not problems and annotations and member.callable:
            problems = _check_annotations(protocol, member, getattr(service, member.name, None))
        found.extend(problems)
    return tuple(found)


def _present(service: object, name: str) -> bool:
    if inspect.getattr_static(service, name, _MISSING) is not _MISSING:
        return True
    if hasattr(type(service), "__getattr__"):
        try:
            return hasattr(service, name)
        except Exception:  # a dynamic lookup that raises answers "no"
            return False
    return False


_MISSING: Any = object()


def _check_member(protocol: type, member: Member, service: object) -> list[Violation]:
    if not _present(service, member.name):
        return [Violation(member.name, f"missing ({member.kind} expected)")]
    if not member.callable:
        return _check_value(protocol, member, service)
    try:
        implementation = getattr(service, member.name)
    except Exception as exc:  # a descriptor that fails when read
        return [Violation(member.name, f"cannot be read: {exc!r}")]
    if not callable(implementation):
        return [Violation(member.name, "is not callable")]
    if problem := _colour_problem(_declared(protocol, member.name), member, implementation):
        return [Violation(member.name, problem)]
    try:
        actual = signature_of(implementation)
    except TypeError, ValueError:  # builtins and some C callables: nothing to compare
        return []
    return _check_calls(member, actual)


# -- value or method, async or not ---------------------------------------------------------

#: Spellings of a return type that say "what I hand back can be awaited".
_AWAITABLE = re.compile(r"\b(Awaitable|Coroutine|Future|Task|AwaitableGenerator)\b")
#: Spellings of a type that could itself be a function, so that a method is a legal value.
_MAYBE_CALLABLE = re.compile(r"\b(Callable|Any|object|type|Type)\b")


def _annotation_text(annotation: object) -> str | None:
    if annotation is inspect.Parameter.empty:
        return None
    return annotation if isinstance(annotation, str) else inspect.formatannotation(annotation)


def _value_annotation(protocol: type, name: str) -> str | None:
    """The declared type of a property or attribute, as written."""
    declared = _declared(protocol, name)
    if isinstance(declared, property):
        if declared.fget is None:
            return None
        return _annotation_text(signature_of(declared.fget).return_annotation)
    for klass in protocol.__mro__:
        annotations = _written_annotations(klass)
        if name in annotations:
            return annotations[name]
    return None


def _written_annotations(owner: Callable[..., Any]) -> dict[str, str]:
    """The annotations of a function or a class as source text, without evaluating any of them.
    Never read them from ``__dict__``: since Python 3.14 they are not there until asked for."""
    try:
        from annotationlib import Format, get_annotations  # Python 3.14+
    except ImportError:
        found = ((k, _annotation_text(v)) for k, v in inspect.get_annotations(owner).items())
        return {k: v for k, v in found if v is not None}
    return dict(get_annotations(owner, format=Format.STRING))


def _unquoted(text: str) -> str:
    """``"Handle"`` and ``Handle`` are the same declaration."""
    return text[1:-1] if len(text) > 1 and text[0] == text[-1] and text[0] in "'\"" else text


def member_types(protocol: type, name: str) -> dict[str, str]:
    """The declared types of one member, as written: parameter name to type, plus ``return``
    (for a property or an attribute, the type of its value)."""
    declared = _declared(protocol, name)
    if isinstance(declared, (staticmethod, classmethod)):
        declared = declared.__func__
    if inspect.isfunction(declared):
        return {k: _unquoted(v) for k, v in _written_annotations(declared).items()}
    text = _value_annotation(protocol, name)
    return {} if text is None else {"return": _unquoted(text)}


def _check_value(protocol: type, member: Member, service: object) -> list[Violation]:
    """A promised value answered with a method: the reader would get the bound method."""
    static = inspect.getattr_static(service, member.name, _MISSING)
    if not inspect.isfunction(static) or member.name in getattr(service, "__dict__", {}):
        return []  # a property, a field, or a function deliberately stored as a value
    promised = _value_annotation(protocol, member.name)
    if promised is None or _MAYBE_CALLABLE.search(promised):
        return []
    problem = f"is a method, but the protocol promises a value ({promised})"
    return [Violation(member.name, problem)]


def _colour_problem(declared: object, member: Member, implementation: object) -> str | None:
    """Has an ``async`` method become a plain one, or the reverse? The easiest way for a
    service to keep every name and parameter and still break all of its callers."""
    declared = getattr(declared, "__func__", declared)
    is_coroutine = inspect.iscoroutinefunction(implementation)
    if member.kind is Kind.METHOD:
        if not is_coroutine or not inspect.isfunction(declared):
            return None
        promised = _annotation_text(signature_of(declared).return_annotation)
        if promised is not None and (
            _AWAITABLE.search(promised) or promised in {"Any", "object", "typing.Any"}
        ):
            return None
        return "is async, but the protocol promises a plain method: callers get a coroutine"
    if is_coroutine:
        return None
    if inspect.isasyncgenfunction(implementation):
        return "is an async generator, but the protocol promises a coroutine: it cannot be awaited"
    function = getattr(implementation, "__func__", implementation)
    if not inspect.isfunction(function) or hasattr(function, "__wrapped__"):
        return None  # a callable object or a decorator may well hand back an awaitable
    if _may_return_awaitable(function):
        return None
    return "is a plain method, but the protocol promises async: callers await what it returns"


def _may_return_awaitable(function: Callable[..., Any]) -> bool:
    """``True`` unless the return type is known and is something ``await`` cannot take."""
    hints = _hints(function)
    if hints is None or "return" not in hints[0]:
        return True  # unannotated or unresolvable: a type checker's business
    result = hints[0]["return"]
    for arm in _arms(result) or (result,):
        origin = typing.get_origin(arm) or arm
        if arm is Any or not isinstance(origin, type) or hasattr(origin, "__await__"):
            return True
    return False


# -- calls ---------------------------------------------------------------------------------


def _check_calls(member: Member, actual: inspect.Signature) -> list[Violation]:
    """Try every call the protocol allows against the implementation's signature."""
    kinds = inspect.Parameter
    promised = list(member.parameters)
    required = [p for p in promised if p.default is kinds.empty and p.kind not in _VARIADIC]

    def build(
        chosen: list[inspect.Parameter], *, by_name: bool
    ) -> tuple[list[Any], dict[str, Any]]:
        args: list[Any] = []
        kwargs: dict[str, Any] = {}
        for parameter in chosen:
            if parameter.kind is kinds.POSITIONAL_ONLY or (
                parameter.kind is kinds.POSITIONAL_OR_KEYWORD and not by_name
            ):
                args.append(None)
            elif parameter.kind in (kinds.POSITIONAL_OR_KEYWORD, kinds.KEYWORD_ONLY):
                kwargs[parameter.name] = None
        return args, kwargs

    variadic_extra_args = (
        [None, None] if any(p.kind is kinds.VAR_POSITIONAL for p in promised) else []
    )
    variadic_extra_kwargs = (
        {"_arche_probe": None} if any(p.kind is kinds.VAR_KEYWORD for p in promised) else {}
    )
    problems: list[Violation] = []
    seen: set[str] = set()
    takes_extra_positionals = any(p.kind is kinds.VAR_POSITIONAL for p in promised)
    for label, chosen in (("its required arguments", required), ("all its arguments", promised)):
        for by_name in (False, True):
            if by_name and takes_extra_positionals:
                continue  # a caller cannot name a parameter and also pass extra positionals
            args, kwargs = build(chosen, by_name=by_name)
            if chosen is promised:
                args = args + variadic_extra_args
                kwargs = {**kwargs, **variadic_extra_kwargs}
            try:
                actual.bind(*args, **kwargs)
            except TypeError as exc:
                how = "by name" if by_name else "by position"
                text = (
                    f"cannot be called with {label} {how} ({exc}); protocol says {member.shape()}"
                )
                if text not in seen:
                    seen.add(text)
                    problems.append(Violation(member.name, text))
    return problems[:1]  # one clear sentence per member is enough


_VARIADIC = (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD)


# -- annotations ---------------------------------------------------------------------------


def _hints(function: object) -> tuple[dict[str, Any], bool] | None:
    """The resolved type hints of ``function`` and whether it is decorated, or ``None`` when
    they cannot be resolved here (the type checker's business, not ours). A decorator such as
    ``@contextmanager`` can change what a function returns without changing its annotations,
    so the result type of a decorated function is not trusted."""
    function = getattr(function, "__func__", function)
    decorated = hasattr(function, "__wrapped__")
    try:
        return typing.get_type_hints(inspect.unwrap(function)), decorated  # type: ignore[arg-type]
    except Exception:
        return None


def _show(annotation: object) -> str:
    return (
        "None"
        if annotation is None
        else getattr(annotation, "__qualname__", None) or repr(annotation)
    )


def _arms(annotation: object) -> tuple[Any, ...] | None:
    if typing.get_origin(annotation) in (typing.Union, types.UnionType):
        return typing.get_args(annotation)
    return None


def _assignable(sub: object, sup: object) -> bool:
    """Is a value of type ``sub`` acceptable where ``sup`` is declared? ``True`` when unsure."""
    if sub is None:
        sub = type(None)
    if sup is None:
        sup = type(None)
    if sub is sup or sup is Any or sub is Any or sup is object:
        return True
    if (arms := _arms(sub)) is not None:
        return all(_assignable(arm, sup) for arm in arms)
    if (arms := _arms(sup)) is not None:
        return any(_assignable(sub, arm) for arm in arms)
    left = typing.get_origin(sub) or sub
    right = typing.get_origin(sup) or sup
    if not (isinstance(left, type) and isinstance(right, type)):
        return True
    if right is float and issubclass(left, int):  # the numeric tower of PEP 484: an int will do
        return True
    if right is complex and issubclass(left, (int, float)):
        return True
    try:
        return issubclass(left, right)
    except TypeError:  # a protocol that is not runtime-checkable, for instance
        return True


def _check_annotations(protocol: type, member: Member, implementation: object) -> list[Violation]:
    declared = _declared(protocol, member.name)
    declared_hints, offered_hints = _hints(declared), _hints(implementation)
    if declared_hints is None or offered_hints is None:
        return []
    (wanted, wanted_decorated), (offered, offered_decorated) = declared_hints, offered_hints
    out: list[Violation] = []
    for name, expected in wanted.items():
        if name == "return" or name not in offered:
            continue
        if not _assignable(expected, offered[name]):
            out.append(
                Violation(
                    member.name,
                    f"parameter {name!r}: the protocol promises {_show(expected)} but the "
                    f"implementation accepts only {_show(offered[name])}",
                    "annotation",
                )
            )
    trusted = not (wanted_decorated or offered_decorated)
    if (
        trusted
        and "return" in wanted
        and "return" in offered
        and not _assignable(offered["return"], wanted["return"])
    ):
        out.append(
            Violation(
                member.name,
                f"returns {_show(offered['return'])}, "
                f"but the protocol promises {_show(wanted['return'])}",
                "annotation",
            )
        )
    return out
