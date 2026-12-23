"""Space settings REST routes.

GET /spaces/{id}/ignore-patterns  — the patterns that apply to a space, by source
PUT /spaces/{id}/ignore-patterns  — replace the space-level patterns
GET /spaces/{id}/language-patterns — the language path patterns of a space, by source
PUT /spaces/{id}/language-patterns — replace the space-level language path patterns
PUT /spaces/{id}/settings         — choose the model of a space, or clear the choice
"""

import asyncio
import json
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StringConstraints

from ...core.llm_settings import ModelNotAllowed
from ...core.path_patterns import MAX_LINE_LENGTH
from ...service.audit_log import MAX_DETAIL_BYTES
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
    InvalidLanguagePatterns,
    validate_model_choice,
    validate_space_ignore_patterns,
    validate_space_language_patterns,
)
from ..audit_changes import audited_change
from ..error_bodies import space_busy_response
from ..gates import can_write_space, gate_read, gate_write

router = APIRouter()

MAX_MODEL_ID_LENGTH = 256


class LanguagePattern(BaseModel):
    pattern: str
    language: str


class PutLanguagePatternsRequest(BaseModel):
    """Entries are checked by the service, so that each rejection names its entry and reason."""

    space: list[LanguagePattern]


class SavedLanguagePatterns(BaseModel):
    space: list[LanguagePattern]


class LanguagePatternsView(SavedLanguagePatterns):
    deployment: list[LanguagePattern]
    languages: list[str]
    editable: bool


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


class SpaceSettingsUpdate(BaseModel):
    """The settings a PUT changes; a field that is left out stays as it is, None clears it."""

    model_id: str | None = Field(default=None, max_length=MAX_MODEL_ID_LENGTH)


class SpaceModelView(BaseModel):
    model_id: str | None
    effective_model_id: str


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


@router.get("/{space_id}/language-patterns", response_model=LanguagePatternsView)
async def get_language_patterns(
    space_id: str, request: Request, _authz: None = Depends(gate_read)
) -> dict:
    """The deployment and space-level language path patterns of a space."""
    editable = await asyncio.to_thread(can_write_space, space_id, request)
    try:
        return await asyncio.to_thread(
            CodeKBService.instance().settings.language_patterns_view, space_id, editable=editable
        )
    except SpaceNotFoundError:
        raise HTTPException(status_code=404, detail=f"Space not found: {space_id}")


@router.put("/{space_id}/language-patterns", response_model=SavedLanguagePatterns)
async def put_language_patterns(
    space_id: str,
    body: PutLanguagePatternsRequest,
    request: Request,
    _authz: None = Depends(gate_write),
) -> dict | JSONResponse:
    """Replace the space-level language path patterns. They apply from the next refresh."""
    try:
        entries = validate_space_language_patterns([entry.model_dump() for entry in body.space])
    except InvalidLanguagePatterns as error:
        return JSONResponse(
            status_code=error.status_code,
            content={
                "detail": str(error),
                "invalid_entries": [
                    {"index": rejected.index, "reason": rejected.reason}
                    for rejected in error.errors
                ],
            },
        )
    settings = CodeKBService.instance().settings
    try:
        view = await asyncio.to_thread(settings.language_patterns_view, space_id, editable=True)
        async with audited_change(
            request,
            "space.settings.language_patterns",
            "space",
            space_id,
            detail=_pattern_change_detail(view["space"], entries),
        ):
            await asyncio.to_thread(settings.save_space_language_patterns, space_id, entries)
    except SpaceNotFoundError:
        raise HTTPException(status_code=404, detail=f"Space not found: {space_id}")
    except SpaceBusyError as error:
        return space_busy_response(error)
    except (SpaceLockUnavailableError, ServiceError) as error:
        raise HTTPException(status_code=error.status_code, detail=str(error))
    return {"space": entries}


def _pattern_change_detail(
    before: list[dict[str, str]], after: list[dict[str, str]]
) -> dict[str, Any]:
    """Both lists, or only their sizes when they do not fit an audit entry."""
    detail: dict[str, Any] = {"before": before, "after": after}
    if len(json.dumps(detail).encode("utf-8")) <= MAX_DETAIL_BYTES:
        return detail
    return {"before_count": len(before), "after_count": len(after)}


@router.put("/{space_id}/settings", response_model=SpaceModelView)
async def put_space_settings(
    space_id: str,
    body: SpaceSettingsUpdate,
    request: Request,
    _authz: None = Depends(gate_write),
) -> dict | JSONResponse:
    """Choose the model a space uses for its summaries from the deployment's allowed list."""
    settings = CodeKBService.instance().settings
    try:
        previous = await asyncio.to_thread(settings.model_setting, space_id)
        if "model_id" not in body.model_fields_set:
            return previous
        try:
            validate_model_choice(body.model_id)
        except ModelNotAllowed as error:
            raise HTTPException(status_code=400, detail=str(error))
        async with audited_change(
            request,
            "space.settings.model",
            "space",
            space_id,
            detail={"model_id": body.model_id, "previous": previous["model_id"]},
        ):
            return await asyncio.to_thread(settings.set_model, space_id, body.model_id)
    except SpaceNotFoundError:
        raise HTTPException(status_code=404, detail=f"Space not found: {space_id}")
    except SpaceBusyError as error:
        return space_busy_response(error)
    except (SpaceLockUnavailableError, ServiceError) as error:
        raise HTTPException(status_code=error.status_code, detail=str(error))
