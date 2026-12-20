"""A shared vocabulary for "is this module working?"."""

from __future__ import annotations

import enum
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any


class Status(enum.StrEnum):
    OK = "ok"
    DEGRADED = "degraded"
    DOWN = "down"

    @property
    def severity(self) -> int:
        return {"ok": 0, "degraded": 1, "down": 2}[self.value]


@dataclass(frozen=True, slots=True)
class Health:
    status: Status = Status.OK
    detail: str = ""
    data: Mapping[str, object] = field(default_factory=dict)

    @classmethod
    def ok(cls, detail: str = "", **data: object) -> Health:
        return cls(Status.OK, detail, data)

    @classmethod
    def degraded(cls, detail: str = "", **data: object) -> Health:
        return cls(Status.DEGRADED, detail, data)

    @classmethod
    def down(cls, detail: str = "", **data: object) -> Health:
        return cls(Status.DOWN, detail, data)

    def to_dict(self) -> dict[str, Any]:
        return {"status": str(self.status), "detail": self.detail, "data": dict(self.data)}


def worst(statuses: Iterable[Status]) -> Status:
    """The most severe of ``statuses`` (``OK`` for none)."""
    return max(statuses, key=lambda status: status.severity, default=Status.OK)
