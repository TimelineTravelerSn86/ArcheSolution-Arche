"""Metrics, kept in memory and written in the Prometheus text format (version 0.0.4).

Three instruments, as in every metrics system: a **counter** only goes up (requests served), a
**gauge** goes up and down (cells running now), a **histogram** counts observations into buckets
(how long requests took) so that a quantile can be estimated later.

    Proposition 12.1. A metric has a bounded number of label sets (``max_series``). A label set
    that would be one too many is dropped and counted, never stored, so that no input a client
    controls can grow the memory without limit.
    Proposition 12.2. Asking for a metric again with the same definition returns the same
    instrument; asking with a different one is an error. Many modules can therefore declare what
    they count without agreeing on who goes first.
    Proposition 12.3. For every histogram series the bucket counts are cumulative and the last
    one (``+Inf``) equals ``_count``.

Written here and not taken from ``prometheus_client`` because it is a small part of that
library (no multi-process mode, no registry plumbing), because this project keeps a dependency
for a reason, and so that the three propositions are ours to test.
"""

from __future__ import annotations

import bisect
import inspect
import math
import re
import threading
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass

from arche.telemetry.errors import InvalidMetricError, MetricConflictError
from arche.telemetry.models import Sample

DEFAULT_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)

_NAME = re.compile(r"[a-zA-Z_:][a-zA-Z0-9_:]*\Z")
_LABEL = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]*\Z")

Collector = Callable[[], Iterable[Sample] | Awaitable[Iterable[Sample]]]


