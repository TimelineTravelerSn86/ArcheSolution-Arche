"""What arche.telemetry does: one registry of metrics and one tracer, per process.

Propositions 12.1 to 12.3 (metrics) are in ``metrics``, 12.4 to 12.6 (traces) in ``tracing``.
"""

from __future__ import annotations

import random
import threading
from collections.abc import Callable, Sequence
from typing import Any

from arche.core import DeferredLogger, LogTarget
from arche.telemetry._meta import VERSION
from arche.telemetry.metrics import DEFAULT_BUCKETS, Collector, Counter, Gauge, Histogram, Registry
from arche.telemetry.models import Exposure, SpanContext, SpanData, TelemetryStatus
from arche.telemetry.properties import TelemetryConfig
from arche.telemetry.tracing import (
    NullSpan,
    OtlpExporter,
    Post,
    Span,
    SpanSink,
    current_span,
    new_span_id,
    new_trace_id,
    parse_traceparent,
)


class TelemetryService:
    def __init__(
        self,
        config: TelemetryConfig,
        *,
        random_source: Callable[[], float] = random.random,
        post: Post | None = None,
    ) -> None:
        self._config = config
        self._log = DeferredLogger()
        self._random = random_source
        self._lock = threading.Lock()
        self._sinks: list[SpanSink] = []
        self._recorded = self._unsampled = 0
        self._registry = Registry(max_series=lambda: config.max_series)
        exporter_options: dict[str, Any] = {} if post is None else {"post": post}
        self._exporter = OtlpExporter(
            endpoint=lambda: config.otlp_endpoint,
            headers=lambda: config.otlp_credentials,
            service=lambda: config.service_name,
            version=VERSION,
            queue_size=lambda: config.otlp_queue,
            interval=lambda: config.otlp_interval,
            **exporter_options,
        )
        self._sinks.append(self._exporter)

    def attach_logger(self, logger: LogTarget) -> None:
        self._log.attach(logger)

    @property
    def enabled(self) -> bool:
        return bool(self._config.enabled)

    # -- metrics ----------------------------------------------------------------------
    def counter(self, name: str, help_text: str, labels: Sequence[str] = ()) -> Counter:
        return self._registry.counter(name, help_text, labels)

    def gauge(self, name: str, help_text: str, labels: Sequence[str] = ()) -> Gauge:
        return self._registry.gauge(name, help_text, labels)

    def histogram(
        self,
        name: str,
        help_text: str,
        labels: Sequence[str] = (),
        buckets: Sequence[float] = DEFAULT_BUCKETS,
    ) -> Histogram:
        return self._registry.histogram(name, help_text, labels, buckets)

    def collect(self, collector: Collector) -> None:
        self._registry.collect(collector)

    async def scrape(self) -> str:
        return await self._registry.scrape()

    # -- traces -----------------------------------------------------------------------
    def span(
        self,
        name: str,
        *,
        kind: str = "internal",
        parent: SpanContext | None = None,
        **attributes: Any,
    ) -> Span | NullSpan:
        if not self.enabled:
            return NullSpan()
        local = current_span()
        if parent is None and local is not None:
            parent = local.context
        if parent is None:  # a new trace: decide once, here, whether it is recorded
            sampled = self._random() < self._config.trace_sample
            context = SpanContext(new_trace_id(), new_span_id(), sampled)
            parent_id = None
        else:  # a step of an existing one: it follows what that one decided
            context = SpanContext(parent.trace_id, new_span_id(), parent.sampled)
            parent_id = parent.span_id
        if not context.sampled:
            with self._lock:
                self._unsampled += 1
        return Span(
            name,
            kind=kind,
            context=context,
            parent_id=parent_id,
            recording=context.sampled,
            attributes=attributes,
            finish=self._finish,
        )

    def continue_trace(self, traceparent: str | None) -> SpanContext | None:
        return parse_traceparent(traceparent)

    def current(self) -> SpanContext | None:
        span = current_span()
        return span.context if span is not None else None

    def add_sink(self, sink: SpanSink) -> None:
        self._sinks.append(sink)

    def exposure(self) -> Exposure:
        config = self._config
        return Exposure(self.enabled, config.metrics_path, config.metrics_token)

    def _finish(self, span: SpanData) -> None:
        """Hand a finished span to every sink. Never raises (Proposition 12.6)."""
        with self._lock:
            self._recorded += 1
        for sink in list(self._sinks):
            try:
                sink.emit(span)
            except Exception:
                self._log.debug("a span sink failed", sink=type(sink).__name__)
        self._log.debug(
            "span",
            name=span.name,
            trace_id=span.trace_id,
            span_id=span.span_id,
            parent_id=span.parent_id,
            duration_ms=round(span.duration_ms, 3),
            status=span.status,
        )

    # -- lifecycle --------------------------------------------------------------------
    def announce(self) -> None:
        self._log.info(
            "telemetry ready",
            enabled=self.enabled,
            metrics_path=self._config.metrics_path or None,
            metrics_protected=bool(self._config.metrics_token),
            trace_sample=self._config.trace_sample,
            exporter="otlp" if self._exporter.configured else "none",
        )
        if self.enabled and self._config.metrics_path and not self._config.metrics_token:
            self._log.info(
                "metrics are served without a token; set telemetry_metrics_token if this "
                "server can be reached by anyone you do not trust"
            )

    def begin_export(self) -> None:
        self._exporter.start()

    async def end_export(self) -> None:
        await self._exporter.stop()

    def status(self) -> TelemetryStatus:
        exporter = self._exporter
        with self._lock:
            recorded = self._recorded
        return TelemetryStatus(
            enabled=self.enabled,
            series=self._registry.series(),
            dropped_series=self._registry.dropped,
            collector_errors=self._registry.collector_errors,
            spans_recorded=recorded,
            spans_unsampled=self._unsampled,
            exporter="otlp" if exporter.configured else "none",
            exported=exporter.exported,
            export_failures=exporter.failures,
            export_dropped=exporter.dropped,
            last_error=exporter.last_error,
        )
