"""Counters, gauges and histograms, and the text they are written as."""

import asyncio
import math

import pytest

from arche.telemetry import (
    InvalidMetricError,
    MetricConflictError,
    Registry,
    Sample,
)
from arche.telemetry.metrics import format_value


def lines_of(registry, name):
    return [line for line in registry.render().splitlines() if line.startswith(name)]


# -- counters and gauges ------------------------------------------------------------------
def test_a_counter_counts_per_label_set_and_is_written_in_the_prometheus_format():
    registry = Registry()
    served = registry.counter("app_requests_total", "Requests served.", ("method", "status"))
    served.inc(method="GET", status="200")
    served.inc(2, method="GET", status="200")
    served.inc(method="POST", status="500")
    assert served.value(method="GET", status="200") == 3
    text = registry.render()
    assert "# HELP app_requests_total Requests served.\n# TYPE app_requests_total counter\n" in text
    assert 'app_requests_total{method="GET",status="200"} 3\n' in text
    assert 'app_requests_total{method="POST",status="500"} 1\n' in text
    assert text.endswith("\n")


def test_a_counter_only_goes_up():
    counter = Registry().counter("c_total", "x")
    with pytest.raises(ValueError, match="only goes up"):
        counter.inc(-1)


def test_a_gauge_goes_both_ways_and_can_be_set():
    gauge = Registry().gauge("in_flight", "x")
    gauge.inc()
    gauge.inc(4)
    gauge.dec(2)
    assert gauge.value() == 3
    gauge.set(10.5)
    assert gauge.value() == 10.5


def test_labels_must_be_exactly_the_declared_ones():
    counter = Registry().counter("c_total", "x", ("a",))
    for wrong in ({}, {"b": "1"}, {"a": "1", "b": "2"}):
        with pytest.raises(InvalidMetricError, match="takes the labels"):
            counter.inc(**wrong)


@pytest.mark.parametrize("name", ["", "1abc", "has space", "dash-ed", "ünïcode"])
def test_a_name_prometheus_would_reject_is_refused_here(name):
    with pytest.raises(InvalidMetricError, match="metric name"):
        Registry().counter(name, "x")


@pytest.mark.parametrize("label", ["", "1a", "a-b", "__reserved", "a b"])
def test_so_is_a_bad_label_name(label):
    with pytest.raises(InvalidMetricError, match="label name"):
        Registry().counter("ok_total", "x", (label,))


def test_label_values_are_escaped_so_that_a_value_cannot_break_the_text():
    counter = Registry().counter("c_total", "x", ("v",))
    counter.inc(v='a"b\\c\nd')
    assert 'c_total{v="a\\"b\\\\c\\nd"} 1' in counter._registry.render()


def test_help_text_is_escaped_too():
    registry = Registry()
    registry.counter("c_total", "line one\nline \\ two")
    assert "# HELP c_total line one\\nline \\\\ two\n" in registry.render()


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (3, "3"),
        (3.0, "3"),
        (0.25, "0.25"),
        (1e20, "1e+20"),
        (math.inf, "+Inf"),
        (-math.inf, "-Inf"),
        (math.nan, "NaN"),
    ],
)
def test_numbers_are_written_the_way_prometheus_reads_them(value, text):
    assert format_value(value) == text


# -- Proposition 12.2: declaring twice -----------------------------------------------------
def test_declaring_a_metric_again_returns_the_same_instrument():
    registry = Registry()
    first = registry.counter("c_total", "x", ("a",))
    assert registry.counter("c_total", "x", ("a",)) is first
    histogram = registry.histogram("h_seconds", "x", (), (1.0, 2.0))
    assert registry.histogram("h_seconds", "x", (), (1.0, 2.0)) is histogram


def test_declaring_it_differently_is_an_error_that_names_what_exists():
    registry = Registry()
    registry.counter("c_total", "x", ("a",))
    with pytest.raises(
        MetricConflictError, match=r"already declared as a counter with labels \['a'\]"
    ):
        registry.gauge("c_total", "x", ("a",))
    with pytest.raises(MetricConflictError):
        registry.counter("c_total", "x", ("b",))
    registry.histogram("h_seconds", "x", (), (1.0,))
    with pytest.raises(MetricConflictError):
        registry.histogram("h_seconds", "x", (), (1.0, 2.0))


# -- Proposition 12.1: bounded memory -------------------------------------------------------
def test_a_label_set_past_the_limit_is_dropped_and_counted_never_stored():
    registry = Registry(max_series=lambda: 3)
    counter = registry.counter("c_total", "x", ("who",))
    for number in range(10):
        counter.inc(who=str(number))
    assert counter.series() == 3 and registry.dropped == 7
    counter.inc(who="0")  # one that exists still counts
    assert counter.value(who="0") == 2
    assert "arche_telemetry_dropped_series_total 7" in registry.render()


