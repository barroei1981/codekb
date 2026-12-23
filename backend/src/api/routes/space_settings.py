"""Space settings REST routes.

GET /spaces/{id}/ignore-patterns  — the patterns that apply to a space, by source
PUT /spaces/{id}/ignore-patterns  — replace the space-level patterns
"""

import asyncio
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StringConstraints

from ...core.path_patterns import MAX_LINE_LENGTH
from ...service.codekb_service import CodeKBService
from ...service.errors import (
    ServiceError,
    SpaceBusyError,
    SpaceLockUnavailableError,
    SpaceNotFoundError,
)
from ...service.space_settings import (
    MAX_SPACE_PATTERNS,
    InvalidIgnorePatterns,
    validate_space_ignore_patterns,
)
from ..audit_changes import audited_change
from ..error_bodies import space_busy_response
from ..gates import can_write_space, gate_read, gate_write

router = APIRouter()


class IgnorePatternsView(BaseModel):
    deployment: list[str]
    repository: list[str]
    space: list[str]
    editable: bool
    applies_from: Literal["next_refresh"]


class PutIgnorePatternsRequest(BaseModel):
    space: list[Annotated[str, StringConstraints(max_length=MAX_LINE_LENGTH)]] = Field(
        max_length=MAX_SPACE_PATTERNS
    )


@router.get("/{space_id}/ignore-patterns", response_model=IgnorePatternsView)
async def get_ignore_patterns(
    space_id: str, request: Request, _authz: None = Depends(gate_read)
) -> dict:
    """The deployment, repository and space-level ignore patterns of a space."""
    editable = await asyncio.to_thread(can_write_space, space_id, request)
    try:
        return await asyncio.to_thread(
            CodeKBService.instance().settings.ignore_patterns_view, space_id, editable=editable
        )
    except SpaceNotFoundError:
        raise HTTPException(status_code=404, detail=f"Space not found: {space_id}")


@router.put("/{space_id}/ignore-patterns", response_model=IgnorePatternsView)
async def put_ignore_patterns(
    space_id: str,
    body: PutIgnorePatternsRequest,
    request: Request,
    _authz: None = Depends(gate_write),
) -> dict | JSONResponse:
    """Replace the space-level patterns. They apply from the next refresh."""
    try:
        patterns = validate_space_ignore_patterns(body.space)
    except InvalidIgnorePatterns as error:
        return JSONResponse(
            status_code=error.status_code,
            content={
                "detail": str(error),
                "invalid_lines": [
                    {"line": rejected.line, "reason": rejected.reason} for rejected in error.errors
                ],
            },
        )
    service = CodeKBService.instance()
    try:
        async with audited_change(
            request,
            "space.settings.ignore_patterns",
            "space",
            space_id,
            detail={"count": len(patterns)},
        ):
            await asyncio.to_thread(service.settings.save_space_ignore_patterns, space_id, patterns)
    except SpaceNotFoundError:
        raise HTTPException(status_code=404, detail=f"Space not found: {space_id}")
    except SpaceBusyError as error:
        return space_busy_response(error)
    except (SpaceLockUnavailableError, ServiceError) as error:
        raise HTTPException(status_code=error.status_code, detail=str(error))
    return await asyncio.to_thread(service.settings.ignore_patterns_view, space_id, editable=True)
