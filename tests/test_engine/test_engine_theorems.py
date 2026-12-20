"""The theorems of the design, checked on random inputs.

Each test states a property that ``docs/arche/principles.md`` proves on paper and checks it on
hundreds of seeded random wiring graphs. The seeds are fixed, so a failure is reproducible:
the failing seed is in the assertion message.
"""

import itertools
import random
import time

import pytest

from arche.core import Health, Status, worst
from arche.engine import DependencyCycleError, Node, resolve
from arche.engine.analysis import attenuate, propagate
from arche.engine.models import Edge
from arche.engine.resolver import _order

SEEDS = range(300)


def proto(name):
    return type(name, (), {})


def random_nodes(rng, *, acyclic_optional=False, hard_cycle=0):
    """Random extensions. Required dependencies point to lower ranks (so they cannot loop);
    optional ones point anywhere unless ``acyclic_optional``. ``hard_cycle`` > 0 adds that many
    disjoint required loops of random length."""
    n = rng.randint(1, 16)
    names = [f"e{i}" for i in range(n)]
    protos = {name: proto(f"P_{name}") for name in names}
    rank = dict(zip(names, rng.sample(range(n), n), strict=True))
    requires = {name: [] for name in names}
    optional = {name: [] for name in names}
    for a, b in itertools.permutations(names, 2):
        r = rng.random()
        if rank[b] < rank[a] and r < 0.2:
            requires[a].append(protos[b])
        elif (rank[b] < rank[a] or not acyclic_optional) and 0.2 <= r < 0.4:
            optional[a].append(protos[b])
    loops = []
    pool = names[:]
    rng.shuffle(pool)
    for _ in range(hard_cycle):
        if len(pool) < 2:
            break
        size = rng.randint(2, min(4, len(pool)))
        members, pool = pool[:size], pool[size:]
        loops.append(members)
        for i, m in enumerate(members):
            requires[m].append(protos[members[(i + 1) % size]])
    nodes = [
        Node(nm, provides=(protos[nm],), requires=tuple(requires[nm]), optional=tuple(optional[nm]))
        for nm in names
    ]
    return nodes, protos, loops


def legacy_order(names, edges):
    """The original O(n(n+m)) algorithm, kept verbatim as the oracle."""
    hard = {name: set() for name in names}
    soft = {name: set() for name in names}
    for edge in edges:
        (hard if edge.required else soft)[edge.consumer].add(edge.provider)
    placed, remaining = [], list(names)
    while remaining:
        done = set(placed)
        ready = [name for name in remaining if hard[name] <= done]
        if not ready:
            raise DependencyCycleError(("?",))
        complete = [name for name in ready if soft[name] <= done]
        chosen = (complete or ready)[0]
        placed.append(chosen)
        remaining.remove(chosen)
    return placed


def test_theorem_3_1_a_start_order_exists_and_respects_required_dependencies():
    for seed in SEEDS:
        nodes, _, _ = random_nodes(random.Random(seed))
        plan = resolve(nodes)
        assert sorted(plan.order) == sorted(n.name for n in nodes), seed  # a bijection
        position = {name: i for i, name in enumerate(plan.order)}
        for edge in plan.edges:
            if edge.required:
                assert position[edge.provider] < position[edge.consumer], seed


def test_the_linear_resolver_makes_exactly_the_choices_of_the_original_algorithm():
    agreed = cyclic = 0
    for seed in SEEDS:
        rng = random.Random(seed)
        nodes, _, _ = random_nodes(rng, hard_cycle=rng.choice([0, 0, 1, 2]))
        names = [n.name for n in nodes]
        providers = {next(iter(n.provides)): n.name for n in nodes}
        edges = [
            Edge(n.name, providers[p], p, req)
            for n in nodes
            for req, ps in ((True, n.requires), (False, n.optional))
            for p in ps
        ]
        try:
            expected = legacy_order(names, edges)
        except DependencyCycleError:
            with pytest.raises(DependencyCycleError):
                _order(names, edges)
            cyclic += 1
            continue
        assert _order(names, edges) == expected, seed
        agreed += 1
    assert agreed > 100 and cyclic > 20  # the sample really contains both kinds


def test_proposition_3_1_late_arcs_are_optional_and_vanish_when_there_is_no_cycle():
    saw_late = False
    for seed in SEEDS:
        nodes, _, _ = random_nodes(random.Random(seed))
        plan = resolve(nodes)
        assert all(not edge.required for edge in plan.late), seed
        saw_late |= bool(plan.late)
        acyclic, _, _ = random_nodes(random.Random(seed), acyclic_optional=True)
        assert resolve(acyclic).late == (), seed
    assert saw_late


def brute_force_components(nodes):
    """Non-trivial strongly connected components of the required-dependency graph, found by
    Floyd-Warshall reachability: a way of computing them that shares nothing with Tarjan."""
    owner = {p: n.name for n in nodes for p in n.provides}
    names = [n.name for n in nodes]
    reach = {a: {b: False for b in names} for a in names}
    for n in nodes:
        for p in n.requires:
            reach[n.name][owner[p]] = True
    for k in names:
        for i in names:
            for j in names:
                reach[i][j] = reach[i][j] or (reach[i][k] and reach[k][j])
    groups = {
        frozenset(b for b in names if reach[a][b] and reach[b][a]) for a in names if reach[a][a]
    }
    return groups


