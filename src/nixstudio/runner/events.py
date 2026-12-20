"""What a streamed run reports, in order: ``RunStarted``, any number of ``RunOutput``, then
``RunFinished`` with the complete ``Execution``.

Every event has a ``name`` (what a server-sent event calls its type) and ``to_dict()`` (its
data), so the HTTP layer can send them without knowing what they are.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, ClassVar

from nixstudio.runner.models import Execution

#: ``emit(stream, text)``: how an adapter reports output while it runs. ``stream`` is "stdout"
#: or "stderr". It is cheap, never blocks, and may be called from any thread.
Emit = Callable[[str, str], None]


@dataclass(frozen=True, slots=True)
class RunStarted:
    name: ClassVar[str] = "started"
    runner: str

    def to_dict(self) -> dict[str, Any]:
        return {"runner": self.runner}


@dataclass(frozen=True, slots=True)
class RunOutput:
    name: ClassVar[str] = "output"
    stream: str
    text: str

    def to_dict(self) -> dict[str, Any]:
        return {"stream": self.stream, "text": self.text}


@dataclass(frozen=True, slots=True)
class RunFinished:
    name: ClassVar[str] = "finished"
    execution: Execution

    def to_dict(self) -> dict[str, Any]:
        return {"execution": self.execution.to_dict()}


RunEvent = RunStarted | RunOutput | RunFinished


def replay(execution: Execution) -> tuple[RunEvent, ...]:
    """The events of a run that was not streamed: its output all at once, then the end.

    For adapters that can only report when they are done, and for tests."""
    events: list[RunEvent] = [RunStarted(execution.runner)]
    if execution.stdout:
        events.append(RunOutput("stdout", execution.stdout))
    if execution.stderr:
        events.append(RunOutput("stderr", execution.stderr))
    events.append(RunFinished(execution))
    return tuple(events)
