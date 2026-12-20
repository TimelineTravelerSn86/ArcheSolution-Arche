"""Graph analysis of a closure: layers, sizes, shortest chains, the reduced edge set.

The reference graph of a store is acyclic except that a path may refer to itself (dropped when
reading). Cycles between different paths should not exist, but the data comes from outside, so
the analysis does not assume it: strongly connected components are found first and treated as
one unit, so sizes, layers and reachability stay well-defined (and nothing loops) on any input.

Reachability is kept as Python integers used as bit sets (bit ``i`` = package ``i``), which makes
"everything this package needs" one OR per edge and "how big is that" a table lookup per byte.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Sequence

from nixstudio.closure.errors import NodeNotFoundError
from nixstudio.closure.models import Closure, NodeDetail, NodeInfo, WeightItem, Weights


def resolve_package(closure: Closure, key: str) -> str:
    """The id of a package named by id, full path, hash, full name (``glibc-2.38-27``) or, if only
    one package has it, plain name (``glibc``)."""
    packages = closure.packages
    if key in packages:
        return key
    wanted = key.rsplit("/", 1)[-1]
    if wanted in packages:
        return wanted
    matches = [
        pid for pid in packages if wanted in (pid[:32], packages[pid].name, packages[pid].pname)
    ]
    if len(matches) == 1:
        return matches[0]
    if matches:
        names = ", ".join(packages[pid].name for pid in matches[:5])
        raise NodeNotFoundError(f"{key!r} is ambiguous: it matches {names}")
    raise NodeNotFoundError(f"no package {key!r} in this closure")


class Analysis:
    """A closure plus everything computed from it. Build with ``analyze``."""

    def __init__(
        self,
        analysis_id: str,
        closure: Closure,
        ids: list[str],
        children: list[tuple[int, ...]],
        comp: list[int],
        comp_members: list[list[int]],
        comp_children: list[set[int]],
        depth: list[int],
        roots: list[int],
        sweeps: int,
    ) -> None:
        self.id = analysis_id
        self.closure = closure
        self.ids = ids
        self.index = {pid: i for i, pid in enumerate(ids)}
        self._children = children
        self._comp = comp
        self._comp_members = comp_members
        self._comp_children = comp_children
        self._depth = depth
        self._roots = roots
        count = len(ids)
        self._referrers: list[list[int]] = [[] for _ in range(count)]
        for node, kids in enumerate(children):
            for kid in kids:
                self._referrers[kid].append(node)
        self._compute_reach()
        self._layers = self._order_layers(sweeps)

    # -- construction -----------------------------------------------------------------
    def _compute_reach(self) -> None:
        """``reach`` per component, and what each node needs in bytes and in paths."""
        packages = self.closure.packages
        count = len(self.ids)
        order = self._topological_components()
        # bit i belongs to the i-th node when nodes are listed component by component
        listed = [node for comp in order for node in self._comp_members[comp]]
        bit = {node: position for position, node in enumerate(listed)}
        self._bit = bit
        sizes = [packages[self.ids[node]].size for node in listed]
        self._tables = _byte_tables(sizes)
        self._comp_bits = [0] * len(self._comp_members)
        for comp, members in enumerate(self._comp_members):
            for node in members:
                self._comp_bits[comp] |= 1 << bit[node]
        reach = [0] * len(self._comp_members)
        below = [0] * len(self._comp_members)
        for comp in reversed(order):
            under = 0
            for child in self._comp_children[comp]:
                under |= reach[child]
            below[comp] = under
            reach[comp] = self._comp_bits[comp] | under
        self._reach = reach
        self._below = below
        self._closure_size = [0] * count
        self._closure_count = [0] * count
        for comp, members in enumerate(self._comp_members):
            total = _sum_bits(reach[comp], self._tables)
            paths = reach[comp].bit_count()
            for node in members:
                self._closure_size[node] = total
                self._closure_count[node] = paths

    def _topological_components(self) -> list[int]:
        """Components so that every component comes before the ones it points to."""
        incoming = [0] * len(self._comp_members)
        for kids in self._comp_children:
            for kid in kids:
                incoming[kid] += 1
        ready = deque(sorted(c for c, n in enumerate(incoming) if n == 0))
        order: list[int] = []
        while ready:
            comp = ready.popleft()
            order.append(comp)
            for kid in sorted(self._comp_children[comp]):
                incoming[kid] -= 1
                if incoming[kid] == 0:
                    ready.append(kid)
        return order

    def _order_layers(self, sweeps: int) -> tuple[tuple[str, ...], ...]:
        """Nodes grouped by depth, each layer ordered to keep connected nodes close together."""
        packages = self.closure.packages
        levels: dict[int, list[int]] = {}
        for node in range(len(self.ids)):
            levels.setdefault(self._depth[self._comp[node]], []).append(node)
        layers = [levels[level] for level in sorted(levels)]
        for layer in layers:
            layer.sort(key=lambda n: (-self._closure_size[n], packages[self.ids[n]].name, n))
        position = {node: place for layer in layers for place, node in enumerate(layer)}
        spans = {node: max(1, len(layer) - 1) for layer in layers for node in layer}

        def rank(node: int) -> float:
            return position[node] / spans[node]

        def reorder(layer: list[int], neighbours: Sequence[Sequence[int]]) -> None:
            def key(node: int) -> tuple[float, int]:
                near = neighbours[node]
                mean = sum(rank(other) for other in near) / len(near) if near else rank(node)
                return mean, position[node]

            layer.sort(key=key)
            for place, node in enumerate(layer):
                position[node] = place

        for _ in range(sweeps):
            for layer in layers[1:]:
                reorder(layer, self._referrers)
            for layer in reversed(layers[:-1]):
                reorder(layer, self._children)
        self._place = position
        return tuple(tuple(self.ids[n] for n in layer) for layer in layers)

    # -- reading ----------------------------------------------------------------------
    def __len__(self) -> int:
        return len(self.ids)

    @property
    def roots(self) -> tuple[str, ...]:
        return tuple(self.ids[n] for n in self._roots)

    @property
    def layers(self) -> tuple[tuple[str, ...], ...]:
        return self._layers

    @property
    def total_size(self) -> int:
        return sum(self.closure.packages[pid].size for pid in self.ids)

    @property
    def edge_count(self) -> int:
        return sum(len(kids) for kids in self._children)

    def resolve(self, key: str) -> str:
        """The id of a package of this analysis named by id, hash, path or name."""
        pid = resolve_package(self.closure, key)
        if pid not in self.index:
            raise NodeNotFoundError(f"{key!r} is not part of this analysis")
        return pid

    def node(self, key: str) -> NodeInfo:
        return self._info(self.index[self.resolve(key)])

    def nodes(self) -> list[NodeInfo]:
        return [self._info(n) for n in range(len(self.ids))]

    def _info(self, node: int) -> NodeInfo:
        package = self.closure.packages[self.ids[node]]
        comp = self._comp[node]
        return NodeInfo(
            id=package.id,
            path=package.path,
            hash=package.hash,
            name=package.name,
            pname=package.pname,
            version=package.version,
            size=package.size,
            closure_size=self._closure_size[node],
            closure_count=self._closure_count[node],
            references=len(self._children[node]),
            referrers=len(self._referrers[node]),
            depth=self._depth[comp],
            in_cycle=len(self._comp_members[comp]) > 1,
        )

    def edges(self, *, reduced: bool = False) -> list[tuple[str, str]]:
        """``(dependent, dependency)`` pairs. ``reduced`` drops an edge that another chain
        already implies (a -> c when a -> b -> c), which is what a drawing wants."""
        pairs: list[tuple[str, str]] = []
        for layer in self._layers:
            for pid in layer:
                node = self.index[pid]
                for kid in self._kept_children(node, reduced):
                    pairs.append((pid, self.ids[kid]))
        return pairs

    def _kept_children(self, node: int, reduced: bool) -> list[int]:
        kids = self._children[node]
        if reduced:
            covered = 0
            for kid in kids:
                covered |= self._below[self._comp[kid]]
            kids = tuple(k for k in kids if not (covered >> self._bit[k]) & 1)
        return sorted(kids, key=lambda k: (self._depth[self._comp[k]], self._place[k]))

    def why(self, key: str) -> list[str] | None:
        """A shortest chain of dependencies from a root down to ``key``; ``None`` if no root
        reaches it (only possible when the closure was cut)."""
        target = self.index[self.resolve(key)]
        parent: dict[int, int | None] = {root: None for root in self._roots}
        queue = deque(self._roots)
        while queue:
            node = queue.popleft()
            if node == target:
                chain = []
                current: int | None = node
                while current is not None:
                    chain.append(self.ids[current])
                    current = parent[current]
                return chain[::-1]
            for kid in self._children[node]:
                if kid not in parent:
                    parent[kid] = node
                    queue.append(kid)
        return None

    def detail(self, key: str) -> NodeDetail:
        node = self.index[self.resolve(key)]
        package = self.closure.packages[self.ids[node]]

        def heaviest(nodes: list[int]) -> tuple[NodeInfo, ...]:
            infos = [self._info(n) for n in nodes]
            return tuple(sorted(infos, key=lambda i: (-i.closure_size, i.name)))

        chain = self.why(package.id) or []
        return NodeDetail(
            node=self._info(node),
            references=heaviest(list(self._children[node])),
            referrers=heaviest(self._referrers[node]),
            why=tuple(self._info(self.index[pid]) for pid in chain),
            deriver=package.deriver,
            missing=package.missing,
        )

    def weights(self, top: int, *, by: str = "package") -> Weights:
        """The heaviest packages by their own size (or, with ``by="pname"``, summed over all
        versions of a name), as a share of the total, with the rest lumped into ``other``."""
        packages = [self.closure.packages[pid] for pid in self.ids]
        total = sum(p.size for p in packages)
        if by == "pname":
            grouped: dict[str, list[int]] = {}
            for package in packages:
                grouped.setdefault(package.pname, []).append(package.size)
            rows = [(name, name, sum(sizes), len(sizes)) for name, sizes in grouped.items()]
        else:
            rows = [(p.id, p.name, p.size, 1) for p in packages]
        rows.sort(key=lambda r: (-r[2], r[1]))

        def item(key: str, name: str, size: int, count: int) -> WeightItem:
            return WeightItem(key, name, size, (size / total * 100) if total else 0.0, count)

        kept = [item(*row) for row in rows[:top]]
        rest = rows[top:]
        other = (
            item("other", f"{len(rest)} others", sum(r[2] for r in rest), sum(r[3] for r in rest))
            if rest
            else None
        )
        return Weights(total, tuple(kept), other)

    def crossings(self) -> int:
        """Edge crossings between neighbouring layers (what the ordering tries to minimise)."""
        place = {pid: i for layer in self._layers for i, pid in enumerate(layer)}
        depth = {pid: d for d, layer in enumerate(self._layers) for pid in layer}
        edges = [
            (place[a], place[b], depth[a]) for a, b in self.edges() if depth[b] == depth[a] + 1
        ]
        total = 0
        for i, (a1, b1, d1) in enumerate(edges):
            for a2, b2, d2 in edges[i + 1 :]:
                if d1 == d2 and (a1 - a2) * (b1 - b2) < 0:
                    total += 1
        return total


def _byte_tables(sizes: list[int]) -> list[list[int]]:
    """For every group of 8 bits, the size total of each of the 256 possible patterns."""
    tables = []
    for start in range(0, len(sizes), 8):
        chunk = sizes[start : start + 8]
        table = [0] * 256
        for pattern in range(1, 256):
            low = pattern & -pattern
            table[pattern] = table[pattern ^ low] + (
                chunk[low.bit_length() - 1] if low.bit_length() - 1 < len(chunk) else 0
            )
        tables.append(table)
    return tables


def _sum_bits(bits: int, tables: list[list[int]]) -> int:
    """The total size of the packages whose bits are set."""
    raw = bits.to_bytes((len(tables) * 8 + 7) // 8 or 1, "little")
    return sum(tables[i][byte] for i, byte in enumerate(raw) if byte and i < len(tables))


def analyze(
    closure: Closure,
    *,
    root: str | None = None,
    sweeps: int = 4,
    analysis_id: str | None = None,
) -> Analysis:
    """Analyse ``closure`` (all of it, or just what ``root`` needs). ``root`` is a package id."""
    packages = closure.packages
    all_ids = list(packages)
    where = {pid: i for i, pid in enumerate(all_ids)}
    adjacency = [[where[r] for r in packages[pid].references] for pid in all_ids]

    if root is None:
        keep = list(range(len(all_ids)))
    else:
        start = where[root]
        seen = {start}
        stack = [start]
        while stack:
            node = stack.pop()
            for kid in adjacency[node]:
                if kid not in seen:
                    seen.add(kid)
                    stack.append(kid)
        keep = sorted(seen)
    renumber = {old: new for new, old in enumerate(keep)}
    ids = [all_ids[old] for old in keep]
    children = [tuple(renumber[k] for k in adjacency[old]) for old in keep]

    comp, members = _components(children)
    comp_children: list[set[int]] = [set() for _ in members]
    for node, kids in enumerate(children):
        for kid in kids:
            if comp[kid] != comp[node]:
                comp_children[comp[node]].add(comp[kid])
    incoming = [0] * len(members)
    for targets in comp_children:
        for kid in targets:
            incoming[kid] += 1
    if root is None:
        roots = [n for n in range(len(ids)) if incoming[comp[n]] == 0]
    else:
        roots = [renumber[where[root]]]

    depth = _depths(comp_children, incoming)
    warnings = list(closure.warnings)
    cyclic = sum(1 for m in members if len(m) > 1)
    result = closure
    if cyclic:
        warnings.append(f"{cyclic} groups of packages refer to each other in a cycle")
        result = Closure(closure.packages, closure.store_dir, closure.fingerprint, tuple(warnings))
    key = analysis_id or closure.fingerprint
    return Analysis(key, result, ids, children, comp, members, comp_children, depth, roots, sweeps)


def _depths(comp_children: list[set[int]], incoming: list[int]) -> list[int]:
    """Longest way down from a source component to each component."""
    depth = [0] * len(comp_children)
    remaining = list(incoming)
    ready = deque(c for c, n in enumerate(remaining) if n == 0)
    while ready:
        comp = ready.popleft()
        for kid in comp_children[comp]:
            depth[kid] = max(depth[kid], depth[comp] + 1)
            remaining[kid] -= 1
            if remaining[kid] == 0:
                ready.append(kid)
    return depth


def _components(children: list[tuple[int, ...]]) -> tuple[list[int], list[list[int]]]:
    """Strongly connected components (iterative Tarjan): ``(component of each node, members)``."""
    count = len(children)
    index = [-1] * count
    low = [0] * count
    on_stack = [False] * count
    comp = [-1] * count
    members: list[list[int]] = []
    stack: list[int] = []
    counter = 0
    for start in range(count):
        if index[start] != -1:
            continue
        work: list[tuple[int, int]] = [(start, 0)]
        index[start] = low[start] = counter
        counter += 1
        stack.append(start)
        on_stack[start] = True
        while work:
            node, cursor = work[-1]
            if cursor < len(children[node]):
                work[-1] = (node, cursor + 1)
                kid = children[node][cursor]
                if index[kid] == -1:
                    index[kid] = low[kid] = counter
                    counter += 1
                    stack.append(kid)
                    on_stack[kid] = True
                    work.append((kid, 0))
                elif on_stack[kid]:
                    low[node] = min(low[node], index[kid])
            else:
                work.pop()
                if work:
                    parent = work[-1][0]
                    low[parent] = min(low[parent], low[node])
                if low[node] == index[node]:
                    group: list[int] = []
                    while True:
                        member = stack.pop()
                        on_stack[member] = False
                        comp[member] = len(members)
                        group.append(member)
                        if member == node:
                            break
                    members.append(sorted(group))
    return comp, members
