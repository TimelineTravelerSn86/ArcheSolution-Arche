"""A small POSIX-style shell language: lexer, parser and word expansion.

Running a parsed line is the interpreter's job (``nixstudio.terminal.interpreter``): it is the
part that knows about commands and the machine, which the language itself does not.
"""

from nixstudio.terminal.shell.expand import expand_word, expand_words, is_assignment
from nixstudio.terminal.shell.lexer import Op, Part, ShellSyntaxError, Token, Word, tokenize
from nixstudio.terminal.shell.parser import Segment, Stage, parse

__all__ = [
    "Op",
    "Part",
    "Segment",
    "ShellSyntaxError",
    "Stage",
    "Token",
    "Word",
    "expand_word",
    "expand_words",
    "is_assignment",
    "parse",
    "tokenize",
]
