"""The contracts of arche.telemetry: what other modules may depend on."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Protocol, runtime_checkable

from arche.telemetry.metrics import DEFAULT_BUCKETS, Collector, Counter, Gauge, Histogram
from arche.telemetry.models import Exposure, SpanContext, TelemetryStatus
from arche.telemetry.tracing import NullSpan, Span, SpanSink


@runtime_checkable
class TelemetryProtocol(Protocol):
    """Metrics and traces for whatever runs in this process."""

    # -- metrics ----------------------------------------------------------------------
    def counter(self, name: str, help_text: str, labels: Sequence[str] = ()) -> Counter:
        """A number that only goes up. Declaring the same one again returns it."""
        ...

    def gauge(self, name: str, help_text: str, labels: Sequence[str] = ()) -> Gauge: ...

    def histogram(
        self,
        name: str,
        help_text: str,
        labels: Sequence[str] = (),
        buckets: Sequence[float] = DEFAULT_BUCKETS,
    ) -> Histogram: ...

    def collect(self, collector: Collector) -> None:
        """Add a function (sync or async) that returns ``Sample`` gauges at each scrape."""
        ...

    async def scrape(self) -> str:
        """Every metric in the Prometheus text format."""
        ...

    # -- traces -----------------------------------------------------------------------
    def span(
        self,
        name: str,
        *,
        kind: str = "internal",
        parent: SpanContext | None = None,
        **attributes: Any,
    ) -> Span | NullSpan:
        """``with telemetry.span("name", key=value):`` starts a step of the current trace (or a
        new trace, or one continued from ``parent``) and ends it when the block ends."""
        ...

    def continue_trace(self, traceparent: str | None) -> SpanContext | None:
        """The context a ``traceparent`` header carries, None when absent or malformed."""
        ...

    def current(self) -> SpanContext | None:
        """The context of the span this code is running inside, if any."""
        ...

    def add_sink(self, sink: SpanSink) -> None: ...

    def exposure(self) -> Exposure:
        """Where and how the metrics are to be served (what an HTTP host needs to know)."""
        ...

    def status(self) -> TelemetryStatus: ...


@runtime_checkable
class TelemetrySettings(Protocol):
    """The settings this module reserves (missing keys fall back to ``TelemetryConfig``)."""

    @property
    def telemetry_enabled(self) -> bool: ...

    @property
    def telemetry_service_name(self) -> str: ...

    @property
    def telemetry_metrics_path(self) -> str: ...

    @property
    def telemetry_metrics_token(self) -> str: ...

    @property
    def telemetry_max_series(self) -> int: ...

    @property
    def telemetry_trace_sample(self) -> float: ...

    @property
    def telemetry_otlp_endpoint(self) -> str: ...

    @property
    def telemetry_otlp_credentials(self) -> str: ...

    @property
    def telemetry_otlp_interval(self) -> float: ...

    @property
    def telemetry_otlp_queue(self) -> int: ...
