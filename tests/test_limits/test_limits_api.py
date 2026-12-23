"""arche.limits as an extension: wiring, contract, laws, health, and its place in the API."""

import asyncio
from types import SimpleNamespace

import pytest

from arche.core import Status, check_laws, conformance
from arche.engine import Engine
from arche.limits import LimitsApi, LimitsProtocol, RateLimitedError, Rule
from nixstudio.api.errors import http_error_for


def test_it_is_wired_started_and_asked_through_the_engine():
    async def scenario():
        engine = Engine().use(LimitsApi(rules=[Rule("r", 2.0, 1.0)]))
        await engine.start()
        try:
            limits = engine.get(LimitsProtocol)
            assert limits.acquire("r", "someone").allowed
            assert (await engine.health()).components["arche.limits"].status is Status.OK
        finally:
            await engine.stop()

    asyncio.run(scenario())


def test_the_service_keeps_its_contract_and_its_laws():
    service = LimitsApi(rules=[Rule("r", 2.0, 1.0)]).service
    assert conformance(LimitsProtocol, service, annotations=True) == ()
    assert check_laws(LimitsProtocol, service) == ()


def test_a_full_key_table_makes_it_degraded_and_says_what_to_do():
    api = LimitsApi(SimpleNamespace(limits_max_keys=2), rules=[Rule("r", 2.0, 0.001)])
    for number in range(5):
        api.service.acquire("r", f"k{number}")
    health = api.health()
    assert health.status is Status.DEGRADED and "limits_max_keys" in health.detail


def test_a_refusal_becomes_429_with_the_time_to_wait():
    service = LimitsApi(rules=[Rule("r", 1.0, 0.5)]).service
    service.enforce("r", "k")
    with pytest.raises(RateLimitedError) as caught:
        service.enforce("r", "k")
    status, detail, headers = http_error_for(caught.value)
    assert status == 429 and "try again in 2s" in detail
    assert headers["Retry-After"] == "2" and headers["RateLimit-Remaining"] == "0"


def test_the_nix_studio_rules_are_defined_and_sound():
    pytest.importorskip("fastapi")
    from nixstudio.api.limits import RULES

    assert {rule.name for rule in RULES} == {
        "run",
        "terminal",
        "run.demo",
        "terminal.demo",
        "demo",
        "demo.any",
    }
    service = LimitsApi(rules=RULES).service
    assert all(service.acquire(rule.name, "someone").allowed for rule in RULES)
