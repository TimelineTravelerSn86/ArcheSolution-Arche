"""Analyses of a wiring ``Plan``: what health means across dependencies, and where start-up
time goes. Pure functions over plain data, so they are easy to test and to reason about.

Health propagation
------------------
An extension that reports ``ok`` is not necessarily working: its database may be down. The
*effective* status of an extension ``e`` combines what it reports, ``h(e)``, with what the
extensions it depends on are effectively doing::

    eff(e) = h(e)  join  (join over providers p of e)  attenuate(eff(p))

where a provider reached through a *required* connection passes its status on unchanged, and
one reached through an *optional* connection can make ``e`` at worst ``degraded`` (principle
P5: an absent optional dependency reduces function, it does not stop the module).

The statuses ``ok < degraded < down`` form a finite lattice, ``join`` takes the worse, and
``attenuate`` never raises a status, so the equations are monotone and have a least solution,
reached by iterating from ``h`` until nothing changes. Optional connections may form loops
(settings and logging use each other), so the solver is an honest fixpoint iteration rather
than a single pass; because the lattice has height two it needs at most ``2n + 1`` rounds.

Two facts make the result safe to publish next to the plain report. Effective statuses are
never better than reported ones, and attenuation never creates a status that no extension
reported, so the *worst* effective status in the system equals the worst reported status:
propagation explains where trouble spreads, it cannot invent or hide trouble. (Both are
tested on random graphs in ``tests/test_engine/test_engine_theorems.py``.)
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Mapping, Sequence

from arche.core import Health, Status
from arche.engine.models import Edge, Impact, Plan


def attenuate(status: Status, *, required: bool) -> Status:
    """The status a consumer inherits from one provider: all of it through a required
    connection, at most ``degraded`` through an optional one."""
    if required or status is Status.OK:
        return status
    return Status.DEGRADED


def _join(a: Status, b: Status) -> Status:
    return a if a.severity >= b.severity else b


def propagate(plan: Plan, reported: Mapping[str, Health]) -> dict[str, Impact]:
    """Effective statuses that are worse than reported ones, with the providers to blame.

    Only extensions in ``reported`` (the started ones) take part. The result is empty when
    every extension is as healthy as the things it depends on.
    """
    incoming: dict[str, list[Edge]] = {name: [] for name in reported}
    for edge in plan.edges:
        if edge.consumer in reported and edge.provider in reported:
            incoming[edge.consumer].append(edge)

    effective: dict[str, Status] = {name: h.status for name, h in reported.items()}
    names = [name for name in plan.order if name in reported]
    limit = 2 * len(names) + 1
    for _ in range(limit):
        changed = False
        for name in names:
            status = effective[name]
            for edge in incoming[name]:
                status = _join(status, attenuate(effective[edge.provider], required=edge.required))
            if status is not effective[name]:
                effective[name] = status
                changed = True
        if not changed:
            break

    impact: dict[str, Impact] = {}
    for name in names:
        if effective[name] is reported[name].status:
            continue
        blamed = sorted(
            {
                edge.provider
                for edge in incoming[name]
                if attenuate(effective[edge.provider], required=edge.required) is effective[name]
            }
        )
        impact[name] = Impact(effective[name], tuple(blamed))
    return impact


def critical_path(plan: Plan, durations: Mapping[str, float]) -> tuple[tuple[str, ...], float]:
    """The chain of dependent extensions whose start times add up to the most, and that sum.

    Connections that are not late are exactly the ones that order start-up, so the longest
    weighted path through them is a lower bound for any start-up, however parallel.
    """
    position = {name: i for i, name in enumerate(plan.order)}
    before: dict[str, list[str]] = {name: [] for name in plan.order}
    for edge in plan.edges:
        if position[edge.provider] < position[edge.consumer] and not edge.deferred:
            before[edge.consumer].append(edge.provider)

    finish: dict[str, float] = {}
    via: dict[str, str | None] = {}
    for name in plan.order:
        best, parent = 0.0, None
        for provider in before[name]:
            if finish[provider] > best:
                best, parent = finish[provider], provider
        finish[name] = best + durations.get(name, 0.0)
        via[name] = parent
    if not finish:
        return (), 0.0
    last = max(plan.order, key=lambda name: finish[name])
    chain: list[str] = []
    cursor: str | None = last
    while cursor is not None:
        chain.append(cursor)
        cursor = via[cursor]
    return tuple(reversed(chain)), finish[last]


def serial_time(durations: Mapping[str, float], names: Sequence[str]) -> float:
    """What starting ``names`` one after another would have cost."""
    return sum(durations.get(name, 0.0) for name in names)


# -- questions about the graph -------------------------------------------------------------


def closure(plan: Plan, name: str, *, required_only: bool = False) -> tuple[str, ...]:
    """``name`` and everything it depends on, transitively, in plan order: what has to be
    there to run it. The idea is the closure of a Nix store path, applied to the system."""
    if name not in plan.order:
        raise KeyError(name)
    wanted, todo = {name}, [name]
    while todo:
        current = todo.pop()
        for edge in plan.edges:
            if edge.consumer != current or edge.provider in wanted:
                continue
            if edge.required or not required_only:
                wanted.add(edge.provider)
                todo.append(edge.provider)
    return tuple(n for n in plan.order if n in wanted)


def why(plan: Plan, consumer: str, provider: str) -> tuple[Edge, ...] | None:
    """The shortest chain of connections by which ``consumer`` depends on ``provider``, as in
    ``nix why-depends``. A chain made of required connections only is preferred, since that
    is the dependency that cannot be taken away. ``None`` if there is no chain."""
    for required_only in (True, False):
        reached: dict[str, tuple[Edge, ...]] = {consumer: ()}
        queue = deque([consumer])
        while queue:
            current = queue.popleft()
            for edge in plan.edges:
                if edge.consumer != current or edge.provider in reached:
                    continue
                if required_only and not edge.required:
                    continue
                reached[edge.provider] = (*reached[current], edge)
                queue.append(edge.provider)
        if provider in reached:
            return reached[provider]
    return None


def what_if(plan: Plan, down: Iterable[str]) -> dict[str, Impact]:
    """What would happen to everything else if the extensions in ``down`` failed: health
    propagation applied to a hypothetical."""
    failed = set(down)
    reported = {n: Health(Status.DOWN if n in failed else Status.OK) for n in plan.order}
    return propagate(plan, reported)
