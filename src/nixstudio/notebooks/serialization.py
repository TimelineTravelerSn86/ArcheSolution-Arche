"""The parts of a cell that live in database columns <-> JSON text.

Cells keep their output, last-run telemetry and metadata as JSON in text columns. How that JSON
looks is decided here, not in the sqlite adapter, so another storage adapter (or a migration
tool) can share it. The files people import and export are a different job, done by
``formats/``.

Reading is forgiving: a column that is not valid JSON (edited by hand, damaged) comes back
empty instead of making the whole notebook unreadable. The raw text is still in the database.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from nixstudio.notebooks.models import LastRun, Output


class JsonRowCodec:
    """Plain, compact JSON that other tools can read. Implements ``RowCodec``."""

    def dump_outputs(self, outputs: Sequence[Output]) -> str:
        return _dumps([{"stream": o.stream, "text": o.text} for o in outputs])

    def load_outputs(self, text: str | None) -> tuple[Output, ...]:
        value = _loads(text)
        if not isinstance(value, list):
            return ()
        found = []
        for item in value:
            if (
                isinstance(item, dict)
                and isinstance(item.get("stream"), str)
                and isinstance(item.get("text"), str)
            ):
                found.append(Output(item["stream"], item["text"]))
        return tuple(found)

    def dump_last_run(self, run: LastRun | None) -> str | None:
        if run is None:
            return None
        data = run.to_dict()
        data.pop("ok", None)  # derived from the other fields, so never stored
        return _dumps(data)

    def load_last_run(self, text: str | None) -> LastRun | None:
        value = _loads(text)
        if not isinstance(value, dict):
            return None
        try:
            return LastRun(**value)
        except TypeError:  # missing or unexpected fields
            return None

    def dump_metadata(self, metadata: Mapping[str, Any]) -> str:
        return _dumps(dict(metadata))

    def load_metadata(self, text: str | None) -> dict[str, Any]:
        value = _loads(text)
        return value if isinstance(value, dict) else {}


def _dumps(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _loads(text: str | None) -> Any:
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None
