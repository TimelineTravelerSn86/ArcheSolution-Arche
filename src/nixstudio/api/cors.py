"""Letting the browser app, served from another origin, call the API with its cookie."""

from __future__ import annotations

from collections.abc import Sequence

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from arche.hosts.asgi import REQUEST_ID_HEADER

#: Response headers a script is allowed to read (the browser hides the rest from it).
EXPOSED_HEADERS = [
    REQUEST_ID_HEADER,
    "X-Current-Revision",
    "Retry-After",
    "Content-Disposition",
]
METHODS = ["GET", "POST", "PATCH", "PUT", "DELETE", "OPTIONS"]


def install_cors(app: FastAPI, origins: Sequence[str]) -> None:
    """Allow ``origins`` (never ``*``: a cookie is only sent to a named origin). Pre-flight
    requests are answered here, before anything else looks at them."""
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(origins),
        allow_credentials=True,
        allow_methods=METHODS,
        allow_headers=["*"],
        expose_headers=EXPOSED_HEADERS,
        max_age=600,
    )
