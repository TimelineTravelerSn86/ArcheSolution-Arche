"""Turn what extensions declare into a start order and a list of connections.

Rules:

* A *required* dependency must be provided by exactly one extension (or be chosen with
  ``bind``) and always starts first. Required dependencies must not form a loop.
* An *optional* dependency is connected when a provider exists. If two extensions each
  optionally want the other (settings and logging do), the one registered first goes first
  and the other connection is made later, once both exist.

The order is computed with Kahn's algorithm in ``O((n + m) log n)``: every extension counts
the providers it still waits for, and two priority queues, keyed by registration order, hold
the extensions that may go next. The choice made at every step is exactly the one the
original quadratic scan made: among the extensions whose required providers are placed,
prefer those whose optional providers are placed too, and break ties by registration order.
``tests/test_engine/test_engine_theorems.py`` checks that equivalence against the original
algorithm on thousands of random graphs.
"""

from __future__ import annotations

import heapq
from collections.abc import Mapping, Sequence

from arche.engine.errors import (
    AmbiguousDependencyError,
    BindingError,
    DependencyCycleError,
    MissingDependencyError,
)
from arche.engine.models import Edge, Node, Plan


def resolve(nodes: Sequence[Node]) -> Plan:
    by_name = {node.name: node for node in nodes}
    providers: dict[type, list[str]] = {}
    for node in nodes:
        for protocol in node.provides:
            names = providers.setdefault(protocol, [])
            if node.name not in names:  # listing a protocol twice is still one provider
                names.append(node.name)

    edges: list[Edge] = []
    for node in nodes:
        for protocol in node.bind:
            if protocol not in node.requires and protocol not in node.optional:
                raise BindingError(
                    f"{node.name!r} binds {getattr(protocol, '__qualname__', protocol)}, which "
                    "it neither requires nor optionally uses"
                )
        for required, protocols in ((True, node.requires), (False, node.optional)):
            for protocol in protocols:
                chosen = _choose(node, protocol, providers.get(protocol, []), by_name, required)
                if chosen is not None:
                    edges.append(
                        Edge(
                            node.name,
                            chosen,
                            protocol,
                            required,
                            deferred=not required and protocol in node.deferred,
                        )
                    )

    order = _order([node.name for node in nodes], edges)
    position = {name: index for index, name in enumerate(order)}
    late = tuple(edge for edge in edges if position[edge.provider] > position[edge.consumer])
    waves = _waves(order, edges, position, relaxed=True)
    full = (
        _waves(order, edges, position, relaxed=False) if any(e.deferred for e in edges) else waves
    )
    return Plan(tuple(order), tuple(edges), late, waves, full)


def _choose(
    node: Node,
    protocol: type,
    candidates: list[str],
    by_name: dict[str, Node],
    required: bool,
) -> str | None:
    bound = node.bind.get(protocol)
    if bound is not None:
        target = by_name.get(bound)
        if target is None or protocol not in target.provides or bound == node.name:
            raise BindingError(
                f"{node.name!r} binds {getattr(protocol, '__qualname__', protocol)} to {bound!r}, "
                "which is not another registered extension providing it"
            )
        return bound
    others = [name for name in candidates if name != node.name]
    if len(others) == 1:
        return others[0]
    if len(others) > 1:
        raise AmbiguousDependencyError(node.name, protocol, tuple(others))
    if required:
        raise MissingDependencyError(node.name, protocol)
    return None


def _order(names: list[str], edges: list[Edge]) -> list[str]:
    """Providers before consumers; ties by registration order; ``O((n + m) log n)``."""
    index = {name: i for i, name in enumerate(names)}
    hard_in: dict[str, set[str]] = {name: set() for name in names}
    soft_in: dict[str, set[str]] = {name: set() for name in names}
    for edge in edges:
        (hard_in if edge.required else soft_in)[edge.consumer].add(edge.provider)

    hard_out: dict[str, list[str]] = {name: [] for name in names}
    soft_out: dict[str, list[str]] = {name: [] for name in names}
    for consumer, provs in hard_in.items():
        for provider in provs:
            hard_out[provider].append(consumer)
    for consumer, provs in soft_in.items():
        for provider in provs:
            soft_out[provider].append(consumer)

    hard_left = {name: len(provs) for name, provs in hard_in.items()}
    soft_left = {name: len(provs) for name, provs in soft_in.items()}

    ready: list[int] = []  # required providers placed
    complete: list[int] = []  # ... and optional providers placed too
    queued_complete: set[str] = set()
    placed: set[str] = set()

    def offer(name: str) -> None:
        if name in placed or hard_left[name]:
            return
        if name not in queued_complete and not soft_left[name]:
            queued_complete.add(name)
            heapq.heappush(complete, index[name])

    for name in names:
        if not hard_left[name]:
            heapq.heappush(ready, index[name])
            offer(name)

    order: list[str] = []
    while len(order) < len(names):
        chosen: str | None = None
        while complete:  # an entry may be stale: the extension went first through ``ready``
            candidate = names[heapq.heappop(complete)]
            if candidate not in placed:
                chosen = candidate
                break
        while chosen is None and ready:
            candidate = names[heapq.heappop(ready)]
            if candidate not in placed:
                chosen = candidate
        if chosen is None:
            remaining = [name for name in names if name not in placed]
            raise _cycle_error(remaining, hard_in)

        placed.add(chosen)
        order.append(chosen)
        for consumer in soft_out[chosen]:
            soft_left[consumer] -= 1
            offer(consumer)
        for consumer in hard_out[chosen]:
            hard_left[consumer] -= 1
            if not hard_left[consumer] and consumer not in placed:
                heapq.heappush(ready, index[consumer])
            offer(consumer)
    return order