def test_one_loop_is_reported_for_every_cyclic_component_and_each_walk_is_a_real_loop():
    for seed in SEEDS:
        rng = random.Random(seed)
        nodes, _, loops = random_nodes(rng, hard_cycle=rng.choice([1, 2, 3]))
        if not loops:
            continue
        components = brute_force_components(nodes)
        with pytest.raises(DependencyCycleError) as info:
            resolve(nodes)
        walks = info.value.cycles
        assert len(walks) == len(components), seed  # no loop is hidden, none is invented
        by_name = {n.name: n for n in nodes}
        owner = {p: n.name for n in nodes for p in n.provides}
        for walk in walks:
            assert walk[0] == walk[-1] and len(walk) >= 3, seed
            assert any(set(walk) <= c for c in components), seed  # lies inside one component
            for a, b in itertools.pairwise(walk):  # each step is a *required* dependency
                assert any(owner[p] == b for p in by_name[a].requires), (seed, walk)
        for loop in loops:  # every injected loop sits inside a reported component
            assert any(set(loop) <= c for c in components), seed


def test_waves_partition_the_extensions_and_every_connection_points_forward():
    for seed in SEEDS:
        nodes, _, _ = random_nodes(random.Random(seed))
        plan = resolve(nodes)
        flat = [name for wave in plan.waves for name in wave]
        assert sorted(flat) == sorted(plan.order), seed
        late = set(plan.late)
        for edge in plan.edges:
            if edge not in late:
                assert plan.wave_of(edge.provider) < plan.wave_of(edge.consumer), seed
        for name in plan.order:  # minimal: a later wave is justified by a provider just before
            wave = plan.wave_of(name)
            if wave:
                assert any(
                    plan.wave_of(e.provider) == wave - 1
                    for e in plan.edges
                    if e.consumer == name and e not in late
                ), seed


def test_the_number_of_waves_is_the_longest_chain_of_dependencies():
    for seed in SEEDS:
        nodes, _, _ = random_nodes(random.Random(seed))
        plan = resolve(nodes)
        late = set(plan.late)
        depth = {}
        for name in plan.order:
            depth[name] = 1 + max(
                (depth[e.provider] for e in plan.edges if e.consumer == name and e not in late),
                default=0,
            )
        assert len(plan.waves) == max(depth.values()), seed


def test_the_resolver_scales_to_thousands_of_extensions():
    n = 6000
    rng = random.Random(1)
    protos = [proto(f"P{i}") for i in range(n)]
    nodes = [
        Node(
            f"x{i}",
            provides=(protos[i],),
            requires=tuple(protos[j] for j in rng.sample(range(i), min(i, 2))),
            optional=tuple(protos[j] for j in rng.sample(range(n), 2)),
        )
        for i in range(n)
    ]
    began = time.perf_counter()
    plan = resolve(nodes)
    assert len(plan.order) == n
    assert time.perf_counter() - began < 8.0  # the quadratic algorithm needs minutes here


# -- health: a semilattice, and propagation along dependencies ------------------------------

STATUSES = list(Status)


def test_statuses_form_a_join_semilattice_under_worst():
    for a, b, c in itertools.product(STATUSES, repeat=3):
        assert worst([a, b]) is worst([b, a])
        assert worst([worst([a, b]), c]) is worst([a, worst([b, c])])
        assert worst([a, a]) is a
    assert all(worst([a, Status.OK]) is a for a in STATUSES)
    assert worst([]) is Status.OK


def test_attenuation_never_raises_a_status_and_caps_optional_trouble_at_degraded():
    for status in STATUSES:
        for required in (True, False):
            assert attenuate(status, required=required).severity <= status.severity
    assert attenuate(Status.DOWN, required=False) is Status.DEGRADED
    assert attenuate(Status.DOWN, required=True) is Status.DOWN


def random_health(rng, names):
    return {n: Health(rng.choice(STATUSES)) for n in names}


def test_propagation_is_the_least_fixpoint_and_never_changes_the_worst_status():
    for seed in SEEDS:
        rng = random.Random(seed)
        nodes, _, _ = random_nodes(rng)
        plan = resolve(nodes)
        reported = random_health(rng, plan.order)
        impact = propagate(plan, reported)
        effective = {n: impact[n].status if n in impact else reported[n].status for n in plan.order}
        for name in plan.order:  # never better than what the extension said itself
            assert effective[name].severity >= reported[name].status.severity, seed
        for name in plan.order:  # the equation holds everywhere: it is a fixpoint
            want = reported[name].status
            for e in plan.edges:
                if e.consumer == name:
                    want = worst([want, attenuate(effective[e.provider], required=e.required)])
            assert effective[name] is want, seed
        assert worst(effective.values()) is worst(h.status for h in reported.values()), seed
        for name, item in impact.items():  # blame is always a provider of the extension
            assert set(item.blocked_by) <= {e.provider for e in plan.edges if e.consumer == name}


def test_a_healthy_system_has_no_impact_and_a_down_required_provider_takes_its_consumers_down():
    a, b, c = proto("A"), proto("B"), proto("C")
    nodes = [
        Node("db", provides=(a,)),
        Node("app", provides=(b,), requires=(a,)),
        Node("ui", provides=(c,), optional=(b,)),
    ]
    plan = resolve(nodes)
    assert propagate(plan, {n: Health.ok() for n in plan.order}) == {}
    impact = propagate(plan, {"db": Health.down(), "app": Health.ok(), "ui": Health.ok()})
    assert impact["app"].status is Status.DOWN and impact["app"].blocked_by == ("db",)
    assert impact["ui"].status is Status.DEGRADED  # optional: reduced, not stopped
