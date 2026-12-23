"""What arche.limits does: one token bucket per (rule, key), in a table of bounded size.

    Proposition 10.1. For one rule and key, the cost admitted in any window of length t is at
    most capacity + per_second * t.
    Proposition 10.2. A refusal changes nothing that matters, and waiting for its
    ``retry_after`` is enough for the same request to be admitted.
    Proposition 10.3. The table never holds more than ``max_keys`` buckets, and dropping a
    bucket that has filled up again loses nothing: only a bucket still short of its allowance
    carries information, so only dropping one of those is counted as lossy.

(``tests/test_limits/test_limits_service.py`` checks all three.)
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable
from typing import Any

from arche.core import DeferredLogger, LogTarget
from arche.limits.errors import RateLimitedError, RuleConflictError, UnknownRuleError
from arche.limits.models import Decision, LimitsStatus, Rule, parse_overrides
from arche.limits.properties import LimitsConfig
from arche.telemetry import TelemetryProtocol

_EPSILON = 1e-9  # floating point must not turn "exactly enough" into "refused"
_RECENT = 300.0  # seconds a lossy eviction keeps the module "degraded"


class _Bucket:
    __slots__ = ("stamp", "tokens")

    def __init__(self, tokens: float, stamp: float) -> None:
        self.tokens = tokens
        self.stamp = stamp


class LimitsService:
    def __init__(
        self,
        config: LimitsConfig,
        *,
        clock: Callable[[], float] = time.monotonic,
        rules: Iterable[Rule] = (),
    ) -> None:
        self._config = config
        self._clock = clock
        self._lock = threading.Lock()
        self._log = DeferredLogger()
        self._decisions: Any = None
        self._shared: Any = None  # a DatabaseBuckets when allowances are kept in the database
        self._shared_errors = 0
        self._shared_failed_at: float | None = None
        self._rules: dict[str, Rule] = {}
        self._buckets: OrderedDict[tuple[str, str], _Bucket] = OrderedDict()
        self._parsed: tuple[str, dict[str, tuple[float, float]]] = ("", {})
        self._allowed = self._denied = self._evicted = self._lossy = 0
        self._last_lossy: float | None = None
        for rule in rules:
            self.define(rule.name, capacity=rule.capacity, per_second=rule.per_second)

    def use_telemetry(self, telemetry: TelemetryProtocol) -> None:
        """Count every decision by rule and outcome (the rule names are the operator's own, so
        the labels are a small fixed set)."""
        self._decisions = telemetry.counter(
            "arche_limits_decisions_total",
            "Fair-use decisions, by rule and outcome (allowed or refused).",
            ("rule", "outcome"),
        )

    def use_shared_store(self, store: Any) -> None:
        """Keep allowances in ``store`` (when ``limits_store`` says "database") so that every
        process draws on the same ones. If it fails, this process falls back to its own."""
        self._shared = store

    def _uses_shared(self) -> bool:
        return self._shared is not None and self._config.store == "database"

    @property
    def max_keys(self) -> int:
        return int(self._config.max_keys)

    @property
    def shared_problem(self) -> str | None:
        """Why shared allowances are not working right now, if they were asked for."""
        if self._config.store != "database":
            return None
        if self._shared is None:
            return "limits_store is database but there is no database to keep them in"
        recent = self._shared_failed_at is not None and time.time() - self._shared_failed_at < 300
        if recent:
            return "the shared allowance store is failing; each process is limiting alone"
        return None

    def attach_logger(self, logger: LogTarget) -> None:
        self._log.attach(logger)

    def announce(self) -> None:
        self._log.info("limits ready", rules=len(self._rules), max_keys=self._config.max_keys)

    # -- rules ------------------------------------------------------------------------
    def define(self, rule: str, *, capacity: float, per_second: float) -> None:
        wanted = Rule(rule, capacity, per_second)
        with self._lock:
            known = self._rules.get(rule)
            if known is not None and known != wanted:
                raise RuleConflictError(f"rule {rule!r} is already defined differently")
            self._rules[rule] = wanted

    def rules(self) -> tuple[Rule, ...]:
        with self._lock:
            return tuple(self._effective(rule) for rule in self._rules.values())

    def _overrides(self) -> dict[str, tuple[float, float]]:
        text = self._config.overrides
        if text != self._parsed[0]:
            self._parsed = (text, parse_overrides(text))
        return self._parsed[1]

    def _effective(self, rule: Rule) -> Rule:
        changed = self._overrides().get(rule.name)
        return rule if changed is None else Rule(rule.name, changed[0], changed[1])

    # -- admission ----------------------------------------------------------------------
    def acquire(self, rule: str, key: str, cost: float = 1.0) -> Decision:
        if not cost > 0:
            raise ValueError("cost must be greater than 0")
        with self._lock:
            known = self._rules.get(rule)
            if known is None:
                raise UnknownRuleError(f"no rule is called {rule!r}")
            effective = self._effective(known)
            if cost > effective.capacity:
                raise ValueError(f"cost {cost} exceeds the burst {effective.capacity}")
            if not self._config.enabled:
                self._allowed += 1
                return Decision(True, effective.capacity, effective.capacity, 0.0, 0.0)
            if self._uses_shared():
                shared = self._take_shared(rule, key, effective, cost)
                if shared is not None:
                    return shared
            now = self._clock()
            slot = (rule, key)
            bucket = self._buckets.get(slot)
            if bucket is None:
                if len(self._buckets) >= self._config.max_keys:
                    self._make_room(now, slot)
                bucket = self._buckets[slot] = _Bucket(effective.capacity, now)
            else:
                bucket.tokens = self._refilled(bucket, effective, now)
                bucket.stamp = max(bucket.stamp, now)  # a clock that steps back gives nothing
                self._buckets.move_to_end(slot)
            admitted = bucket.tokens + _EPSILON >= cost
            if admitted:
                bucket.tokens = max(0.0, bucket.tokens - cost)
                self._allowed += 1
            else:
                self._denied += 1
            retry = 0.0 if admitted else (cost - bucket.tokens) / effective.per_second
            reset = (effective.capacity - bucket.tokens) / effective.per_second
            return Decision(admitted, effective.capacity, bucket.tokens, retry, reset)

    def _take_shared(self, rule: str, key: str, effective: Rule, cost: float) -> Decision | None:
        """One decision from the shared store, or None if it could not be had (the caller then
        decides from this process's own allowance: limiting alone beats not limiting)."""
        try:
            taken = self._shared.take(
                rule,
                key,
                capacity=effective.capacity,
                per_second=effective.per_second,
                cost=cost,
            )
        except Exception as exc:
            self._shared_errors += 1
            first = self._shared_failed_at is None
            self._shared_failed_at = time.time()
            if first or self._shared_errors % 100 == 0:
                self._log.warning(
                    "shared allowances failed; limiting in this process", error=str(exc)
                )
            return None
        if taken.admitted:
            self._allowed += 1
        else:
            self._denied += 1
        retry = 0.0 if taken.admitted else (cost - taken.tokens) / effective.per_second
        reset = (effective.capacity - taken.tokens) / effective.per_second
        return Decision(taken.admitted, effective.capacity, taken.tokens, retry, reset)

    def enforce(self, rule: str, key: str, cost: float = 1.0) -> Decision:
        decision = self.acquire(rule, key, cost)
        if self._decisions is not None:
            self._decisions.inc(rule=rule, outcome="allowed" if decision.allowed else "refused")
        if not decision.allowed:
            self._log.debug("rate limited", rule=rule, retry_after=round(decision.retry_after, 3))
            raise RateLimitedError(rule, decision)
        return decision

    @staticmethod
    def _refilled(bucket: _Bucket, rule: Rule, now: float) -> float:
        elapsed = max(0.0, now - bucket.stamp)
        return min(rule.capacity, bucket.tokens + elapsed * rule.per_second)

    def _make_room(self, now: float, keep: tuple[str, str]) -> None:
        """Called with the lock held, before a new bucket is added to a full table. Drops
        down to 90% of ``max_keys`` so that the scan is paid for by many later insertions."""
        limit = self._config.max_keys
        target = max(0, limit - max(1, limit // 10))
        for slot in list(self._buckets):  # oldest first: buckets that filled up again
            if len(self._buckets) <= target:
                return
            bucket = self._buckets[slot]
            rule = self._effective(self._rules[slot[0]])
            if slot != keep and self._refilled(bucket, rule, now) + _EPSILON >= rule.capacity:
                del self._buckets[slot]
                self._evicted += 1
        for slot in list(self._buckets):  # then the least recently used, which loses state
            if len(self._buckets) <= target:
                return
            if slot != keep:
                del self._buckets[slot]
                self._evicted += 1
                self._lossy += 1
                self._last_lossy = now

    def status(self) -> LimitsStatus:
        with self._lock:
            now = self._clock()
            unknown = tuple(sorted(set(self._overrides()) - set(self._rules)))
            recent = self._last_lossy is not None and now - self._last_lossy < _RECENT
            return LimitsStatus(
                enabled=self._config.enabled,
                rules=len(self._rules),
                tracked=len(self._buckets),
                max_keys=self._config.max_keys,
                allowed=self._allowed,
                denied=self._denied,
                evicted=self._evicted,
                evicted_lossy=self._lossy,
                lossy_recently=recent,
                unknown_overrides=unknown,
            )
