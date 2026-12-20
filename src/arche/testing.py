"""Helpers for the tests of a module, and for testing a whole composition.

``assert_honours(Protocol, service)`` is the one line a module needs in its tests: the service
has the protocol's shape, its types fit, and every behavioural law holds.

``shake`` answers a question static analysis cannot: *does anything secretly depend on
start-up order?* An extension that uses another without declaring it works only if the other
happens to start first. ``shake`` starts the same system many times with the registration order
shuffled and with random delays inside every start and stop hook (the situations in which an
undeclared dependency shows), and reports each run that fails or ends up in a different state.
A clean report is evidence, not proof; a failing one names the order that broke.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import random
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from arche.core import check_laws, conformance
from arche.engine import Engine


def assert_honours(
    protocol: type, service: object, *, annotations: bool = True, laws: bool = True
) -> None:
    """Fail, listing every problem, unless ``service`` honours ``protocol``."""
    problems = list(conformance(protocol, service, annotations=annotations))
    if laws:
        problems.extend(check_laws(protocol, service))
    if problems:
        listing = "\n  ".join(f"[{p.kind}] {p}" for p in problems)
        raise AssertionError(
            f"{type(service).__name__} does not honour {protocol.__qualname__}:\n  {listing}"
        )


@dataclass(frozen=True, slots=True)
class ShakeFailure:
    run: int
    order: tuple[str, ...]
    error: str


@dataclass(frozen=True, slots=True)
class ShakeReport:
    runs: int
    failures: tuple[ShakeFailure, ...]
    statuses: frozenset[str]

    @property
    def ok(self) -> bool:
        return not self.failures

    def render(self) -> str:
        if self.ok:
            return f"{self.runs} shuffled starts, all ended {', '.join(sorted(self.statuses))}"
        lines = [f"{len(self.failures)} of {self.runs} shuffled starts failed:"]
        for failure in self.failures:
            lines.append(f"  run {failure.run}: {failure.error}")
            lines.append(f"    registration order: {', '.join(failure.order)}")
        return "\n".join(lines)


def _delayed(function: Callable[[], Any], delay: float) -> Callable[[], Any]:
    async def hook() -> Any:
        await asyncio.sleep(delay)
        result = function()
        return await result if inspect.isawaitable(result) else result

    return hook


def _jitter(engine: Engine, rng: random.Random, longest: float) -> None:
    for name in engine.names:
        extension = engine.extension(name)
        for hook in ("start", "stop"):
            original = getattr(extension, hook, None)
            if callable(original):
                # an extension that forbids it is simply not shaken
                with contextlib.suppress(AttributeError):
                    setattr(extension, hook, _delayed(original, rng.uniform(0.0, longest)))


async def shake(
    factory: Callable[[], Engine],
    *,
    runs: int = 12,
    seed: int = 0,
    concurrent: bool = True,
    longest_delay: float = 0.02,
) -> ShakeReport:
    """Start and stop ``factory()`` ``runs`` times in shuffled, jittered conditions.

    ``factory`` must return a *new* engine with new extensions every time. A run fails when
    start or stop raises, or when the engine's final health differs from the first run's.
    """
    failures: list[ShakeFailure] = []
    statuses: set[str] = set()
    baseline: str | None = None
    for run in range(runs):
        rng = random.Random(seed * 100_003 + run)  # noqa: S311 - reproducible, not security
        engine = factory()
        order = list(engine.names)
        rng.shuffle(order)
        engine.reorder(order)
        if concurrent:
            engine.startup = "concurrent"
        _jitter(engine, rng, longest_delay)
        try:
            await engine.start()
            status = str((await engine.health()).status)
            await engine.stop()
        except Exception as error:
            failures.append(ShakeFailure(run, tuple(order), f"{type(error).__name__}: {error}"))
            continue
        statuses.add(status)
        if baseline is None:
            baseline = status
        elif status != baseline:
            failures.append(
                ShakeFailure(
                    run, tuple(order), f"ended {status!r}, but the first run ended {baseline!r}"
                )
            )
    return ShakeReport(runs, tuple(failures), frozenset(statuses))
