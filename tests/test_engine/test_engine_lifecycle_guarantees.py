"""The four lifecycle guarantees in ``arche.engine.service``, plus composition mistakes that
are now refused."""

import asyncio
from typing import Protocol

import pytest

from arche.core import Connector, DeferredLogger, ModuleSpec
from arche.engine import BindingError, DuplicateExtensionError, Engine, EngineState


class First(Protocol):
    def first(self) -> int: ...


class Second(Protocol):
    def second(self) -> int: ...


class Service:
    def first(self) -> int:
        return 1

    def second(self) -> int:
        return 2


class Part(Connector):
    def __init__(self, name, provides=(), requires=(), delay=0.0, on_start=None, on_stop=None):
        self.name = name
        self.spec = ModuleSpec(name, "1.0.0", provides, requires)
        self.delay, self.on_start, self.on_stop = delay, on_start, on_stop
        self.up = False

    def provided(self):
        return {protocol: Service() for protocol in self.spec.provides}

    def connect(self, dependencies):
        pass

    async def start(self):
        await asyncio.sleep(self.delay)
        self.up = True
        if self.on_start:
            await self.on_start()

    async def stop(self):
        await asyncio.sleep(self.delay)
        if self.on_stop:
            await self.on_stop()
        self.up = False


def pair(delay=0.02, **engine_options):
    low = Part("low", (First,), delay=delay)
    high = Part("high", (Second,), (First,), delay=delay)
    return Engine(**engine_options).use(low).use(high), low, high


def test_a_stop_during_a_start_waits_and_leaves_nothing_running():
    async def scenario():
        engine, low, high = pair()
        starting = asyncio.create_task(engine.start())
        await asyncio.sleep(0.005)
        await engine.stop()
        await starting
        assert engine.state is EngineState.STOPPED
        assert not low.up and not high.up

    asyncio.run(scenario())


def test_a_cancelled_stop_still_releases_everything():
    async def scenario():
        engine, low, high = pair()
        await engine.start()
        stopping = asyncio.create_task(engine.stop())
        await asyncio.sleep(0.005)
        stopping.cancel()
        with pytest.raises(asyncio.CancelledError):
            await stopping
        assert engine.state is EngineState.STOPPED
        assert not low.up and not high.up

    asyncio.run(scenario())


def test_two_callers_of_start_share_one_start():
    async def scenario():
        engine, low, _ = pair()
        await asyncio.gather(engine.start(), engine.start())
        assert engine.state is EngineState.STARTED and low.up
        await engine.stop()

    asyncio.run(scenario())


def test_a_hook_that_calls_its_own_engine_is_refused_instead_of_waiting_for_itself():
    async def scenario():
        engine = Engine()

        async def call_back():
            await engine.stop()

        engine.use(Part("rude", on_start=call_back))
        with pytest.raises(Exception, match="inside one of this engine's own"):
            await engine.start()

    asyncio.run(scenario())


def test_a_task_started_by_a_hook_may_stop_the_engine_later():
    async def scenario():
        engine = Engine()
        later = []

        async def watch():
            async def shut_down():
                await asyncio.sleep(0.01)
                await engine.stop()

            later.append(asyncio.create_task(shut_down()))

        engine.use(Part("watchdog", on_start=watch))
        await engine.start()
        await later[0]
        assert engine.state is EngineState.STOPPED

    asyncio.run(scenario())


def test_a_stop_hook_that_cancels_itself_is_a_failure_and_the_rest_still_stop():
    async def scenario():
        async def give_up():
            raise asyncio.CancelledError

        low = Part("low", (First,))
        high = Part("high", (Second,), (First,), on_stop=give_up)
        engine = Engine().use(low).use(high)
        await engine.start()
        with pytest.raises(Exception, match="high"):
            await engine.stop()
        assert engine.state is EngineState.STOPPED and not low.up

    asyncio.run(scenario())


def test_one_object_cannot_be_registered_twice():
    part = Part("part")
    with pytest.raises(DuplicateExtensionError, match="already registered as 'one'"):
        Engine().use(part, name="one").use(part, name="two")


def test_binding_something_that_is_never_asked_for_is_a_mistake():
    engine = Engine().use(Part("low", (First,)))
    engine.use(Part("other", (), (First,)), bind={Second: "low"})
    with pytest.raises(BindingError, match="neither requires nor optionally uses"):
        engine.wire()


def test_a_protocol_cannot_be_both_required_and_optional():
    with pytest.raises(ValueError, match="both required and optional"):
        ModuleSpec("x", "1.0.0", requires=(First,), optional=(First,))


def test_what_is_logged_during_the_replay_stays_behind_the_backlog():
    heard = []
    early = DeferredLogger()
    early.info("one")
    early.info("two")

    class Echo:
        def info(self, message, *args, **fields):
            heard.append(message)
            if message == "one":
                early.info("three")

        debug = warning = error = info

    early.attach(Echo())
    early.info("four")
    assert heard == ["one", "two", "three", "four"]
