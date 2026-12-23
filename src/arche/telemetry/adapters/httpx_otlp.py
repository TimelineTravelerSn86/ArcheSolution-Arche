"""Sending an OTLP export request with httpx (already a dependency of the project)."""

from __future__ import annotations

from typing import Any

import httpx


async def post(url: str, body: dict[str, Any], headers: dict[str, str]) -> None:
    """POST ``body`` as JSON. Raises on a network error or a non-2xx answer; the exporter counts
    that as a failed batch."""
    async with httpx.AsyncClient(timeout=5.0) as client:
        reply = await client.post(url, json=body, headers=headers)
        reply.raise_for_status()
