"""Run control REST routes.

POST   /spaces/{id}/stop   — ask the running analysis or refresh of a space to stop
"""

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel

from ...service.codekb_service import CodeKBService, SpaceNotFoundError
from ...service.errors import SpaceLockUnavailableError
from ..audit_changes import audited_change
from ..gates import gate_write

router = APIRouter()


class StopResponse(BaseModel):
    """Whether a run was asked to stop, and which operation it is or why there was none."""

    stopping: bool
    operation: str | None = None
    reason: str | None = None


@router.post(
    "/{space_id}/stop",
    status_code=202,
    response_model=StopResponse,
    response_model_exclude_none=True,
)
async def stop_run(
    space_id: str, request: Request, response: Response, _authz: None = Depends(gate_write)
) -> StopResponse:
    """Ask the analysis or refresh running on a space to stop at its next safe point.

    202 when a run was asked to stop (again, if it already was); 200 when nothing is running.
    """
    space_runs = CodeKBService.instance().space_runs
    try:
        async with audited_change(
            request, "space.stop", "space", space_id, completes_on_exit=False
        ) as change:
            outcome = await asyncio.to_thread(space_runs.stop_run, space_id)
            if not outcome.stopping:
                response.status_code = 200
                await asyncio.to_thread(change.finish, "failed", {"reason": outcome.reason})
    except SpaceNotFoundError:
        raise HTTPException(status_code=404, detail=f"Space not found: {space_id}")
    except SpaceLockUnavailableError as error:
        raise HTTPException(status_code=error.status_code, detail=str(error))
    return StopResponse(stopping=outcome.stopping, operation=outcome.operation, reason=outcome.reason)
