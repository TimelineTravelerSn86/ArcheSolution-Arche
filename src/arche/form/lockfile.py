"""``arche.lock``: a system's form on disk, written to be read in a code review.

It is JSON with one rule of layout: a value that fits on the line stays on it. A changed
signature is then one changed line in a pull request, not twenty. The file carries its own
generation, so a hand edit or a half-resolved merge is refused rather than believed.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from arche.form.model import Form

FORMAT = 2  # 2: a contract served for others is recorded apart from those provided
DEFAULT_LOCK = "arche.lock"
_WIDTH = 100


class LockError(Exception):
    """The lock file cannot be read, or cannot be trusted."""


class StaleFormatError(LockError):
    """A lock written by an older Arche. Nothing is wrong with it: write it again."""


def _layout(value: object, indent: int, used: int) -> str:
    flat = json.dumps(value, ensure_ascii=False)
    if not isinstance(value, (dict, list)) or not value or indent + used + len(flat) < _WIDTH:
        return flat
    pad = " " * (indent + 2)
    if isinstance(value, dict):
        rows = [
            f"{pad}{json.dumps(key)}: {_layout(item, indent + 2, len(key) + 4)}"
            for key, item in value.items()
        ]
        return "{\n" + ",\n".join(rows) + "\n" + " " * indent + "}"
    rows = [pad + _layout(item, indent + 2, 0) for item in value]
    return "[\n" + ",\n".join(rows) + "\n" + " " * indent + "]"


def dumps(form: Form) -> str:
    document = {"format": FORMAT, "generation": form.generation, **form.to_dict()}
    return _layout(document, 0, 0) + "\n"


def loads(text: str) -> Form:
    try:
        document = json.loads(text)
        found = document["format"]
        if found != FORMAT:
            if isinstance(found, int) and found < FORMAT:
                raise StaleFormatError(
                    f"it is in format {found} and this Arche writes {FORMAT}: write it again "
                    "with `arche lock`"
                )
            raise LockError(f"lock format {found!r} is not {FORMAT}")
        form = Form.from_dict(document)
        claimed = document["generation"]
    except LockError:
        raise
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise LockError(f"not a lock file (an unresolved merge?): {error!r}") from error
    if claimed != form.generation:
        raise LockError(
            f"it was edited by hand: it names generation {claimed} but its content is "
            f"{form.generation}; write it again with `arche lock`"
        )
    return form


def read(path: Path | str) -> Form:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as error:
        raise LockError(f"cannot read {path}: {error.strerror}") from error
    try:
        return loads(text)
    except LockError as error:
        raise type(error)(f"{path}: {error}") from error


def write(form: Form, path: Path | str) -> None:
    """Replace ``path`` in one step, so an interrupted write cannot leave half a lock."""
    target = Path(path)
    draft = target.with_name(target.name + ".tmp")
    draft.write_text(dumps(form), encoding="utf-8", newline="\n")
    os.replace(draft, target)
