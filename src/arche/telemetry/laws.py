"""What every implementation of TelemetryProtocol promises beyond its shape."""

from __future__ import annotations

from arche.core import law
from arche.telemetry.protocols import TelemetryProtocol


@law(TelemetryProtocol)
def declaring_a_metric_twice_gives_the_same_instrument(service: TelemetryProtocol) -> None:
    first = service.counter("arche_law_probe_total", "A probe.", ("kind",))
    if service.counter("arche_law_probe_total", "A probe.", ("kind",)) is not first:
        raise AssertionError("the same declaration returned a different instrument")


@law(TelemetryProtocol)
def a_span_is_a_step_of_the_trace_it_was_started_inside(service: TelemetryProtocol) -> None:
    if not service.status().enabled:
        return  # a switched-off service hands out placeholders, which promise nothing
    with service.span("arche.law.outer") as outer, service.span("arche.law.inner") as inner:
        if inner.context.trace_id != outer.context.trace_id:
            raise AssertionError("a child span started a new trace")
        if inner.context.span_id == outer.context.span_id:
            raise AssertionError("two spans share an id")
