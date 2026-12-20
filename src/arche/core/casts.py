"""Small coercion helpers for ``SettingRef`` casts. They raise ``ValueError`` on bad input,
which the settings module reports as an invalid value for that key."""

from __future__ import annotations

import math
from collections.abc import Callable


def to_bool(value: object) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def positive_int(value: object) -> int:
    number: int = int(value)  # type: ignore[call-overload]
    if number < 1:
        raise ValueError("must be at least 1")
    return number


def non_negative_int(value: object) -> int:
    number: int = int(value)  # type: ignore[call-overload]
    if number < 0:
        raise ValueError("must not be negative")
    return number


def non_negative_float(value: object) -> float:
    number = float(value)  # type: ignore[arg-type]
    if math.isnan(number) or number < 0:
        raise ValueError("must be a number that is not negative")
    return number


def positive_float(value: object) -> float:
    number = float(value)  # type: ignore[arg-type]
    if math.isnan(number) or number <= 0:
        raise ValueError("must be a number greater than 0")
    return number


def unit_float(value: object) -> float:
    number = float(value)  # type: ignore[arg-type]
    if math.isnan(number) or not 0.0 <= number <= 1.0:
        raise ValueError("must be between 0 and 1")
    return number


def one_of(*names: str) -> Callable[[object], str]:
    allowed = tuple(names)

    def cast(value: object) -> str:
        text = str(value).strip().lower()
        if text not in allowed:
            raise ValueError(f"must be one of: {', '.join(allowed)}")
        return text

    return cast
