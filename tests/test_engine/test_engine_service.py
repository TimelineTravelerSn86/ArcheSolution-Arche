import asyncio

import pytest

from arche.core import Connector, Health, ModuleSpec, SettingRef, SettingsView, Status
from arche.engine import (
    DuplicateExtensionError,
    Engine,
    EngineError,
    EngineState,
    EngineStateError,
    EventKind,
    ExtensionState,
    LifecycleError,
    MissingDependencyError,
    UnknownServiceError,
)


class Db: ...


class Cache: ...


class Web: ...


class Metrics: ...


class Fake(Connector):
    """A configurable extension that records everything the engine does to it."""

    def __init__(
        self,
        name,
        provides=(),
        requires=(),
        optional=(),
        *,
        journal,
        services=None,
        fail_on=None,
        delay=0.0,
        sections=(),
    ):
        self.spec = ModuleSpec(name, "1.0", tuple(provides), tuple(requires), tuple(optional))
        self.sections = tuple(sections)
        self.journal, self.fail_on, self.delay = journal, fail_on, delay
        self.services = services if services is not None else {p: object() for p in provides}
        self.connected = []

    def provided(self):
        self.journal.append(f"provided:{self.spec.name}")
        return self.services

    def connect(self, dependencies):
        self.connected.append(dict(dependencies))
        self.journal.append(f"connect:{self.spec.name}:{sorted(p.__name__ for p in dependencies)}")

    async def start(self):
        self.journal.append(f"start:{self.spec.name}")
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.fail_on == "start":
            raise RuntimeError(f"{self.spec.name} cannot start")

    async def stop(self):
        self.journal.append(f"stop:{self.spec.name}")
        if self.fail_on == "stop":
            raise RuntimeError(f"{self.spec.name} cannot stop")


def stack(journal, **kwargs):
    engine = Engine(**kwargs)
    db = Fake("db", [Db], journal=journal)
    cache = Fake("cache", [Cache], optional=[Db], journal=journal)
    web = Fake("web", [Web], requires=[Db], optional=[Cache, Metrics], journal=journal)
    engine.use(web).use(cache).use(db)  # deliberately registered consumers-first
    return engine, db, cache, web


def run(coro):
    return asyncio.run(coro)


# -- registration -----------------------------------------------------------------------
def test_use_validates_names_and_state():
    journal = []
    engine = Engine()
    engine.use(Fake("a", journal=journal))
    with pytest.raises(DuplicateExtensionError, match="'a'"):
        engine.use(Fake("a", journal=journal))
    engine.use(Fake("a", journal=journal), name="a2")
    with pytest.raises(TypeError, match="not an extension"):
        engine.use(object())
    assert engine.names == ("a", "a2")
    engine.wire()
    with pytest.raises(EngineStateError, match="before the engine is wired"):
        engine.use(Fake("late", journal=journal))


def test_an_extensions_own_name_attribute_is_its_default_name():
    journal = []
    named = Fake("kind", journal=journal)
    named.name = "primary"
    assert Engine().use(named).names == ("primary",)


# -- wiring -----------------------------------------------------------------------------
def test_wiring_connects_providers_first_and_hands_each_extension_what_it_asked_for():
    journal = []
    engine, db, cache, web = stack(journal)
    plan = engine.wire()
    assert plan.order == ("db", "cache", "web")
    assert journal == [
        "connect:db:[]",
        "provided:db",
        "connect:cache:['Db']",
        "provided:cache",
        "connect:web:['Cache', 'Db']",
        "provided:web",
    ]
    assert (
        web.connected[0][Db] is db.services[Db] and web.connected[0][Cache] is cache.services[Cache]
    )
    assert Metrics not in web.connected[0]  # optional and nobody provides it
    assert engine.state is EngineState.WIRED and engine.wire() is plan  # idempotent


def test_services_are_available_after_wiring_and_not_before():
    journal = []
    engine, db, *_ = stack(journal)
    with pytest.raises(EngineStateError, match="after wire"):
        engine.get(Db)
    engine.wire()
    assert engine.get(Db) is db.services[Db]
    assert engine.get_optional(Metrics) is None
    with pytest.raises(UnknownServiceError, match="Metrics"):
        engine.get(Metrics)


