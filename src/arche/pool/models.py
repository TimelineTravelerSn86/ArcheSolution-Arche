"""Plain data the pool passes around."""

from __future__ import annotations

import enum
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from arche.pool.protocols import BackoffStrategy


class Lane(enum.StrEnum):
    """Where a task runs: a worker thread, or the pool's private event loop."""

    THREAD = "thread"
    ASYNC = "async"


class TaskState(enum.StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"


class EventKind(enum.StrEnum):
    QUEUED = "queued"
    STARTED = "started"
    RETRY = "retry"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMEOUT = "timeout"
    REJECTED = "rejected"


FINAL_EVENTS = frozenset(
    {EventKind.SUCCEEDED, EventKind.FAILED, EventKind.CANCELLED, EventKind.TIMEOUT}
)


@dataclass(frozen=True, slots=True)
class TaskInfo:
    """A snapshot of one task. Times are wall-clock seconds since the epoch."""

    id: int
    name: str
    lane: Lane
    state: TaskState
    attempts: int
    submitted_at: float
    started_at: float | None
    finished_at: float | None
    error: str | None

    @property
    def duration(self) -> float | None:
        if self.started_at is None or self.finished_at is None:
            return None
        return self.finished_at - self.started_at

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["lane"], data["state"] = str(self.lane), str(self.state)
        return data


@dataclass(frozen=True, slots=True)
class TaskEvent:
    """Something that happened to a task. ``info`` is set on final events."""

    kind: EventKind
    task_id: int
    name: str
    lane: Lane
    attempt: int
    timestamp: float
    duration: float | None = None
    delay: float | None = None
    error: BaseException | None = None
    info: TaskInfo | None = None


@dataclass(frozen=True, slots=True)
class PoolStats:
    """Counters since the pool was created, plus what is happening right now."""

    submitted: int
    started: int
    succeeded: int
    failed: int
    cancelled: int
    timed_out: int
    retried: int
    rejected: int
    pending_threads: int
    pending_async: int
    running_threads: int
    running_async: int
    workers: int
    closed: bool

    @property
    def pending(self) -> int:
        return self.pending_threads + self.pending_async

    @property
    def running(self) -> int:
        return self.running_threads + self.running_async

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class TaskOptions:
    """Per-task overrides. ``None`` means "use the pool's setting"; ``timeout=0`` means none."""

    name: str | None = None
    timeout: float | None = None
    retries: int | None = None
    retry_on: tuple[type[BaseException], ...] | None = None
    backoff: BackoffStrategy | None = None
    lane: Lane | None = None

    def __post_init__(self) -> None:
        if self.timeout is not None and not self.timeout >= 0:
            raise ValueError("timeout must be a number that is not negative")
        if self.retries is not None and self.retries < 0:
            raise ValueError("retries must not be negative")
