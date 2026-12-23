"""Failures of arche.telemetry: catch TelemetryError to catch them all."""

from __future__ import annotations


class TelemetryError(Exception):
    """Base class of every error raised by arche.telemetry."""


class InvalidMetricError(TelemetryError, ValueError):
    """A metric or label name that Prometheus would not accept, or labels that do not match."""


class MetricConflictError(TelemetryError):
    """A metric name asked for again as something else (another kind, other labels or buckets)."""