def test_a_late_optional_connection_is_made_once_the_provider_exists():
    journal = []
    engine = Engine()
    first = Fake("first", [Db], optional=[Cache], journal=journal)
    second = Fake("second", [Cache], optional=[Db], journal=journal)
    engine.use(first).use(second)
    plan = engine.wire()
    assert plan.order == ("first", "second")
    assert [list(c) for c in first.connected] == [[], [Cache]]  # nothing at first, Cache later
    assert first.connected[1][Cache] is second.services[Cache]
    assert second.connected[0][Db] is first.services[Db]


def test_wiring_failures_name_the_extension_and_leave_the_engine_failed():
    journal = []
    engine = Engine()

    class Broken(Fake):
        def connect(self, dependencies):
            raise ValueError("bad deps")

    engine.use(Broken("broken", [Db], journal=journal))
    with pytest.raises(LifecycleError, match="broken") as info:
        engine.wire()
    assert info.value.phase == "wire" and isinstance(info.value.errors[0][1], ValueError)
    assert engine.state is EngineState.FAILED


def test_an_extension_must_deliver_what_it_says_it_provides():
    engine = Engine().use(Fake("liar", [Db], services={}, journal=[]))
    with pytest.raises(EngineError, match="provides Db"):
        engine.wire()


def test_unresolvable_dependencies_surface_from_wire_and_start():
    engine = Engine().use(Fake("web", requires=[Db], journal=[]))
    with pytest.raises(MissingDependencyError):
        run(engine.start())
    assert engine.state is EngineState.FAILED


def test_named_extensions_and_bind_pick_between_two_providers_of_one_protocol():
    journal = []
    engine = Engine()
    engine.use(Fake("primary", [Db], journal=journal))
    engine.use(Fake("replica", [Db], journal=journal))
    reader = Fake("reader", requires=[Db], journal=journal)
    engine.use(reader, bind={Db: "replica"})
    engine.wire()
    assert reader.connected[0][Db] is engine.get(Db, "replica")
    assert engine.get(Db, "primary") is not engine.get(Db, "replica")
    with pytest.raises(EngineError, match="choose one"):
        engine.get(Db)  # ambiguous without a name


def test_settings_sections_are_collected_and_offered_to_whoever_can_register_them():
    class View(SettingsView):
        size = SettingRef("thing_size", 1, int, "A size.")

    class Sink(Fake):
        def __init__(self, journal):
            super().__init__("sink", [Metrics], journal=journal)
            self.received = []

        def add_sections(self, sections):
            self.received.extend(sections)

    sink = Sink([])
    engine = Engine().use(Fake("thing", [Db], journal=[], sections=[(View, Db)])).use(sink)
    engine.wire()
    assert sink.received == [(View, Db)]


# -- lifecycle --------------------------------------------------------------------------
def test_start_runs_providers_first_and_stop_runs_consumers_first():
    journal = []
    engine, *_ = stack(journal)

    async def main():
        async with engine:
            assert engine.state is EngineState.STARTED
            journal.append("running")
        return engine.state

    assert run(main()) is EngineState.STOPPED
    lifecycle = [line for line in journal if line.split(":")[0] in {"start", "stop", "running"}]
    assert lifecycle == [
        "start:db",
        "start:cache",
        "start:web",
        "running",
        "stop:web",
        "stop:cache",
        "stop:db",
    ]
    assert {i.name: i.state for i in engine.describe()} == {
        n: ExtensionState.STOPPED for n in ("web", "cache", "db")
    }


def test_a_failing_start_rolls_back_whatever_already_started():
    journal = []
    engine = Engine()
    engine.use(Fake("db", [Db], journal=journal))
    engine.use(Fake("cache", [Cache], optional=[Db], journal=journal, fail_on="start"))
    engine.use(Fake("web", requires=[Db], optional=[Cache], journal=journal))

    with pytest.raises(LifecycleError, match="cache cannot start") as info:
        run(engine.start())
    assert info.value.phase == "start" and info.value.errors[0][0] == "cache"
    lifecycle = [line for line in journal if line.split(":")[0] in {"start", "stop"}]
    assert lifecycle == ["start:db", "start:cache", "stop:db"]  # web never started; db was undone
    assert engine.state is EngineState.FAILED
    states = {i.name: i.state for i in engine.describe()}
    assert states["cache"] is ExtensionState.FAILED and states["db"] is ExtensionState.STOPPED


