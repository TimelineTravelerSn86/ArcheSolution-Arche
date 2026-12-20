"""The catalog routes: browse the curated derivations and put one into a notebook.

Thin on purpose, like the other routes: validate, call the service, shape the answer. Errors
become HTTP answers in ``api.handlers``. The literal paths (``/catalog/tags``,
``/catalog/status``) are declared before the one with a variable so they are not read as ids.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Query

from arche.hosts.fastapi import Provide
from nixstudio.api.deps import Owner
from nixstudio.api.openapi import Responses
from nixstudio.api.schemas import (
    CatalogPageOut,
    CatalogStatusOut,
    EntryOut,
    InjectIn,
    InjectionOut,
    TagOut,
)
from nixstudio.api.support import page_dict
from nixstudio.catalog import CatalogProtocol, Level, Needs

router = APIRouter(tags=["catalog"])

Service = Annotated[CatalogProtocol, Provide(CatalogProtocol)]
_NOT_FOUND: Responses = {404: {"description": "No such catalog entry."}}


@router.get("/catalog", response_model=CatalogPageOut, summary="Browse the curated derivations")
async def list_entries(
    service: Service,
    q: Annotated[str, Query(description="Every word must appear in the entry's text.")] = "",
    tag: str | None = None,
    level: Annotated[str | None, Query(description=f"One of: {', '.join(Level)}.")] = None,
    needs: Annotated[str | None, Query(description=f"One of: {', '.join(Needs)}.")] = None,
    limit: Annotated[int | None, Query(ge=1)] = None,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    """Entries, easiest first. Narrow them by words, tag, level or what they need."""
    page = service.search(q, tag=tag, level=level, needs=needs, limit=limit, offset=offset)
    return page_dict(page)


@router.get("/catalog/tags", response_model=list[TagOut], summary="Every tag, with its entries")
async def catalog_tags(service: Service) -> list[dict[str, Any]]:
    return [{"tag": t.tag, "count": t.count} for t in service.tags()]


@router.get(
    "/catalog/status", response_model=CatalogStatusOut, summary="What the catalog holds and can do"
)
async def catalog_status(service: Service) -> dict[str, Any]:
    """How many entries and tags, whether they can be put into notebooks, and how many
    evaluations the simulated runner can answer thanks to them."""
    return service.status().to_dict()


@router.get(
    "/catalog/{entry_id}",
    response_model=EntryOut,
    summary="One entry with all its cells",
    responses=_NOT_FOUND,
)
async def get_entry(entry_id: str, service: Service) -> dict[str, Any]:
    """The explanation, every cell (with the output real Nix prints, where it is the same
    everywhere) and where the entry points into the closure and diff views."""
    return service.get(entry_id).to_dict()


@router.post(
    "/catalog/{entry_id}/inject",
    response_model=InjectionOut,
    status_code=201,
    summary="Put an entry into a notebook",
    responses={
        **_NOT_FOUND,
        409: {"description": "The notebook changed since `revision` was read."},
        413: {"description": "The notebook would exceed a configured limit."},
        422: {"description": "The index is outside the notebook, or the title is not valid."},
        503: {"description": "Notebooks are not available."},
    },
)
async def inject_entry(
    entry_id: str, service: Service, owner: Owner, body: InjectIn | None = None
) -> dict[str, Any]:
    """Without `notebook_id` a new notebook is made (named by `title`); with one, the cells are
    inserted at `index` (default: the end) of that notebook. Either way it is one step: the
    notebook has all the entry's cells or none of them."""
    options = body or InjectIn()
    injection = await service.inject(
        owner,
        entry_id,
        notebook_id=options.notebook_id,
        index=options.index,
        expected_revision=options.revision,
        title=options.title,
    )
    return injection.to_dict()
