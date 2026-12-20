"""The diff routes: why two derivations differ, and what changed between two closures.

The answers are plain JSON (their structure is described in docs/nix-studio/step-4.md); a
derivation diff is a tree, which does not fit a flat response schema.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter

from arche.hosts.fastapi import Provide
from nixstudio.api.schemas import ClosureDiffIn, DerivationDiffIn, DiffStatusOut
from nixstudio.diff import DiffProtocol

router = APIRouter(tags=["diff"])

Service = Annotated[DiffProtocol, Provide(DiffProtocol)]


@router.get("/diff/status", response_model=DiffStatusOut, summary="What can be compared here")
async def diff_status(service: Service) -> dict[str, Any]:
    return service.status().to_dict()


@router.post(
    "/diff/derivations",
    response_model=dict[str, Any],
    summary="Why are two derivations different builds?",
    responses={
        403: {"description": "That path or installable may not be asked about."},
        413: {"description": "More derivations or bytes than the limits allow."},
        422: {"description": "Not `nix derivation show` output, or say which derivation to use."},
        503: {"description": "No nix here (paste the data, or use a sample)."},
    },
)
async def diff_derivations(body: DerivationDiffIn, service: Service) -> dict[str, Any]:
    """`a` and `b` are `nix derivation show --recursive` output (as `data`), something to ask nix
    about (`path`), or `sample:hello` / `sample:hello-patched`. The result has a `summary` (what
    changed anywhere: upgraded inputs, changed flags...) and a `root` tree: environment changes
    with colour-ready hunks, source changes, and input changes each explained by its own diff.
    A value that differs only in store-path hashes is marked `only_hashes`."""
    result = await service.derivations(
        body.a.to_spec(),
        body.b.to_spec(),
        root_a=body.root_a,
        root_b=body.root_b,
        recursive=body.recursive,
        max_depth=body.max_depth,
    )
    return result.to_dict()


@router.post(
    "/diff/closures",
    response_model=dict[str, Any],
    summary="What changed between two closures?",
    responses={
        403: {"description": "That path or installable may not be asked about."},
        422: {"description": "Not `nix path-info --json` output."},
        503: {"description": "No nix here (paste the data, or use a sample)."},
    },
)
async def diff_closures(body: ClosureDiffIn, service: Service) -> dict[str, Any]:
    """Packages added, removed, upgraded or rebuilt, with how much each moved the total size,
    biggest change first (like `nix store diff-closures`)."""
    return (await service.closures(body.a.to_spec(), body.b.to_spec())).to_dict()
