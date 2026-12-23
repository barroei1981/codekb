"""Insight REST routes: what a change can reach.

POST /spaces/{id}/impact       — change impact in one space
POST /hyperspaces/{id}/impact  — change impact in the readable member spaces
"""

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request

from ...authz import repo_access
from ...authz.startup import require_authorization
from ...service.codekb_service import CodeKBService, HyperspaceNotFoundError, SpaceNotFoundError
from ...service.insight_queries import MAX_DIFF_BYTES, ImpactRequest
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
