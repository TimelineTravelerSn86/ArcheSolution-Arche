"""A service can keep every name and parameter and still break its callers: by changing a
method's colour, by answering a value with a method, or by breaking an ``async`` law."""

import asyncio
import functools
from collections.abc import Awaitable, Callable
from typing import Protocol

import pytest

from arche.core import check_laws, check_laws_async, conformance, law


class Fetches(Protocol):
    async def fetch(self, key: str) -> int: ...


class Counts(Protocol):
    def count(self) -> int: ...


class Starts(Protocol):
    def start(self) -> Awaitable[None] | None: ...


class Named(Protocol):
    name: str
    clock: Callable[[], float]

    @property
    def path(self) -> str: ...


class SyncFetch:
    def fetch(self, key: str) -> int:
        return 1


class GeneratorFetch:
    async def fetch(self, key: str):
        yield 1


class AsyncCount:
    async def count(self) -> int:
        return 1


class HandsBackAwaitable:
    def fetch(self, key: str) -> Awaitable[int]:
        return asyncio.sleep(0, 1)


def _passthrough(function):
    @functools.wraps(function)
    def wrapper(*args, **kwargs):
        return function(*args, **kwargs)

    return wrapper


class Decorated:
    @_passthrough
    async def fetch(self, key: str) -> int:
        return 1


class AsyncStart:
    async def start(self) -> None:
        return None


@pytest.mark.parametrize(
    ("protocol", "service", "expected"),
    [
        (Fetches, SyncFetch(), "promises async"),
        (Fetches, GeneratorFetch(), "async generator"),
        (Counts, AsyncCount(), "promises a plain method"),
    ],
)
def test_a_changed_colour_is_a_broken_promise(protocol, service, expected):
    (violation,) = conformance(protocol, service)
    assert expected in violation.problem


@pytest.mark.parametrize(
    ("protocol", "service"),
    [(Fetches, HandsBackAwaitable()), (Fetches, Decorated()), (Starts, AsyncStart())],
)
def test_what_may_well_be_right_is_left_alone(protocol, service):
    assert conformance(protocol, service) == ()


def test_a_method_is_not_a_value():
    class Wrong:
        def name(self) -> str:
            return "n"

        def clock(self) -> float:
            return 0.0

        def path(self) -> str:
            return "p"

    # ``clock`` is promised as a callable, so a method is exactly right there
    assert sorted(v.member for v in conformance(Named, Wrong())) == ["name", "path"]


class Echoes(Protocol):
    def echo(self) -> None: ...


@law(Echoes)
async def echo_must_hold(service):
    await asyncio.sleep(0)
    if service != "good":  # raised by hand: pytest would add its own detail to an assert
        raise AssertionError("no echo")


def test_an_async_law_is_really_run():
    assert check_laws(Echoes, "good") == ()
    assert [v.problem for v in check_laws(Echoes, "bad")] == ["no echo"]


def test_inside_a_loop_an_async_law_is_never_silently_passed():
    async def scenario():
        assert "not checked" in check_laws(Echoes, "bad")[0].problem
        assert [v.problem for v in await check_laws_async(Echoes, "bad")] == ["no echo"]

    asyncio.run(scenario())
