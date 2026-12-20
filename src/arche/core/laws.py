"""Behavioural laws: what a protocol promises beyond its shape.

A shape check cannot know that ``logger.child("x")`` must itself be a logger, or that a store
returns what was put into it. A *law* is a small function that states such a promise::

    @law(LoggerProtocol)
    def children_are_loggers(service):
        assert not conformance(LoggerProtocol, service.child("x"))

A law may be ``async def`` when the promise is about an asynchronous method. Laws are
registered next to the protocol they belong to and run by ``check_laws``, by
``arche.testing.assert_honours`` and by ``arche check --laws``. They **call the service**, so
they must be quick and free of side effects (no network, no writes); that is why nothing runs
them unless asked.
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from arche.core.contracts import Violation


@dataclass(frozen=True, slots=True)
class Law:
    protocol: type
    name: str
    check: Callable[[Any], object]


_REGISTRY: dict[type, dict[str, Law]] = {}


def law[F: Callable[[Any], object]](protocol: type) -> Callable[[F], F]:
    """Register ``function(service)`` as a law of ``protocol``. It signals a broken promise by
    raising ``AssertionError`` (a message helps). Registering a name again replaces the law."""

    def register(function: F) -> F:
        name = getattr(function, "__name__", "law")
        _REGISTRY.setdefault(protocol, {})[name] = Law(protocol, name, function)
        return function

    return register


def laws_of(protocol: type) -> tuple[Law, ...]:
    return tuple(_REGISTRY.get(protocol, {}).values())


def _broken(item: Law, error: Exception) -> Violation:
    if isinstance(error, AssertionError):
        return Violation(item.name, str(error) or "the law does not hold", "law")
    return Violation(item.name, f"the law raised {error!r}", "law")


async def _settle(outcome: Awaitable[object]) -> None:
    await outcome


def check_laws(protocol: type, service: object) -> tuple[Violation, ...]:
    """Run every law of ``protocol`` against ``service``; return the ones that fail.

    An ``async`` law is run to completion on a private event loop. Inside a running loop that
    is not possible, and the law is reported as not checked rather than silently passed: use
    ``check_laws_async`` there.
    """
    broken: list[Violation] = []
    for item in laws_of(protocol):
        try:
            outcome = item.check(service)
            if inspect.isawaitable(outcome):
                try:
                    asyncio.get_running_loop()
                except RuntimeError:
                    asyncio.run(_settle(outcome))
                else:
                    if inspect.iscoroutine(outcome):
                        outcome.close()
                    reason = "not checked: an async law needs check_laws_async inside a loop"
                    broken.append(Violation(item.name, reason, "law"))
        except Exception as error:
            broken.append(_broken(item, error))
    return tuple(broken)


async def check_laws_async(protocol: type, service: object) -> tuple[Violation, ...]:
    """``check_laws`` for code that is already asynchronous; sync and async laws both run."""
    broken: list[Violation] = []
    for item in laws_of(protocol):
        try:
            outcome = item.check(service)
            if inspect.isawaitable(outcome):
                await outcome
        except Exception as error:
            broken.append(_broken(item, error))
    return tuple(broken)
