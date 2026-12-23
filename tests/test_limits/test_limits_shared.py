"""Proposition 12.8: allowances kept in the database are shared by every process that uses it.

A "process" here is a limiter with its own database connection, which is exactly what another
server process is as far as SQLite can tell.
"""

import threading
from types import SimpleNamespace

import pytest

from arche.ext.database import DatabaseConfig, DatabaseService
from arche.limits import LimitsApi, RateLimitedError, Rule
from arche.limits.adapters.database import MIGRATIONS, MODULE, DatabaseBuckets


class Clock:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def database(path):
    service = DatabaseService(DatabaseConfig(SimpleNamespace(db_path=path)))
    service.open()
    service.register_migrations(MODULE, MIGRATIONS)
    return service


def process(path, clock, *rules, store="database", **settings):
    """One server process: its own connection, its own limiter, the same file."""
    api = LimitsApi(SimpleNamespace(limits_store=store, **settings), rules=rules, clock=clock)
    db = database(path)
    api.service.use_shared_store(DatabaseBuckets(db, lambda: 10_000, clock=clock))
    return api, db


def spend(limiter, rule="r", key="k", times=1):
    admitted = 0
    for _ in range(times):
        admitted += limiter.acquire(rule, key).allowed
    return admitted


def test_processes_that_share_a_database_share_the_allowance(tmp_path):
    path, clock = str(tmp_path / "shared.sqlite3"), Clock()
    first, _ = process(path, clock, Rule("r", 5, 0.001))
    second, _ = process(path, clock, Rule("r", 5, 0.001))
    total = 0
    for _ in range(5):  # alternate, as a load balancer would
        total += first.service.acquire("r", "k").allowed
        total += second.service.acquire("r", "k").allowed
    assert total == 5  # not 10: one allowance, however many processes spend from it
    assert not first.service.acquire("r", "k").allowed
    assert not second.service.acquire("r", "k").allowed


def test_without_the_shared_store_each_process_would_hand_out_the_whole_allowance(tmp_path):
    clock = Clock()
    first, _ = process(str(tmp_path / "a"), clock, Rule("r", 5, 0.001), store="memory")
    second, _ = process(str(tmp_path / "b"), clock, Rule("r", 5, 0.001), store="memory")
    assert spend(first.service, times=9) + spend(second.service, times=9) == 10  # the problem


def test_different_keys_and_rules_are_different_allowances(tmp_path):
    path, clock = str(tmp_path / "s"), Clock()
    first, _ = process(path, clock, Rule("r", 2, 0.001), Rule("other", 1, 0.001))
    second, _ = process(path, clock, Rule("r", 2, 0.001), Rule("other", 1, 0.001))
    assert (
        spend(first.service, key="a", times=3) == 2 and spend(second.service, key="b", times=3) == 2
    )
    assert spend(second.service, rule="other", times=2) == 1


def test_the_allowance_refills_with_time_whichever_process_asks(tmp_path):
    path, clock = str(tmp_path / "s"), Clock()
    first, _ = process(path, clock, Rule("r", 4, 1.0))
    second, _ = process(path, clock, Rule("r", 4, 1.0))
    assert spend(first.service, times=4) == 4 and not second.service.acquire("r", "k").allowed
    clock.advance(2)
    assert spend(second.service, times=5) == 2  # two seconds, one per second
    clock.advance(1000)
    assert spend(first.service, times=9) == 4  # never more than the burst


def test_what_the_decision_says_matches_what_one_process_would_say(tmp_path):
    clock = Clock()
    shared, _ = process(str(tmp_path / "s"), clock, Rule("r", 4, 0.5))
    alone, _ = process(str(tmp_path / "t"), clock, Rule("r", 4, 0.5), store="memory")
    for step in range(12):
        clock.advance(0.7 if step % 3 else 0)
        a, b = shared.service.acquire("r", "k"), alone.service.acquire("r", "k")
        assert a.allowed == b.allowed
        assert a.remaining == pytest.approx(b.remaining, abs=1e-6)
        assert a.retry_after == pytest.approx(b.retry_after, abs=1e-6)
        assert a.limit == b.limit


def test_parallel_processes_never_admit_more_than_the_burst(tmp_path):  # the point of the lock
    path, clock = str(tmp_path / "s"), Clock()
    workers = [process(path, clock, Rule("r", 20, 0.000001))[0] for _ in range(4)]
    admitted, barrier = [], threading.Barrier(len(workers))

    def hammer(api):
        barrier.wait()
        admitted.append(spend(api.service, times=30))

    threads = [threading.Thread(target=hammer, args=(api,)) for api in workers]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert sum(admitted) == 20  # 120 attempts, one allowance of 20


def test_enforce_refuses_with_the_same_error_and_a_retry_time(tmp_path):
    clock = Clock()
    api, _ = process(str(tmp_path / "s"), clock, Rule("r", 1, 0.5))
    api.service.enforce("r", "k")
    with pytest.raises(RateLimitedError) as refused:
        api.service.enforce("r", "k")
    assert refused.value.decision.retry_after == pytest.approx(2.0)


def test_when_the_shared_store_fails_the_process_limits_alone_and_says_so(tmp_path):
    clock = Clock()
    api, db = process(str(tmp_path / "s"), clock, Rule("r", 3, 0.001))
    assert api.service.shared_problem is None
    db.close()  # the store breaks under it
    assert spend(api.service, times=5) == 3  # its own allowance still limits
    assert "failing" in api.service.shared_problem
    assert api.health().status.value == "degraded"


def test_asking_for_shared_allowances_without_a_database_is_reported_not_ignored():
    api = LimitsApi(SimpleNamespace(limits_store="database"), rules=[Rule("r", 3, 0.001)])
    assert spend(api.service, times=5) == 3  # it still limits
    assert "no database" in api.service.shared_problem


def test_the_setting_decides_so_memory_ignores_a_store_that_is_there(tmp_path):
    clock = Clock()
    api, db = process(str(tmp_path / "s"), clock, Rule("r", 2, 0.001), store="memory")
    spend(api.service, times=5)
    assert DatabaseBuckets(db, lambda: 10).count() == 0  # nothing was written


def test_allowances_that_have_filled_up_again_are_forgotten_and_the_table_stays_bounded(tmp_path):
    path, clock = str(tmp_path / "s"), Clock()
    db = database(path)
    store = DatabaseBuckets(db, lambda: 5, clock=clock)
    for number in range(20):
        store.take("r", f"key{number}", capacity=3, per_second=1.0, cost=1)
        clock.advance(0.01)
    clock.advance(100)  # long enough for the sweep (every 60 s) to run on the next decision
    store.take("r", "new", capacity=3, per_second=1.0, cost=1)
    assert store.count() <= 5  # whole again, hence the same as new, hence gone


def test_a_clock_that_steps_back_gives_nothing_and_takes_nothing_away(tmp_path):
    clock = Clock()
    api, _ = process(str(tmp_path / "s"), clock, Rule("r", 2, 1.0))
    spend(api.service, times=2)
    clock.advance(-500)
    assert not api.service.acquire("r", "k").allowed
