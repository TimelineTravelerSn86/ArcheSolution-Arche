"""Plain data of arche.telemetry."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class Sample:
    """One value computed at the moment of a scrape (see ``TelemetryProtocol.collect``): a gauge
    that is read from somewhere else rather than kept up to date."""

    name: str
    value: float
    labels: Mapping[str, str] = field(default_factory=dict)
    help: str = ""


@dataclass(frozen=True, slots=True)
class Exposure:
    """How the metrics endpoint is to behave right now (settings are read live)."""

    enabled: bool
    path: str  # empty: not served
    token: str  # empty: open


@dataclass(frozen=True, slots=True)
class SpanContext:
    """What identifies a span across processes (the W3C ``traceparent``)."""

    trace_id: str  # 32 lower-case hex digits
    span_id: str  # 16 lower-case hex digits
    sampled: bool

    def traceparent(self) -> str:
        return f"00-{self.trace_id}-{self.span_id}-{'01' if self.sampled else '00'}"


@dataclass(frozen=True, slots=True)
class SpanData:
    """A finished span, as handed to the sinks."""

    name: str
    kind: str  # internal, server, client
    trace_id: str
    span_id: str
    parent_id: str | None
    start_ns: int
    end_ns: int
    attributes: Mapping[str, Any]
    status: str = "unset"  # unset or error
    status_message: str = ""

    @property
    def duration_ms(self) -> float:
        return (self.end_ns - self.start_ns) / 1_000_000


@dataclass(frozen=True, slots=True)
class TelemetryStatus:
    enabled: bool
    series: int  # label sets kept across all metrics
    dropped_series: int  # label sets refused because a metric was at its limit
    collector_errors: int
    spans_recorded: int
    spans_unsampled: int
    exporter: str  # "otlp" or "none"
    exported: int
    export_failures: int
    export_dropped: int  # spans lost because the queue was full or a send failed
    last_error: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "series": self.series,
            "dropped_series": self.dropped_series,
            "collector_errors": self.collector_errors,
            "spans_recorded": self.spans_recorded,
            "spans_unsampled": self.spans_unsampled,
            "exporter": self.exporter,
            "exported": self.exported,
            "export_failures": self.export_failures,
            "export_dropped": self.export_dropped,
            "last_error": self.last_error,
        }
