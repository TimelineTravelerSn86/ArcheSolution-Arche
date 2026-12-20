import asyncio
import random

import pytest

from arche.core import Connector, ModuleSpec
from arche.engine import Engine, Node, resolve


class Db: ...


class Pool: ...


class Web: ...


def test_deferred_must_be_a_subset_of_optional():
    with pytest.raises(ValueError, match="deferred must be a subset of optional"):
        ModuleSpec("x", "1", requires=(Db,), deferred=(Db,))
    ModuleSpec("x", "1", optional=(Db,), deferred=(Db,))  # fine


def nodes(deferred):
    return [
        Node("pool", provides=(Pool,)),
        Node("runner", provides=(Web,), optional=(Pool,), deferred=(Pool,) if deferred else ()),
    ]


def test_a_deferred_connection_is_wired_but_does_not_order_the_start():
    relaxed, plain = resolve(nodes(True)), resolve(nodes(False))
    assert plain.waves == (("pool",), ("runner",))
    assert relaxed.waves == (("pool", "runner"),)  # they may start together ...
    assert relaxed.full_waves == (("pool",), ("runner",))  # ... but still stop in order
    assert relaxed.order == plain.order  # and the sequential order is untouched
    assert [e.deferred for e in relaxed.edges] == [True] and relaxed.to_dict()["edges"][0][
        "deferred"
    ]


class Ext(Connector):
    def __init__(self, name, provides=(), optional=(), deferred=(), delay=0.1, journal=None):
        self.spec = ModuleSpec(name, "1", tuple(provides), (), tuple(optional), tuple(deferred))
        self.delay, self.journal = delay, journal
        self.services = {p: object() for p in provides}

    def provided(self):
        return self.services

    def connect(self, dependencies):
        pass

    async def start(self):
        self.journal.append(f"start:{self.spec.name}")
        await asyncio.sleep(self.delay)
        self.journal.append(f"started:{self.spec.name}")

    async def stop(self):
        self.journal.append(f"stop:{self.spec.name}")
        await asyncio.sleep(0.02)
        self.journal.append(f"stopped:{self.spec.name}")


def test_use_time_dependencies_start_together_and_still_stop_consumer_first():
    journal = []
    engine = Engine(startup="concurrent")
    engine.use(Ext("pool", [Pool], journal=journal))
    engine.use(Ext("runner", [Web], optional=[Pool], deferred=[Pool], journal=journal))

    async def go():
        async with engine:
            return engine.startup_profile()

    profile = asyncio.run(go())
    assert journal.index("start:runner") < journal.index("started:pool")  # overlapped
    assert profile.total < 0.17 and profile.speedup > 1.5
    # the consumer is completely stopped before the provider's stop begins
    assert journal.index("stopped:runner") < journal.index("stop:pool")


def test_without_the_declaration_the_same_system_starts_in_order():
    journal = []
    engine = Engine(startup="concurrent")
    engine.use(Ext("pool", [Pool], journal=journal))
    engine.use(Ext("runner", [Web], optional=[Pool], journal=journal))
    asyncio.run(engine.start())
    assert journal.index("started:pool") < journal.index("start:runner")


def test_waves_and_full_waves_obey_their_laws_on_random_graphs():
    for seed in range(200):
        rng = random.Random(seed)
        n = rng.randint(2, 14)
        names = [f"e{i}" for i in range(n)]
        protos = {nm: type(f"P_{nm}", (), {}) for nm in names}
        rank = dict(zip(names, rng.sample(range(n), n), strict=True))
        built = []
        for a in names:
            req = [protos[b] for b in names if rank[b] < rank[a] and rng.random() < 0.15]
            opt = [
                protos[b] for b in names if b != a and protos[b] not in req and rng.random() < 0.25
            ]
            built.append(
                Node(
                    a,
                    provides=(protos[a],),
                    requires=tuple(req),
                    optional=tuple(opt),
                    deferred=tuple(p for p in opt if rng.random() < 0.5),
                )
            )
        plan = resolve(built)
        late = set(plan.late)
        assert sorted(n for w in plan.waves for n in w) == sorted(plan.order), seed
        for e in plan.edges:
            if e not in late:
                assert plan.full_waves.index(
                    next(w for w in plan.full_waves if e.provider in w)
                ) < plan.full_waves.index(next(w for w in plan.full_waves if e.consumer in w)), seed
                if not e.deferred:
                    assert plan.wave_of(e.provider) < plan.wave_of(e.consumer), seed
        assert len(plan.waves) <= len(plan.full_waves), seed  # relaxing never adds steps
        no_defer = resolve([Node(x.name, x.provides, x.requires, x.optional) for x in built])
        assert no_defer.order == plan.order, seed  # deferral never changes the sequential order
