"""A ``.env`` file: ``ARCHE_LOG_LEVEL=debug`` lines, same keys as the environment."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from arche.settings.errors import SettingsSourceError
from arche.settings.sources.base import strip_prefix

_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\"}


def _parse_value(raw: str) -> str:
    if raw[:1] in {'"', "'"}:
        quote = raw[0]
        out: list[str] = []
        index = 1
        while index < len(raw):
            char = raw[index]
            if char == "\\" and quote == '"' and index + 1 < len(raw):
                following = raw[index + 1]
                out.append(_ESCAPES.get(following, "\\" + following))
                index += 2
                continue
            if char == quote:
                return "".join(out)
            out.append(char)
            index += 1
        return raw[1:]  # unterminated quote: keep the text as written
    for index, char in enumerate(raw):
        if char == "#" and (index == 0 or raw[index - 1].isspace()):
            return raw[:index].rstrip()
    return raw


def parse_dotenv(text: str) -> dict[str, str]:
    """``KEY=value`` lines; ``#`` comments, ``export`` prefix, single or double quotes.

    Double-quoted values understand backslash escapes (newline, tab, quote, backslash).
    Values do not span lines.
    """
    values: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        name, separator, rest = line.partition("=")
        name = name.strip()
        if separator and name:
            values[name] = _parse_value(rest.strip())
    return values


class DotenvSource:
    """Keys carrying ``prefix`` are read; other lines in the file are ignored."""

    def __init__(
        self,
        path: str | Path,
        prefix: str = "ARCHE_",
        *,
        required: bool = False,
        name: str | None = None,
    ) -> None:
        self._path = Path(path)
        self._prefix = prefix
        self._required = required
        self.name = name or f"dotenv:{self._path.name}"

    def load(self) -> Mapping[str, object]:
        try:
            text = self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            if self._required:
                raise SettingsSourceError(self.name, f"{self._path} does not exist") from None
            return {}
        except OSError as exc:
            raise SettingsSourceError(self.name, f"cannot read {self._path}: {exc}") from exc
        return dict(strip_prefix(parse_dotenv(text).items(), self._prefix))