def _escape_label(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _escape_help(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n")


def format_value(value: float) -> str:
    if math.isnan(value):
        return "NaN"
    if math.isinf(value):
        return "+Inf" if value > 0 else "-Inf"
    if value == int(value) and abs(value) < 1e15:
        return str(int(value))
    return repr(float(value))


def _labelled(names: Sequence[str], values: Sequence[str], extra: str = "") -> str:
    pairs = [f'{n}="{_escape_label(v)}"' for n, v in zip(names, values, strict=True)]
    if extra:
        pairs.append(extra)
    return "{" + ",".join(pairs) + "}" if pairs else ""


class _Metric:
    kind = ""

    def __init__(
        self, registry: Registry, name: str, help_text: str, labels: Sequence[str]
    ) -> None:
        if not _NAME.match(name):
            raise InvalidMetricError(f"{name!r} is not a valid metric name")
        for label in labels:
            if not _LABEL.match(label) or label.startswith("__"):
                raise InvalidMetricError(f"{label!r} is not a valid label name")
        if len(set(labels)) != len(labels):
            raise InvalidMetricError(f"{name}: a label is named twice")
        self.name, self.help, self.label_names = name, help_text, tuple(labels)
        self._registry = registry
        self._lock = threading.Lock()

    def _key(self, labels: Mapping[str, object]) -> tuple[str, ...]:
        if set(labels) != set(self.label_names):
            raise InvalidMetricError(
                f"{self.name} takes the labels {list(self.label_names)}, got {sorted(labels)}"
            )
        return tuple(str(labels[name]) for name in self.label_names)

    def series(self) -> int:
        raise NotImplementedError

    def lines(self) -> list[str]:
        raise NotImplementedError

    def _header(self) -> list[str]:
        return [f"# HELP {self.name} {_escape_help(self.help)}", f"# TYPE {self.name} {self.kind}"]


class _Scalar(_Metric):
    def __init__(
        self, registry: Registry, name: str, help_text: str, labels: Sequence[str]
    ) -> None:
        super().__init__(registry, name, help_text, labels)
        self._values: dict[tuple[str, ...], float] = {}

    def _change(self, key: tuple[str, ...], amount: float, *, absolute: bool = False) -> None:
        with self._lock:
            if key not in self._values:
                if len(self._values) >= self._registry.max_series():
                    self._registry.dropped += 1
                    return
                self._values[key] = 0.0
            self._values[key] = amount if absolute else self._values[key] + amount

    def value(self, **labels: object) -> float:
        """What it holds now (0 for a label set never used). For tests and for code that wants
        to read its own numbers."""
        with self._lock:
            return self._values.get(self._key(labels), 0.0)

    def series(self) -> int:
        with self._lock:
            return len(self._values)

    def lines(self) -> list[str]:
        with self._lock:
            items = sorted(self._values.items())
        return self._header() + [
            f"{self.name}{_labelled(self.label_names, key)} {format_value(value)}"
            for key, value in items
        ]


class Counter(_Scalar):
    kind = "counter"

    def inc(self, amount: float = 1.0, **labels: object) -> None:
        if amount < 0:
            raise ValueError("a counter only goes up")
        self._change(self._key(labels), amount)


class Gauge(_Scalar):
    kind = "gauge"

    def set(self, value: float, **labels: object) -> None:
        self._change(self._key(labels), value, absolute=True)

    def inc(self, amount: float = 1.0, **labels: object) -> None:
        self._change(self._key(labels), amount)

    def dec(self, amount: float = 1.0, **labels: object) -> None:
        self._change(self._key(labels), -amount)


@dataclass(slots=True)
class _Observations:
    counts: list[int]
    total: float = 0.0
    n: int = 0


class Histogram(_Metric):
    kind = "histogram"

    def __init__(
        self,
        registry: Registry,
        name: str,
        help_text: str,
        labels: Sequence[str],
        buckets: Sequence[float],
    ) -> None:
        super().__init__(registry, name, help_text, labels)
        if "le" in self.label_names:
            raise InvalidMetricError("`le` is reserved for the buckets of a histogram")
        ordered = tuple(float(b) for b in buckets)
        if not ordered or list(ordered) != sorted(set(ordered)) or math.isinf(ordered[-1]):
            raise InvalidMetricError("buckets must be increasing, distinct and finite")
        self.buckets = ordered
        self._series: dict[tuple[str, ...], _Observations] = {}

    def observe(self, value: float, **labels: object) -> None:
        key = self._key(labels)
        slot = bisect.bisect_left(self.buckets, value)  # the first bucket whose bound >= value
        with self._lock:
            found = self._series.get(key)
            if found is None:
                if len(self._series) >= self._registry.max_series():
                    self._registry.dropped += 1
                    return
                found = self._series[key] = _Observations([0] * (len(self.buckets) + 1))
            found.counts[slot] += 1
            found.total += value
            found.n += 1

    def count(self, **labels: object) -> int:
        with self._lock:
            found = self._series.get(self._key(labels))
            return found.n if found else 0

    def series(self) -> int:
        with self._lock:
            return len(self._series)

    def lines(self) -> list[str]:
        with self._lock:
            snapshot = sorted((k, list(v.counts), v.total, v.n) for k, v in self._series.items())
        out = self._header()
        bounds = [*(format_value(b) for b in self.buckets), "+Inf"]
        for key, counts, total, n in snapshot:
            running = 0
            for bound, count in zip(bounds, counts, strict=True):
                running += count  # cumulative: everything at or below this bound
                labels = _labelled(self.label_names, key, f'le="{bound}"')
                out.append(f"{self.name}_bucket{labels} {running}")
            plain = _labelled(self.label_names, key)
            out.append(f"{self.name}_sum{plain} {format_value(total)}")
            out.append(f"{self.name}_count{plain} {n}")
        return out


class Registry:
    """Every metric of one service, and the collectors that add gauges at scrape time."""

    def __init__(self, max_series: Callable[[], int] = lambda: 2000) -> None:
        self.max_series = max_series
        self.dropped = 0
        self.collector_errors = 0
        self._metrics: dict[str, _Metric] = {}
        self._collectors: list[Collector] = []
        self._lock = threading.Lock()

    def counter(self, name: str, help_text: str, labels: Sequence[str] = ()) -> Counter:
        made = self._declare(Counter, name, help_text, labels)
        assert isinstance(made, Counter)
        return made

    def gauge(self, name: str, help_text: str, labels: Sequence[str] = ()) -> Gauge:
        made = self._declare(Gauge, name, help_text, labels)
        assert isinstance(made, Gauge)
        return made

    def histogram(
        self,
        name: str,
        help_text: str,
        labels: Sequence[str] = (),
        buckets: Sequence[float] = DEFAULT_BUCKETS,
    ) -> Histogram:
        made = self._declare(Histogram, name, help_text, labels, tuple(float(b) for b in buckets))
        assert isinstance(made, Histogram)
        return made

    def _declare(
        self, kind: type[_Metric], name: str, help_text: str, labels: Sequence[str], *extra: object
    ) -> _Metric:
        with self._lock:
            have = self._metrics.get(name)
            if have is not None:
                same = (
                    type(have) is kind
                    and have.label_names == tuple(labels)
                    and (not extra or getattr(have, "buckets", ()) == extra[0])
                )
                if not same:
                    raise MetricConflictError(
                        f"{name} is already declared as a {have.kind} with labels "
                        f"{list(have.label_names)}"
                    )
                return have
            made = kind(self, name, help_text, labels, *extra)
            self._metrics[name] = made
            return made

    def collect(self, collector: Collector) -> None:
        """Add a function that returns ``Sample`` gauges when someone scrapes, for numbers that
        live somewhere else (the health of each component, a queue's length)."""
        self._collectors.append(collector)

    def series(self) -> int:
        with self._lock:
            metrics = list(self._metrics.values())
        return sum(metric.series() for metric in metrics)

    async def scrape(self) -> str:
        """The metrics and every collector's samples. A collector that fails is skipped (and
        counted): a broken gauge must not make the rest unreadable."""
        extra: list[Sample] = []
        for collector in list(self._collectors):
            try:
                produced = collector()
                if inspect.isawaitable(produced):
                    produced = await produced
                extra.extend(produced)
            except Exception:
                self.collector_errors += 1
        return self.render(extra)

    def render(self, extra: Iterable[Sample] = ()) -> str:
        with self._lock:
            metrics = list(self._metrics.values())
        out: list[str] = []
        for metric in sorted(metrics, key=lambda m: m.name):
            out.extend(metric.lines())
        out.extend(self._render_samples(extra, {m.name for m in metrics}))
        out.extend(self._own())
        return "\n".join(out) + "\n"

    def _render_samples(self, samples: Iterable[Sample], taken: set[str]) -> list[str]:
        grouped: dict[str, list[Sample]] = {}
        for sample in samples:
            if sample.name in taken or not _NAME.match(sample.name):
                self.collector_errors += 1  # it would repeat or break the exposition
                continue
            grouped.setdefault(sample.name, []).append(sample)
        out: list[str] = []
        for name in sorted(grouped):
            out += [f"# HELP {name} {_escape_help(grouped[name][0].help)}", f"# TYPE {name} gauge"]
            for sample in sorted(grouped[name], key=lambda s: sorted(s.labels.items())):
                names = sorted(sample.labels)
                values = [str(sample.labels[n]) for n in names]
                out.append(f"{name}{_labelled(names, values)} {format_value(sample.value)}")
        return out

    def _own(self) -> list[str]:
        return [
            "# HELP arche_telemetry_dropped_series_total Label sets refused at the series limit.",
            "# TYPE arche_telemetry_dropped_series_total counter",
            f"arche_telemetry_dropped_series_total {self.dropped}",
            "# HELP arche_telemetry_collector_errors_total Collectors that failed at a scrape.",
            "# TYPE arche_telemetry_collector_errors_total counter",
            f"arche_telemetry_collector_errors_total {self.collector_errors}",
        ]
