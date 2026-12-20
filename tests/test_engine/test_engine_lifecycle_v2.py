import asyncio

import pytest

from arche.core import Connector, Health, ModuleSpec, Status
from arche.engine import (
    ContractViolationError,
    Engine,
    EngineState,
    EventKind,
    LifecycleError,
)


class Db: ...


class Cache: ...


class Web: ...


class Queue: ...


class Fake(Connector):
    def __init__(
        self,
        name,
        provides=(),
        requires=(),
        optional=(),
        *,
        journal,
        delay=0.0,
        fail=False,
        health=None,
    ):
        self.spec = ModuleSpec(name, "1", tuple(provides), tuple(requires), tuple(optional))
        self.journal, self.delay, self.fail, self._health = journal, delay, fail, health
        self.services = {p: object() for p in provides}

    def provided(self):
        return self.services

    def connect(self, dependencies):
        pass

    async def start(self):
        self.journal.append(f"start:{self.spec.name}")
        await asyncio.sleep(self.delay)
        if self.fail:
            raise RuntimeError(f"{self.spec.name} boom")

    async def stop(self):
        self.journal.append(f"stop:{self.spec.name}")
        await asyncio.sleep(self.delay)

    def health(self):
        return self._health or Health.ok()


def run(coro):
    return asyncio.run(coro)


def three_independent(journal, **kw):
    engine = Engine(**kw)
    for n, p in (("a", Db), ("b", Cache), ("c", Web)):
        engine.use(Fake(n, [p], journal=journal, delay=0.12))
    return engine


def test_a_concurrent_start_overlaps_independent_extensions_and_the_profile_says_so():
    async def go():
        engine = three_independent([], startup="concurrent")
        async with engine:
            return engine.startup_profile(), engine.plan

    profile, plan = run(go())
    assert plan.waves == (("a", "b", "c"),)
    assert profile.total < 0.30 and profile.serial > 0.34  # ~0.12 against ~0.36
    assert profile.speedup > 1.5 and profile.critical_time == pytest.approx(0.12, rel=0.6)
    assert len(profile.critical_path) == 1


def test_the_default_start_is_sequential_and_still_records_durations():
    async def go():
        engine = three_independent([], startup="sequential")
        events = []
        engine.subscribe(events.append)
        async with engine:
            return engine.startup_profile(), events

    profile, events = run(go())
    assert profile.total >= 0.34 and profile.speedup < 1.2
    done = [e for e in events if e.kind is EventKind.STARTED]
    assert all(e.duration is not None and e.duration >= 0.1 for e in done)
    assert [e.extension for e in events if e.kind is EventKind.WIRED]  # wiring has no duration
    assert all(e.duration is None for e in events if e.kind is EventKind.WIRED)


def test_the_profile_is_absent_before_start_and_its_critical_path_follows_dependencies():
    journal = []
    engine = Engine()
    engine.use(Fake("db", [Db], journal=journal, delay=0.05))
    engine.use(Fake("web", [Web], requires=[Db], journal=journal, delay=0.05))
    engine.use(Fake("cache", [Cache], journal=journal, delay=0.01))
    assert engine.startup_profile() is None

    async def go():
        async with engine:
            return engine.startup_profile()

    profile = run(go())
    assert profile.critical_path == ("db", "web")
    assert profile.critical_time <= profile.total + 0.01  # nothing beats the critical path


def test_a_concurrent_start_never_starts_a_consumer_before_its_provider_and_stops_in_reverse():
    journal = []
    engine = Engine(startup="concurrent")
    engine.use(Fake("web", [Web], requires=[Db], optional=[Cache], journal=journal, delay=0.02))
    engine.use(Fake("cache", [Cache], optional=[Db], journal=journal, delay=0.02))
    engine.use(Fake("db", [Db], journal=journal, delay=0.02))
    engine.use(Fake("queue", [Queue], journal=journal, delay=0.02))

    async def go():
        async with engine:
            pass

    run(go())
    starts = [e.split(":")[1] for e in journal if e.startswith("start")]
    stops = [e.split(":")[1] for e in journal if e.startswith("stop")]
    assert starts.index("db") < starts.index("cache") < starts.index("web")
    assert stops.index("web") < stops.index("cache") < stops.index("db")
    assert engine.state is EngineState.STOPPED


