"""Turning words into arguments: variables, command substitution, tilde and field splitting.

A word is a list of parts (see ``lexer``). Single-quoted parts are literal. Everything else has
``$VAR``, ``${VAR}``, ``$?`` and ``$(command)`` replaced; in an unquoted part the replacement is
then split on whitespace into separate arguments, in a double-quoted one it stays whole. A
backslash-escaped ``$`` in double quotes is kept as the marker ``\\x00$`` until here.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Mapping, Sequence

from nixstudio.terminal.shell.lexer import ShellSyntaxError, Word, find_close

Substitute = Callable[[str], Awaitable[str]]

_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
_ESCAPED_DOLLAR = "\x00$"


class _Fields:
    """Collects the arguments of one word while its parts are expanded."""

    def __init__(self) -> None:
        self.fields: list[str] = []
        self._current: list[str] = []
        self._active = False

    def literal(self, text: str) -> None:
        self._current.append(text)
        self._active = True

    def split(self, text: str) -> None:
        for chunk in re.split(r"(\s+)", text):
            if not chunk:
                continue
            if chunk.isspace():
                self.break_field()
            else:
                self._current.append(chunk)
                self._active = True

    def break_field(self) -> None:
        if self._active:
            self.fields.append("".join(self._current))
        self._current, self._active = [], False


async def _expand_text(
    text: str,
    env: Mapping[str, str],
    status: int,
    substitute: Substitute,
    emit: Callable[[str], None],
) -> None:
    """Call ``emit`` with each piece of ``text``: literal text and expansions, in order."""
    index = 0
    literal: list[str] = []

    def flush() -> None:
        if literal:
            emit("".join(literal))
            literal.clear()

    while index < len(text):
        char = text[index]
        if text.startswith(_ESCAPED_DOLLAR, index):
            literal.append("$")
            index += 2
        elif char == "$" and text.startswith("$(", index):
            close = find_close(text, index + 2)
            flush()
            emit(await substitute(text[index + 2 : close]))
            index = close + 1
        elif char == "$" and text.startswith("${", index):
            end = text.find("}", index + 2)
            name = text[index + 2 : end] if end != -1 else ""
            if end == -1 or _NAME.fullmatch(name) is None:
                raise ShellSyntaxError("bad substitution")
            flush()
            emit(env.get(name, ""))
            index = end + 1
        elif char == "$" and text.startswith("$?", index):
            flush()
            emit(str(status))
            index += 2
        elif char == "$" and (match := _NAME.match(text, index + 1)):
            flush()
            emit(env.get(match.group(), ""))
            index = match.end()
        else:
            literal.append(char)
            index += 1
    flush()


async def expand_word(
    word: Word, env: Mapping[str, str], status: int, substitute: Substitute
) -> list[str]:
    """The arguments one word stands for (none, one, or several)."""
    fields = _Fields()
    for position, part in enumerate(word.parts):
        if part.quote == "'":
            fields.literal(part.text)
            continue
        text = part.text
        if position == 0 and part.quote == "" and (text == "~" or text.startswith("~/")):
            text = env.get("HOME", "/") + text[1:]
        emit = fields.literal if part.quote == '"' else fields.split
        if part.quote == '"':
            fields.literal("")  # "" is an argument even when it expands to nothing
        await _expand_text(text, env, status, substitute, emit)
    fields.break_field()
    return fields.fields


async def expand_words(
    words: Sequence[Word], env: Mapping[str, str], status: int, substitute: Substitute
) -> list[str]:
    arguments: list[str] = []
    for word in words:
        arguments += await expand_word(word, env, status, substitute)
    return arguments


def is_assignment(word: Word) -> bool:
    """``NAME=value`` written without quotes around the name."""
    first = word.parts[0]
    return first.quote == "" and _ASSIGNMENT.match(first.text) is not None
