"""Propositions 10.1 to 10.3, and the rest of what the limiter promises."""

import threading
from types import SimpleNamespace

import pytest

from arche.limits import (
    LimitsApi,
    RateLimitedError,
    Rule,
    RuleConflictError,
    UnknownRuleError,
    parse_overrides,
)


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def limiter(*rules, clock=None, **settings):
    clock = clock or Clock()
    api = LimitsApi(SimpleNamespace(**settings) if settings else None, rules=rules, clock=clock)
    return api.service, clock


def test_no_window_admits_more_than_the_burst_plus_the_rate():  # Proposition 10.1
    capacity, rate = 5.0, 0.5
    service, clock = limiter(Rule("r", capacity, rate))
    seed, admitted = 7, []
    for _ in range(500):
        seed = (seed * 1103515245 + 12345) % 2**31
        clock.advance((seed % 8) * 0.25)
        cost = 1.0 + (seed >> 8) % 2
        if service.acquire("r", "k", cost).allowed:
            admitted.append((clock.now, cost))
    assert len(admitted) > 50, "the simulation must actually admit things"
    assert len(admitted) < 450, "and actually refuse things"
    for first in range(len(admitted)):
        total = 0.0
        for last in range(first, len(admitted)):
            total += admitted[last][1]
            allowance = capacity + rate * (admitted[last][0] - admitted[first][0])
            assert total <= allowance + 1e-6


@pytest.mark.parametrize("cost", [1.0, 2.0, 3.0])
def test_a_refusal_costs_nothing_and_its_retry_after_is_honest(cost):  # Proposition 10.2
    service, clock = limiter(Rule("r", 3.0, 0.25))
    assert service.acquire("r", "k", 3.0).allowed
    refused = service.acquire("r", "k", cost)
    assert not refused.allowed
    assert refused.retry_after == pytest.approx(cost / 0.25)
    assert service.acquire("r", "k", cost).retry_after == pytest.approx(refused.retry_after)
    clock.advance(refused.retry_after - 0.01)
    assert not service.acquire("r", "k", cost).allowed
    clock.advance(0.01)
    assert service.acquire("r", "k", cost).allowed


def test_the_table_stays_bounded_and_forgetting_idle_keys_loses_nothing():  # Proposition 10.3
    rule, clock = Rule("r", 2.0, 1.0), Clock()
    small, _ = limiter(rule, clock=clock, limits_max_keys=10)
    large, _ = limiter(rule, clock=clock)
    for wave in range(30):
        for person in range(5):
            for _ in range(3):
                key = f"user-{wave}-{person}"
                assert small.acquire("r", key) == large.acquire("r", key)
        clock.advance(10.0)  # every allowance is whole again
        assert small.status().tracked <= 10
    assert large.status().tracked == 150
    assert small.status().evicted > 0
    assert small.status().evicted_lossy == 0


def test_when_every_key_is_busy_the_oldest_goes_and_that_is_counted():
    service, _ = limiter(Rule("r", 2.0, 0.001), limits_max_keys=3)
    for number in range(6):
        service.acquire("r", f"k{number}")
    status = service.status()
    assert status.tracked <= 3
    assert status.evicted_lossy > 0 and status.lossy_recently


def test_a_rule_may_be_declared_twice_but_not_differently():
    service, _ = limiter(Rule("r", 2.0, 1.0))
    service.define("r", capacity=2.0, per_second=1.0)
    with pytest.raises(RuleConflictError):
        service.define("r", capacity=3.0, per_second=1.0)
    with pytest.raises(ValueError, match="not a rule name"):
        service.define("two words", capacity=1.0, per_second=1.0)


def test_an_unknown_rule_is_an_error_not_a_yes():
    service, _ = limiter()
    with pytest.raises(UnknownRuleError):
        service.acquire("nothing", "k")


def test_a_cost_that_could_never_fit_is_a_mistake():
    service, _ = limiter(Rule("r", 2.0, 1.0))
    with pytest.raises(ValueError, match="exceeds the burst"):
        service.acquire("r", "k", 3.0)
    with pytest.raises(ValueError, match="greater than 0"):
        service.acquire("r", "k", 0.0)


def test_switched_off_everything_is_admitted():
    service, _ = limiter(Rule("r", 1.0, 1.0), limits_enabled=False)
    assert all(service.acquire("r", "k").allowed for _ in range(10))


def test_an_override_changes_the_rule_at_once_and_a_typo_is_reported():
    config = SimpleNamespace(limits_overrides="")
    api = LimitsApi(config, rules=[Rule("run", 30.0, 0.5)], clock=Clock())
    config.limits_overrides = "run=2/60, rnu=5/60"
    (rule,) = api.service.rules()
    assert rule.capacity == 2.0 and rule.per_second == pytest.approx(2 / 60)
    assert api.service.acquire("run", "k").allowed and api.service.acquire("run", "k").allowed
    assert not api.service.acquire("run", "k").allowed
    assert api.service.status().unknown_overrides == ("rnu",)
    assert "rnu" in api.health().detail


@pytest.mark.parametrize(
    "text", ["run", "run=20", "run=x/60", "run=20/0", "run=-1/60", "=5/60", "a b=5/60"]
)
def test_overrides_are_read_strictly(text):
    with pytest.raises(ValueError, match="name=burst/seconds"):
        parse_overrides(text)


def test_overrides_mean_burst_per_window():
    assert parse_overrides("run=20/60, stream=5/10") == {
        "run": (20.0, 20.0 / 60),
        "stream": (5.0, 0.5),
    }
    assert parse_overrides("  ") == {}


def test_a_clock_that_steps_back_gives_nothing():
    service, clock = limiter(Rule("r", 2.0, 1.0))
    assert service.acquire("r", "k", 2.0).allowed
    clock.advance(-100.0)
    assert not service.acquire("r", "k").allowed
    clock.advance(100.0)  # back where it was: still no time has really passed
    assert not service.acquire("r", "k").allowed


def test_a_decision_can_be_sent_as_http_headers():
    service, _ = limiter(Rule("r", 2.0, 0.5))
    assert service.acquire("r", "k").headers() == {
        "RateLimit-Limit": "2",
        "RateLimit-Remaining": "1",
        "RateLimit-Reset": "2",
    }
    service.acquire("r", "k")
    refused = service.acquire("r", "k").headers()
    assert refused["Retry-After"] == "2" and refused["RateLimit-Remaining"] == "0"


def test_enforce_refuses_with_the_decision():
    service, _ = limiter(Rule("r", 1.0, 1.0))
    service.enforce("r", "k")
    with pytest.raises(RateLimitedError, match="try again in 1s") as caught:
        service.enforce("r", "k")
    assert caught.value.decision.retry_after == pytest.approx(1.0)
    assert caught.value.rule == "r"


def test_many_threads_cannot_get_more_than_the_burst():
    service, _ = limiter(Rule("r", 50.0, 1e-9))
    counts = []

    def work():
        counts.append(sum(service.acquire("r", "same").allowed for _ in range(100)))

    threads = [threading.Thread(target=work) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sum(counts) == 50