def test_when_one_member_of_a_wave_fails_the_others_finish_and_everything_is_rolled_back():
    journal = []
    engine = Engine(startup="concurrent")
    engine.use(Fake("db", [Db], journal=journal, delay=0.01))
    engine.use(Fake("bad1", [Cache], requires=[Db], journal=journal, delay=0.02, fail=True))
    engine.use(Fake("good", [Web], requires=[Db], journal=journal, delay=0.04))
    engine.use(Fake("bad2", [Queue], requires=[Db], journal=journal, fail=True))

    async def go():
        with pytest.raises(LifecycleError) as info:
            await engine.start()
        return info.value

    error = run(go())
    assert sorted(name for name, _ in error.errors) == ["bad1", "bad2"]  # every failure is reported
    assert "stop:good" in journal and "stop:db" in journal  # what started was stopped again
    assert journal.index("stop:good") < journal.index("stop:db")
    assert engine.state is EngineState.FAILED


def test_cancelling_a_concurrent_start_rolls_back():
    journal = []
    engine = Engine(startup="concurrent")
    engine.use(Fake("db", [Db], journal=journal, delay=0.0))
    engine.use(Fake("a", [Cache], requires=[Db], journal=journal, delay=5))
    engine.use(Fake("b", [Web], requires=[Db], journal=journal, delay=5))

    async def go():
        task = asyncio.ensure_future(engine.start())
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    run(go())
    assert "stop:db" in journal and engine.state is EngineState.FAILED


def test_bad_engine_options_are_refused():
    with pytest.raises(ValueError):
        Engine(startup="parallel")
    with pytest.raises(ValueError):
        Engine(contracts="strict")


# -- health impact -----------------------------------------------------------------------


def stack(db_health):
    journal = []
    engine = Engine()
    engine.use(Fake("db", [Db], journal=journal, health=db_health))
    engine.use(Fake("web", [Web], requires=[Db], journal=journal))
    engine.use(Fake("ui", [Queue], optional=[Web], journal=journal))
    return engine


def test_a_failing_required_provider_shows_up_as_impact_without_changing_the_status():
    async def go():
        async with stack(Health.down("disk full")) as engine:
            return await engine.health()

    report = run(go())
    assert report.status is Status.DOWN
    assert report.components["web"].status is Status.OK  # what web says about itself
    assert report.effective("web") is Status.DOWN and report.effective("ui") is Status.DEGRADED
    body = report.to_dict()
    assert body["impact"]["web"] == {"status": "down", "blocked_by": ["db"]}
    assert body["components"]["web"]["status"] == "ok"


def test_a_healthy_report_is_exactly_what_it_was_before():
    async def go():
        async with stack(None) as engine:
            return await engine.health()

    body = run(go()).to_dict()
    assert "impact" not in body and set(body) == {"status", "state", "components"}


# -- contracts ---------------------------------------------------------------------------


from typing import Protocol  # noqa: E402


class Greeter(Protocol):
    def greet(self, name: str) -> str: ...


class Mute: ...


class Loud:
    def greet(self, name):
        return name


def greeter_engine(service, **kw):
    engine = Engine(**kw)
    ext = Fake("greeter", [Greeter], journal=[])
    ext.services = {Greeter: service}
    return engine.use(ext)


def test_by_default_a_service_that_breaks_its_contract_is_logged_and_kept_for_inspection():
    seen = []

    class Sink:
        def debug(self, *a, **k):
            pass

        info = debug
        error = debug

        def warning(self, message, *a, **fields):
            seen.append((message, fields))

    engine = greeter_engine(Mute(), logger=Sink())
    engine.wire()
    assert [i.extension for i in engine.violations] == ["greeter"]
    assert "missing" in str(engine.violations[0].violations[0])
    assert seen and seen[0][1]["protocol"] == "Greeter"
    assert engine.get(Greeter)  # still usable: this mode warns, it does not refuse


def test_enforced_contracts_stop_the_wiring_and_name_the_extension_and_the_member():
    engine = greeter_engine(Mute(), contracts="enforce")
    with pytest.raises(ContractViolationError, match="greeter.*Greeter.*greet") as info:
        engine.wire()
    assert info.value.extension == "greeter" and engine.state is EngineState.FAILED


def test_contracts_can_be_switched_off_and_a_good_service_passes_in_every_mode():
    for mode in ("off", "warn", "enforce"):
        engine = greeter_engine(Loud(), contracts=mode)
        engine.wire()
        assert engine.violations == ()
    off = greeter_engine(Mute(), contracts="off")
    off.wire()
    assert off.violations == ()