def _waves(
    order: Sequence[str],
    edges: Sequence[Edge],
    position: Mapping[str, int],
    *,
    relaxed: bool,
) -> tuple[tuple[str, ...], ...]:
    """Layers of ``order`` that can start together.

    ``wave(e) = 1 + max(wave(p))`` over every connection that is not late (required or
    optional), and 0 when there is none. Late connections are left out on purpose: they are
    made while wiring, before anything starts, and they are the only ones that point backwards.
    With ``relaxed`` the deferred connections (used only after start-up) are left out as well.
    """
    before: dict[str, list[str]] = {name: [] for name in order}
    for edge in edges:
        if position[edge.provider] < position[edge.consumer] and not (relaxed and edge.deferred):
            before[edge.consumer].append(edge.provider)
    wave: dict[str, int] = {}
    for name in order:  # providers come first, so their waves are known
        wave[name] = 1 + max((wave[p] for p in before[name]), default=-1)
    layers: list[list[str]] = [[] for _ in range(1 + max(wave.values(), default=-1))]
    for name in order:
        layers[wave[name]].append(name)
    return tuple(tuple(layer) for layer in layers)


def _cycle_error(stuck: list[str], hard_in: Mapping[str, set[str]]) -> DependencyCycleError:
    """Every loop among ``stuck`` extensions, one closed walk per loop, for the message.

    ``stuck`` holds the extensions that could not be placed: the loops themselves and whatever
    waits for them. The loops are the strongly connected components of the required-dependency
    graph with more than one member (an extension never depends on itself).
    """
    rank = {name: i for i, name in enumerate(stuck)}
    loops = [c for c in _components(stuck, hard_in) if len(c) > 1]
    walks = sorted((_closed_walk(loop, hard_in, rank) for loop in loops), key=lambda w: rank[w[0]])
    return DependencyCycleError(walks[0], *walks[1:])


def _components(names: list[str], hard_in: Mapping[str, set[str]]) -> list[list[str]]:
    """Strongly connected components (Tarjan, iterative), edges taken consumer -> provider."""
    inside = set(names)
    index_of: dict[str, int] = {}
    low: dict[str, int] = {}
    on_stack: set[str] = set()
    stack: list[str] = []
    found: list[list[str]] = []
    counter = 0
    for root in names:
        if root in index_of:
            continue
        work: list[tuple[str, list[str]]] = [(root, sorted(hard_in[root] & inside))]
        index_of[root] = low[root] = counter
        counter += 1
        stack.append(root)
        on_stack.add(root)
        while work:
            node, todo = work[-1]
            if todo:
                nxt = todo.pop()
                if nxt not in index_of:
                    index_of[nxt] = low[nxt] = counter
                    counter += 1
                    stack.append(nxt)
                    on_stack.add(nxt)
                    work.append((nxt, sorted(hard_in[nxt] & inside)))
                elif nxt in on_stack:
                    low[node] = min(low[node], index_of[nxt])
                continue
            work.pop()
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[node])
            if low[node] == index_of[node]:
                component: list[str] = []
                while True:
                    member = stack.pop()
                    on_stack.discard(member)
                    component.append(member)
                    if member == node:
                        break
                found.append(component)
    return found


def _closed_walk(
    loop: list[str], hard_in: Mapping[str, set[str]], rank: Mapping[str, int]
) -> tuple[str, ...]:
    """One simple cycle inside ``loop``, starting at its earliest registered member, written
    as a closed walk ``(a, b, ..., a)``."""
    members = set(loop)
    path = [min(loop, key=rank.__getitem__)]
    while True:
        following = next(name for name in sorted(hard_in[path[-1]]) if name in members)
        if following in path:
            return (*path[path.index(following) :], following)
        path.append(following)