def test_the_limit_holds_for_gauges_and_histograms_too():
    registry = Registry(max_series=lambda: 1)
    gauge = registry.gauge("g", "x", ("k",))
    histogram = registry.histogram("h_seconds", "x", ("k",), (1.0,))
    for key in ("a", "b"):
        gauge.set(1, k=key)
        histogram.observe(0.5, k=key)
    assert (gauge.series(), histogram.series(), registry.dropped) == (1, 1, 2)


# -- histograms: Proposition 12.3 ------------------------------------------------------------
def test_a_histogram_counts_into_cumulative_buckets_that_end_at_the_total():
    registry = Registry()
    h = registry.histogram("req_seconds", "x", ("route",), (0.1, 1.0, 10.0))
    for seconds in (0.05, 0.1, 0.5, 3.0, 99.0):
        h.observe(seconds, route="/a")
    text = registry.render()
    assert 'req_seconds_bucket{route="/a",le="0.1"} 2\n' in text  # 0.05 and 0.1 (at the bound)
    assert 'req_seconds_bucket{route="/a",le="1"} 3\n' in text
    assert 'req_seconds_bucket{route="/a",le="10"} 4\n' in text
    assert 'req_seconds_bucket{route="/a",le="+Inf"} 5\n' in text
    assert 'req_seconds_sum{route="/a"} 102.65\n' in text
    assert 'req_seconds_count{route="/a"} 5\n' in text
    assert h.count(route="/a") == 5


def test_buckets_in_every_series_are_cumulative_for_any_observations():
    registry = Registry()
    h = registry.histogram("h_seconds", "x", ("k",), (0.5, 1.0, 2.0))
    for index, value in enumerate([0.1, 0.5, 0.7, 1.0, 1.5, 2.0, 2.5, 100.0, 0.0, 0.5]):
        h.observe(value, k=str(index % 2))
    for key in ("0", "1"):
        counts = [
            int(line.rsplit(" ", 1)[1])
            for line in lines_of(registry, f'h_seconds_bucket{{k="{key}"')
        ]
        assert counts == sorted(counts) and counts[-1] == h.count(k=key)


@pytest.mark.parametrize("buckets", [(), (2.0, 1.0), (1.0, 1.0), (1.0, math.inf)])
def test_buckets_must_be_increasing_distinct_and_finite(buckets):
    with pytest.raises(InvalidMetricError, match="buckets"):
        Registry().histogram("h_seconds", "x", (), buckets)


def test_le_is_reserved_for_the_buckets():
    with pytest.raises(InvalidMetricError, match="reserved"):
        Registry().histogram("h_seconds", "x", ("le",))


# -- collectors ------------------------------------------------------------------------------
def test_collectors_add_gauges_at_scrape_time_sync_or_async():
    registry = Registry()

    def queue():
        return [Sample("app_queue_length", 4, {"name": "a"}, "Items waiting.")]

    async def component():
        return [
            Sample("app_up", 1, {"component": "db"}),
            Sample("app_up", 0, {"component": "cache"}),
        ]

    registry.collect(queue)
    registry.collect(component)
    text = asyncio.run(registry.scrape())
    assert "# HELP app_queue_length Items waiting.\n# TYPE app_queue_length gauge\n" in text
    assert 'app_queue_length{name="a"} 4\n' in text
    assert text.count("# TYPE app_up gauge") == 1  # one header for two series
    assert 'app_up{component="cache"} 0\n' in text and 'app_up{component="db"} 1\n' in text


def test_a_collector_that_fails_is_skipped_and_counted_and_the_rest_still_reads():
    registry = Registry()
    registry.counter("fine_total", "x").inc()

    def broken():
        raise RuntimeError("boom")

    registry.collect(broken)
    registry.collect(lambda: [Sample("ok_gauge", 1)])
    text = asyncio.run(registry.scrape())
    assert "fine_total 1" in text and "ok_gauge 1" in text
    assert "arche_telemetry_collector_errors_total 1" in text


def test_a_sample_that_would_repeat_or_break_the_exposition_is_refused():
    registry = Registry()
    registry.counter("taken_total", "x")
    registry.collect(lambda: [Sample("taken_total", 1), Sample("bad name", 1), Sample("fine", 1)])
    text = asyncio.run(registry.scrape())
    assert text.count("# TYPE taken_total") == 1 and "bad name" not in text and "fine 1" in text
    assert "arche_telemetry_collector_errors_total 2" in text
