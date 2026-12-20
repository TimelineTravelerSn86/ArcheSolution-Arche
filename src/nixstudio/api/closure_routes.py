"""The closure routes: read a closure, analyse it, inspect packages, draw it.

Thin on purpose, like the notebook routes: validate, call the service, shape the answer. Errors
become HTTP answers in ``api.handlers``. ``POST /closures`` returns an ``id``; the other routes
use it, so a closure is sent (or fetched from nix) once and then explored without resending.
Analyses are kept for ``closure_cache_ttl`` seconds; after that those routes answer 404 and the
closure is analysed again (same content, same id).
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Query, Response

from arche.hosts.fastapi import Provide
from nixstudio.api.openapi import Responses
from nixstudio.api.schemas import (
    AnalyzeIn,
    ClosureOut,
    ClosureStatusOut,
    NodeDetailOut,
    WeightsOut,
)
from nixstudio.api.support import analysis_dict
from nixstudio.closure import DIRECTIONS, ClosureProtocol

router = APIRouter(tags=["closures"])

Service = Annotated[ClosureProtocol, Provide(ClosureProtocol)]
_GONE: Responses = {
    404: {"description": "No such analysis (it expired: analyse the closure again)."},
}


@router.get("/closures/status", response_model=ClosureStatusOut, summary="What can be read here")
async def closure_status(service: Service) -> dict[str, Any]:
    """Whether nix is installed here, whether installables are allowed, which samples exist."""
    return service.status().to_dict()


@router.post(
    "/closures",
    response_model=ClosureOut,
    status_code=201,
    summary="Read and analyse a closure",
    responses={
        403: {"description": "That path or installable may not be asked about."},
        413: {"description": "More paths or bytes than the limits allow."},
        422: {"description": "Not `nix path-info --json` output, or nix refused the path."},
        503: {"description": "No nix here (paste the data, or use a sample)."},
    },
)
async def analyze_closure(body: AnalyzeIn, service: Service) -> dict[str, Any]:
    """Give the closure as `data` (the text, or the parsed JSON, of
    `nix path-info --recursive --json PATH`), or as a `path` to ask nix about (a store path, a
    symlink such as /run/current-system, or `sample:hello`, `sample:python`...). `root` narrows
    the analysis to what one package needs. `edges` is `reduced` (default: the links a drawing
    needs), `all` or `none`."""
    analysis = await service.analyze(body.to_spec(), root=body.root)
    weights = await service.weights(analysis.id)
    return analysis_dict(analysis, weights, body.edges)


@router.get(
    "/closures/{closure_id}/nodes/{node}",
    response_model=NodeDetailOut,
    summary="Inspect one package: sizes, dependencies, dependents and why it is there",
    responses=_GONE,
)
async def inspect_node(closure_id: str, node: str, service: Service) -> dict[str, Any]:
    """`node` is a package id (`<hash>-<name>`), a hash, a full name (`glibc-2.38-27`) or a plain
    name if only one package has it. `why` is a shortest chain of dependencies from a root."""
    return (await service.inspect(closure_id, node)).to_dict()


@router.get(
    "/closures/{closure_id}/mermaid",
    response_class=Response,
    summary="The closure as a Mermaid diagram",
    responses={**_GONE, 200: {"content": {"text/plain": {}}, "description": "Mermaid source."}},
)
async def closure_mermaid(
    closure_id: str,
    service: Service,
    direction: Annotated[str, Query(description=f"One of: {', '.join(DIRECTIONS)}.")] = "TD",
    limit: Annotated[int | None, Query(ge=1, description="Most packages shown.")] = None,
    reduce: Annotated[bool, Query(description="Leave out links another chain implies.")] = True,
    highlight: Annotated[str | None, Query(description="Draw the chain to this package.")] = None,
) -> Response:
    text = await service.mermaid(
        closure_id, direction=direction, limit=limit, reduce=reduce, highlight=highlight
    )
    return Response(text, media_type="text/plain; charset=utf-8")


@router.get(
    "/closures/{closure_id}/weights",
    response_model=WeightsOut,
    summary="Where the bytes are: the heaviest packages as a share of the total",
    responses=_GONE,
)
async def closure_weights(
    closure_id: str,
    service: Service,
    top: Annotated[int | None, Query(ge=1)] = None,
    by: Annotated[str, Query(description="`package`, or `pname` to add up versions.")] = "package",
) -> dict[str, Any]:
    return (await service.weights(closure_id, top=top, by=by)).to_dict()
