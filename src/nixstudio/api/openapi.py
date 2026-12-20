"""Typing for the OpenAPI ``responses=`` tables of the routes."""

from __future__ import annotations

from typing import Any

type Responses = dict[int | str, dict[str, Any]]
