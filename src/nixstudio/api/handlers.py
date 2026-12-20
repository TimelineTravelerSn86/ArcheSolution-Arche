"""One exception handler for every domain error, so routes need no try/except."""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from nixstudio.api.errors import HANDLED, http_error_for


async def domain_error_handler(request: Request, error: Exception) -> JSONResponse:
    status, detail, headers = http_error_for(error)
    return JSONResponse({"detail": detail}, status_code=status, headers=headers)


def install_error_handlers(app: FastAPI) -> None:
    for kind in HANDLED:
        app.add_exception_handler(kind, domain_error_handler)
