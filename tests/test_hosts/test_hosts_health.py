from arche.core import Health, Status
from arche.engine import EngineState, HealthReport
from arche.hosts.health import health_payload


def report(status, state=EngineState.STARTED, **components):
    return HealthReport(status, state, components)


def test_ok_and_degraded_still_serve_and_down_answers_503():
    assert health_payload(report(Status.OK))[0] == 200
    assert health_payload(report(Status.DEGRADED))[0] == 200
    assert health_payload(report(Status.DOWN))[0] == 503


def test_the_body_is_the_full_report():
    code, body = health_payload(
        report(Status.DEGRADED, redis=Health.degraded("slow", latency_ms=90))
    )
    assert code == 200 and body["status"] == "degraded" and body["state"] == "started"
    assert body["components"]["redis"] == {
        "status": "degraded",
        "detail": "slow",
        "data": {"latency_ms": 90},
    }
