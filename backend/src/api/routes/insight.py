"""Insight REST routes: what a change can reach, what nothing reaches and what tests reach.

POST /spaces/{id}/impact       — change impact in one space
POST /hyperspaces/{id}/impact  — change impact in the readable member spaces
GET  /spaces/{id}/unreachable  — callables no entry point leads to
GET  /spaces/{id}/test-coverage — tests that lead to each callable
GET  /spaces/{id}/components/{name}/documents — documents linked to a component
"""

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

from ...authz import repo_access
from ...authz.startup import require_authorization
from ...service.codekb_service import CodeKBService, HyperspaceNotFoundError, SpaceNotFoundError
from ...service.insight_queries import MAX_DIFF_BYTES, ImpactRequest
from ...service.insight_reachability import DEFAULT_LIMIT
from ...service.insight_shared import LINK_BASIS
from ...service.unified_diff import DiffError
from ..auth import current_auth_context, require_current_user
from ..gates import gate_read

router = APIRouter()
hyperspace_router = APIRouter()


def _check_diff_size(body: ImpactRequest) -> None:
    if body.diff and len(body.diff.encode("utf-8")) > MAX_DIFF_BYTES:
        raise HTTPException(status_code=413, detail="The diff is larger than 2 MB.")


def _readable_members(space_ids: list[str], request: Request) -> list[str]:
    """The member spaces the caller may read; the others are only ever counted."""
    if not require_authorization():
        return space_ids
    context = current_auth_context(request)
    service = CodeKBService.instance()
    records = {space_id: service.read_status(space_id) for space_id in space_ids}
    return [
        space_id
        for space_id, record in records.items()
        if record is not None and repo_access.can_read_bool(context, record)
    ]


def _hyperspace_impact(hyperspace_id: str, body: ImpactRequest, request: Request) -> dict:
    service = CodeKBService.instance()
    config = service.read_hyperspace_config(hyperspace_id)
    if config is None:
        raise HyperspaceNotFoundError(hyperspace_id)
    members = config.get("space_ids") or []
    readable = _readable_members(members, request)
    return service.insight.impact_across(readable, body, len(members) - len(readable))


@router.post("/{space_id}/impact")
async def space_impact(
    request: Request, space_id: str, body: ImpactRequest, _authz: None = Depends(gate_read)
) -> dict:
    """What depends on the given components, files or diff."""
    require_current_user(request)
    _check_diff_size(body)
    try:
        return await asyncio.to_thread(CodeKBService.instance().insight.impact, space_id, body)
    except SpaceNotFoundError:
        raise HTTPException(status_code=404, detail=f"Space not found: {space_id}")
    except DiffError as e:
        raise HTTPException(status_code=422, detail=str(e))


@hyperspace_router.post("/{hyperspace_id}/impact")
async def hyperspace_impact(request: Request, hyperspace_id: str, body: ImpactRequest) -> dict:
    """The same over every member space the caller can read."""
    require_current_user(request)
    _check_diff_size(body)
    try:
        return await asyncio.to_thread(_hyperspace_impact, hyperspace_id, body, request)
    except HyperspaceNotFoundError:
        raise HTTPException(status_code=404, detail=f"Hyperspace not found: {hyperspace_id}")
    except DiffError as e:
        raise HTTPException(status_code=422, detail=str(e))


@router.get("/{space_id}/unreachable")
async def unreachable_components(
    request: Request,
    response: Response,
    space_id: str,
    limit: int = Query(DEFAULT_LIMIT, ge=1, le=5000),
    _authz: None = Depends(gate_read),
) -> list[dict]:
    """Callables no entry point leads to in the inferred call graph."""
    require_current_user(request)
    try:
        result = await asyncio.to_thread(
            CodeKBService.instance().insight.unreachable, space_id, limit
        )
    except SpaceNotFoundError:
        raise HTTPException(status_code=404, detail=f"Space not found: {space_id}")
    response.headers["X-CodeKB-Link-Basis"] = LINK_BASIS
    if result.truncated:
        response.headers["X-CodeKB-Truncated"] = "true"
    if result.source_unavailable:
        response.headers["X-CodeKB-Source-Unavailable"] = "true"
    if result.not_evaluated:
        response.headers["X-CodeKB-Not-Evaluated"] = ",".join(result.not_evaluated)
    return result.items


@router.get("/{space_id}/test-coverage")
async def test_coverage(
    request: Request, space_id: str, _authz: None = Depends(gate_read)
) -> dict:
    """The tests that lead to each callable in the inferred call graph."""
    require_current_user(request)
    try:
        return await asyncio.to_thread(CodeKBService.instance().insight.test_coverage, space_id)
    except SpaceNotFoundError:
        raise HTTPException(status_code=404, detail=f"Space not found: {space_id}")


@router.get("/{space_id}/components/{name}/documents")
async def component_documents(
    request: Request,
    response: Response,
    space_id: str,
    name: str,
    _authz: None = Depends(gate_read),
) -> list[dict]:
    """The documents about a code component, or the code a document is about."""
    require_current_user(request)
    try:
        links = await asyncio.to_thread(
            CodeKBService.instance().insight.document_links, space_id, name
        )
    except SpaceNotFoundError:
        raise HTTPException(status_code=404, detail=f"Space not found: {space_id}")
    if links is None:
        raise HTTPException(status_code=404, detail=f"Component not found: {name}")
    response.headers["X-CodeKB-Link-Basis"] = "names_and_routes"
    if links.source_unavailable:
        response.headers["X-CodeKB-Source-Unavailable"] = "true"
    return links.items
