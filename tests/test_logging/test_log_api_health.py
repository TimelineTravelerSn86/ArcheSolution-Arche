from arche.core import Status
from arche.logging import LogApi


def test_logging_reports_ok_until_a_queued_sink_has_dropped_records():
    api = LogApi()
    assert api.health().status is Status.OK  # nothing built yet: nothing lost
    root = api.logger()
    assert api.health().status is Status.OK and api.health().data["sinks"] >= 0

    class Lossy:
        dropped = 3

        def emit(self, record): ...
        def close(self): ...

    root._hub.sinks.append(Lossy())
    report = api.health()
    assert report.status is Status.DEGRADED and report.data["dropped"] == 3
    root._hub.sinks.remove(root._hub.sinks[-1])
    api.close()