def test_stop_attempts_everything_then_reports_every_failure_together():
    journal = []
    engine = Engine()
    engine.use(Fake("db", [Db], journal=journal, fail_on="stop"))
    engine.use(Fake("cache", [Cache], optional=[Db], journal=journal, fail_on="stop"))
    engine.use(Fake("web", requires=[Db], journal=journal))

    async def main():
        await engine.start()
        with pytest.raises(LifecycleError) as info:
            await engine.stop()
        return info.value

    error = run(main())
    assert [name for name, _ in error.errors] == ["cache", "db"]
    assert [l for l in journal if l.startswith("stop")] == ["stop:web", "stop:cache", "stop:db"]
    assert engine.state is EngineState.STOPPED


def test_hooks_time_out_instead_of_hanging_start_up():
    engine = Engine(start_timeout=0.05)
    engine.use(Fake("slow", [Db], journal=[], delay=5))
    with pytest.raises(LifecycleError, match="did not finish start within 0.05s"):
        run(engine.start())


def test_a_timeout_error_raised_by_the_hook_itself_is_not_mistaken_for_ours():
    class Raises(Fake):
        async def start(self):
            raise TimeoutError("connect timed out")

    engine = Engine(start_timeout=5).use(Raises("x", [Db], journal=[]))
    with pytest.raises(LifecycleError, match="connect timed out"):
        run(engine.start())


def test_plain_sync_hooks_and_extensions_without_hooks_work_too():
    journal = []

    class Sync(Fake):
        def start(self):
            journal.append("sync-start")

        def stop(self):
            journal.append("sync-stop")

    class Bare:  # not a Connector: only spec, provided, connect
        spec = ModuleSpec("bare", "1", (Cache,))

        def provided(self):
            return {Cache: object()}

        def connect(self, dependencies):
            pass

    engine = Engine().use(Sync("s", [Db], journal=[])).use(Bare())

    async def main():
        async with engine:
            return (await engine.health()).status

    assert run(main()) is Status.OK and journal == ["sync-start", "sync-stop"]


def test_the_engine_cannot_be_restarted_and_stop_before_start_is_harmless():
    engine = Engine().use(Fake("a", [Db], journal=[]))

    async def main():
        await engine.stop()
        assert engine.state is EngineState.STOPPED
        with pytest.raises(EngineStateError, match="build a new Engine"):
            await engine.start()

    run(main())
    again = Engine().use(Fake("a", [Db], journal=[]))

    async def second():
        await again.start()
        await again.start()  # idempotent while running
        await again.stop()
        await again.stop()
        with pytest.raises(EngineStateError):
            await again.start()

    run(second())


def test_a_cancelled_start_rolls_back_and_propagates_the_cancellation():
    journal = []
    engine = Engine()
    engine.use(Fake("db", [Db], journal=journal))
    engine.use(Fake("slow", [Cache], optional=[Db], journal=journal, delay=10))

    async def main():
        task = asyncio.ensure_future(engine.start())
        for _ in range(50):
            await asyncio.sleep(0.005)
            if "start:slow" in journal:
                break
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    run(main())
    assert "stop:db" in journal and engine.state is EngineState.FAILED


# -- health -----------------------------------------------------------------------------
def test_health_reports_each_started_extension_and_the_worst_status_wins():
    class Healthy(Fake):
        def health(self):
            return Health.ok("fine", n=1)

    class Degraded(Fake):
        async def health(self):
            return Health.degraded("slow")

    class Hung(Fake):
        async def health(self):
            await asyncio.sleep(10)

    class Crashes(Fake):
        def health(self):
            raise RuntimeError("boom")

    async def main(*extensions):
        engine = Engine(health_timeout=0.05)
        for ext in extensions:
            engine.use(ext)
        async with engine:
            return await engine.health()

    report = run(main(Healthy("a", [Db], journal=[]), Degraded("b", [Cache], journal=[])))
    assert report.status is Status.DEGRADED and not report.ok
    assert report.components["a"].data == {"n": 1}
    assert report.to_dict()["components"]["b"] == {
        "status": "degraded",
        "detail": "slow",
        "data": {},
    }

    bad = run(
        main(
            Healthy("a", [Db], journal=[]),
            Hung("b", [Cache], journal=[]),
            Crashes("c", [Web], journal=[]),
        )
    )
    assert bad.status is Status.DOWN
    assert "did not finish health within" in bad.components["b"].detail
    assert "boom" in bad.components["c"].detail and bad.components["a"].status is Status.OK


