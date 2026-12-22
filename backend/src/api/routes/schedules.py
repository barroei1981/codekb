"""Refresh schedule REST routes.

PUT    /spaces/{id}/schedule   — set the schedule on which a space is refreshed
DELETE /spaces/{id}/schedule   — remove it
"""

import asyncio
from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, model_validator

from ...service.codekb_service import CodeKBService
from ...service.errors import (
    ServiceError,
    SpaceBusyError,
    SpaceLockUnavailableError,
    SpaceNotFoundError,
)
from ...service.refresh_schedules import RefreshSchedule
from ..audit_changes import audited_change
from ..auth import require_current_user
from ..error_bodies import space_busy_response
from ..gates import gate_write

router = APIRouter()


class ScheduleRequest(BaseModel):
    """When to refresh: daily, or weekly on ``weekday`` (Monday is 0), at ``time_utc``."""

    frequency: Literal["daily", "weekly"]
    time_utc: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    weekday: int | None = Field(default=None, ge=0, le=6)

    @model_validator(mode="after")
    def weekday_belongs_to_weekly(self) -> "ScheduleRequest":
        if (self.frequency == "weekly") != (self.weekday is not None):
            raise ValueError("weekday is required for a weekly schedule and not allowed otherwise")
        return self


class ScheduleResponse(BaseModel):
    space_id: str
    refresh_schedule: dict[str, Any]


@router.put("/{space_id}/schedule", response_model=ScheduleResponse)
async def set_schedule(
    space_id: str, body: ScheduleRequest, request: Request, _authz: None = Depends(gate_write)
) -> ScheduleResponse | JSONResponse:
    """Refresh a Git-sourced space on a schedule, as the user who sets it."""
    user = require_current_user(request)
    schedule = RefreshSchedule(
        body.frequency,
        body.time_utc,
        body.weekday,
        user.email,
        datetime.now(timezone.utc).isoformat(),
    )
    try:
        async with audited_change(
            request,
            "space.schedule.set",
            "space",
            space_id,
            detail={
                "frequency": body.frequency,
                "time_utc": body.time_utc,
                "weekday": body.weekday,
            },
        ):
            await asyncio.to_thread(
                CodeKBService.instance().schedules.set, space_id, schedule, user.sub
            )
    except SpaceNotFoundError:
        raise HTTPException(status_code=404, detail=f"Space not found: {space_id}")
    except SpaceBusyError as error:
        return space_busy_response(error)
    except (SpaceLockUnavailableError, ServiceError) as error:
        raise HTTPException(status_code=error.status_code, detail=str(error))
    return ScheduleResponse(space_id=space_id, refresh_schedule=schedule.to_json())


@router.delete("/{space_id}/schedule", status_code=204, response_model=None)
async def remove_schedule(
    space_id: str, request: Request, _authz: None = Depends(gate_write)
) -> Response | JSONResponse:
    """Stop refreshing a space on a schedule. Removing a schedule that is not set succeeds."""
    require_current_user(request)
    try:
        async with audited_change(request, "space.schedule.remove", "space", space_id):
            await asyncio.to_thread(CodeKBService.instance().schedules.remove, space_id)
    except SpaceBusyError as error:
        return space_busy_response(error)
    except (SpaceLockUnavailableError, ServiceError) as error:
        raise HTTPException(status_code=error.status_code, detail=str(error))
    return Response(status_code=204)
