"""Severity levels."""

from __future__ import annotations

from enum import IntEnum


class Level(IntEnum):
    TRACE = 5
    DEBUG = 10
    INFO = 20
    WARNING = 30
    ERROR = 40
    CRITICAL = 50

    @classmethod
    def parse(cls, value: Level | int | str) -> Level:
        """Accept a Level, a name ("info", "WARN") or a number (stdlib-compatible)."""
        if isinstance(value, cls):
            return value
        if isinstance(value, str):
            key = value.strip().upper()
            key = {"WARN": "WARNING", "FATAL": "CRITICAL"}.get(key, key)
            if key in cls.__members__:
                return cls[key]
            if key.isdigit():
                return cls.from_number(int(key))
            raise ValueError(f"unknown log level: {value!r}")
        return cls.from_number(int(value))

    @classmethod
    def from_number(cls, number: int) -> Level:
        """Highest level not above ``number``; anything below TRACE maps to TRACE."""
        chosen = cls.TRACE
        for level in cls:
            if level <= number:
                chosen = level
        return chosen


LevelLike = Level | int | str