def test_health_is_down_unless_the_engine_is_running():
    engine = Engine().use(Fake("a", [Db], journal=[]))
    assert run(engine.health()).status is Status.DOWN


# -- overrides, events, introspection, lifespan -----------------------------------------
def test_override_swaps_lookups_for_the_duration_of_a_block_and_nests():
    journal = []
    engine, db, *_ = stack(journal)
    engine.wire()
    real, fake1, fake2 = db.services[Db], object(), object()
    with engine.override(Db, fake1):
        assert engine.get(Db) is fake1
        with engine.override(Db, fake2):
            assert engine.get(Db) is fake2
        assert engine.get(Db) is fake1
    assert engine.get(Db) is real
    with engine.override(Db, fake1, name="db"):
        assert engine.get(Db, "db") is fake1 and engine.get(Db) is real


def test_lifecycle_events_reach_subscribers_and_a_bad_listener_is_contained():
    events = []
    engine = (
        Engine().use(Fake("a", [Db], journal=[])).use(Fake("b", [Cache], optional=[Db], journal=[]))
    )
    stop_listening = engine.subscribe(lambda e: events.append((e.kind, e.extension)))
    engine.subscribe(lambda e: 1 / 0)

    async def main():
        await engine.start()
        stop_listening()
        await engine.stop()

    run(main())
    assert events == [
        (EventKind.WIRED, "a"),
        (EventKind.WIRED, "b"),
        (EventKind.STARTING, "a"),
        (EventKind.STARTED, "a"),
        (EventKind.STARTING, "b"),
        (EventKind.STARTED, "b"),
    ]


def test_describe_lists_what_each_extension_provides_needs_and_where_it_is():
    journal = []
    engine, *_ = stack(journal)
    engine.wire()
    rows = {i.name: i for i in engine.describe()}
    assert rows["web"].requires == ("Db",) and rows["web"].optional == ("Cache", "Metrics")
    assert rows["db"].provides == ("Db",) and rows["db"].state is ExtensionState.WIRED
    assert rows["db"].to_dict()["module"] == "db" and engine.extension("db") is not None
    with pytest.raises(KeyError, match="ghost"):
        engine.extension("ghost")


def test_lifespan_starts_and_stops_with_the_app_and_yields_none_for_starlette():
    class App:  # anything with a .state, like Starlette/FastAPI
        class state: ...

    app, journal = App(), []
    engine = Engine().use(Fake("a", [Db], journal=journal))

    async def main():
        async with engine.lifespan(app) as value:
            assert value is None  # a non-None value would be treated as request state
            assert app.state.arche is engine and engine.state is EngineState.STARTED
        return engine.state

    assert run(main()) is EngineState.STOPPED
    assert journal.count("start:a") == 1 and journal.count("stop:a") == 1


def test_lifespan_works_with_an_app_that_has_no_state_and_when_used_as_a_callable():
    engine = Engine().use(Fake("a", [Db], journal=[]))
    lifespan = engine.lifespan  # FastAPI(lifespan=engine.lifespan) calls lifespan(app)

    async def main():
        async with lifespan(object()):
            return engine.state

    assert run(main()) is EngineState.STARTED


def test_services_can_be_used_before_any_event_loop_exists():
    journal = []
    engine, db, *_ = stack(journal)
    engine.wire()  # plain script, no lifecycle
    assert engine.get(Db) is db.services[Db] and "start:db" not in journal


def test_stop_after_wire_only_still_runs_every_stop_hook_consumers_first():
    journal = []
    engine, *_ = stack(journal)
    engine.wire()  # script-style: services used, start() never called
    run(engine.stop())
    assert [l for l in journal if l.startswith("stop")] == ["stop:web", "stop:cache", "stop:db"]
    assert engine.state is EngineState.STOPPED
    run(engine.stop())  # and again: nothing more happens
    assert [l for l in journal if l.startswith("stop")].count("stop:db") == 1
