"""arche.telemetry: see what a running system is doing. Metrics (Prometheus text format) and
traces (W3C trace context, exported over OTLP/HTTP), with no third-party library."""

from arche.telemetry import laws
from arche.telemetry._meta import NAME, VERSION
from arche.telemetry.api import TelemetryApi
from arche.telemetry.errors import InvalidMetricError, MetricConflictError, TelemetryError
from arche.telemetry.metrics import DEFAULT_BUCKETS, Counter, Gauge, Histogram, Registry
from arche.telemetry.middleware import TelemetryMiddleware, route_template
from arche.telemetry.models import Exposure, Sample, SpanContext, SpanData, TelemetryStatus
from arche.telemetry.properties import TelemetryConfig
from arche.telemetry.protocols import TelemetryProtocol, TelemetrySettings
from arche.telemetry.service import TelemetryService
from arche.telemetry.tracing import (
    NullSpan,
    OtlpExporter,
    Span,
    SpanSink,
    current_span,
    otlp_payload,
    parse_traceparent,
)

__version__ = VERSION

__all__ = [
    "DEFAULT_BUCKETS",
    "NAME",
    "Counter",
    "Exposure",
    "Gauge",
    "Histogram",
    "InvalidMetricError",
    "MetricConflictError",
    "NullSpan",
    "OtlpExporter",
    "Registry",
    "Sample",
    "Span",
    "SpanContext",
    "SpanData",
    "SpanSink",
    "TelemetryApi",
    "TelemetryConfig",
    "TelemetryError",
    "TelemetryMiddleware",
    "TelemetryProtocol",
    "TelemetryService",
    "TelemetrySettings",
    "TelemetryStatus",
    "current_span",
    "laws",
    "otlp_payload",
    "parse_traceparent",
    "route_template",
]
