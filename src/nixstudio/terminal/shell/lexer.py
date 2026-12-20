"""Splitting a command line into words and operators, the way a POSIX shell would.

Supported: single and double quotes, backslash escapes, ``#`` comments, ``$VAR``/``${VAR}``/
``$?`` and ``$(command)`` (expanded later, see ``expand``), and the operators ``;``, ``&&``,
``||``, ``|``, ``>`` and ``>>``. Not supported, and refused with a clear message rather than
misread: ``&`` (background jobs), ``<`` and here-documents, backticks and globs.
"""

from __future__ import annotations

from dataclasses import dataclass


class ShellSyntaxError(Exception):
    """The line cannot be understood; the message follows ``syntax error:`` in the reply."""


@dataclass(frozen=True, slots=True)
class Part:
    """A run of text inside a word. ``quote`` is ``"'"`` (literal), ``'"'`` (expanded but not
    split) or ``""`` (expanded and split)."""

    text: str
    quote: str = ""


@dataclass(frozen=True, slots=True)
class Word:
    parts: tuple[Part, ...]

    @property
    def literal(self) -> str:
        """The text as written, for messages."""
        return "".join(part.text for part in self.parts)


@dataclass(frozen=True, slots=True)
class Op:
    text: str


Token = Word | Op

OPERATORS = (";", "&&", "||", "|", ">>", ">")


def find_close(text: str, start: int) -> int:
    """The index of the ``)`` that closes the ``$(`` whose opening parenthesis is at
    ``start - 1`` (so ``start`` is the first character inside). Honours quotes and nesting."""
    depth = 1
    index = start
    while index < len(text):
        char = text[index]
        if char in "'\"":
            end = text.find(char, index + 1)
            if end == -1:
                break
            index = end
        elif char == "\\":
            index += 1
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return index
        index += 1
    raise ShellSyntaxError("unterminated $( ... )")


def tokenize(line: str) -> list[Token]:
    tokens: list[Token] = []
    parts: list[Part] = []
    buffer: list[str] = []
    index = 0

    def flush() -> None:
        if buffer:
            parts.append(Part("".join(buffer)))
            buffer.clear()

    def end_word() -> None:
        flush()
        if parts:
            tokens.append(Word(tuple(parts)))
            parts.clear()

    while index < len(line):
        char = line[index]
        if char in " \t\n":
            end_word()
            index += 1
        elif char == "#" and not buffer and not parts:
            break  # a comment runs to the end of the line
        elif char == "'":
            flush()
            end = line.find("'", index + 1)
            if end == -1:
                raise ShellSyntaxError("unterminated single quote")
            parts.append(Part(line[index + 1 : end], "'"))
            index = end + 1
        elif char == '"':
            flush()
            text, index = _double_quoted(line, index + 1)
            parts.append(Part(text, '"'))
        elif char == "\\":
            if index + 1 >= len(line):
                raise ShellSyntaxError("a backslash at the end of the line")
            flush()
            parts.append(Part(line[index + 1], "'"))
            index += 2
        elif char == "$" and line[index + 1 : index + 2] == "(":
            close = find_close(line, index + 2)
            buffer.append(line[index : close + 1])
            index = close + 1
        elif char == "`":
            raise ShellSyntaxError("backticks are not supported: use $( ... )")
        elif char == "<":
            raise ShellSyntaxError("input redirection and here-documents are not supported")
        elif char == "&" and line[index + 1 : index + 2] != "&":
            raise ShellSyntaxError("background jobs (&) are not supported")
        else:
            operator = next((op for op in OPERATORS if line.startswith(op, index)), None)
            if operator is None:
                if _is_glob(char, buffer):
                    raise ShellSyntaxError(
                        "globs (*, ? and [) are not supported: name the files, or quote the text"
                    )
                buffer.append(char)
                index += 1
            else:
                end_word()
                tokens.append(Op(operator))
                index += len(operator)
    end_word()
    return tokens


def _is_glob(char: str, before: list[str]) -> bool:
    """An unquoted character that a real shell would expand into file names (``$?`` is not one)."""
    if char in "*[":
        return True
    return char == "?" and not (before and before[-1] == "$")


def _double_quoted(line: str, start: int) -> tuple[str, int]:
    """The text of a double-quoted string (escapes resolved, ``$...`` left for expansion) and
    the index just after the closing quote."""
    out: list[str] = []
    index = start
    while index < len(line):
        char = line[index]
        if char == '"':
            return "".join(out), index + 1
        if char == "\\" and index + 1 < len(line) and line[index + 1] in '"\\$`':
            out.append("\x00" + line[index + 1] if line[index + 1] == "$" else line[index + 1])
            index += 2
        elif char == "$" and line[index + 1 : index + 2] == "(":
            close = find_close(line, index + 2)
            out.append(line[index : close + 1])
            index = close + 1
        else:
            out.append(char)
            index += 1
    raise ShellSyntaxError("unterminated double quote")
