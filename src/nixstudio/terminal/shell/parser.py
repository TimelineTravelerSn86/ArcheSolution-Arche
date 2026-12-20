"""From tokens to a tree: command lists joined by ``;``, ``&&`` and ``||``, each a pipeline of
stages, each stage a command with at most one output redirection."""

from __future__ import annotations

from dataclasses import dataclass

from nixstudio.terminal.shell.lexer import Op, ShellSyntaxError, Token, Word


@dataclass(frozen=True, slots=True)
class Stage:
    words: tuple[Word, ...]
    redirect: tuple[Word, bool] | None  # (target, append)


@dataclass(frozen=True, slots=True)
class Segment:
    operator: str | None  # what joins it to the one before: ";", "&&", "||" (None for the first)
    stages: tuple[Stage, ...]


def parse(tokens: list[Token]) -> list[Segment]:
    segments: list[Segment] = []
    stages: list[Stage] = []
    words: list[Word] = []
    redirect: tuple[Word, bool] | None = None
    expecting: bool | None = None  # a redirection waits for its target (True = append)
    operator: str | None = None

    def end_stage(near: str) -> None:
        nonlocal words, redirect
        if not words:
            raise ShellSyntaxError(f"unexpected '{near}'")
        stages.append(Stage(tuple(words), redirect))
        words, redirect = [], None

    for token in tokens:
        if isinstance(token, Word):
            if expecting is not None:
                redirect, expecting = (token, expecting), None
            else:
                words.append(token)
            continue
        text = token.text
        if text in (">", ">>"):
            if expecting is not None or redirect is not None:
                raise ShellSyntaxError("only one output redirection per command is supported")
            expecting = text == ">>"
            continue
        if expecting is not None:
            raise ShellSyntaxError(f"expected a file name before '{text}'")
        end_stage(text)
        if text == "|":
            continue
        segments.append(Segment(operator, tuple(stages)))
        stages, operator = [], text
    if expecting is not None:
        raise ShellSyntaxError("expected a file name after the redirection")
    if redirect is not None and not words:
        raise ShellSyntaxError("a redirection needs a command")
    if words:
        end_stage("end of line")
    elif stages:
        raise ShellSyntaxError("a pipe has nothing after it")
    if stages:
        segments.append(Segment(operator, tuple(stages)))
    elif operator in ("&&", "||"):
        raise ShellSyntaxError(f"nothing follows '{operator}'")
    return segments


__all__ = ["Op", "Segment", "Stage", "parse"]
