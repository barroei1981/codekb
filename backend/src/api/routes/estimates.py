"""Pre-analysis estimate REST routes.

POST   /spaces/estimate/upload-url   - a presigned URL to send an archive to be estimated
POST   /spaces/estimate              - start the estimate of a repository or of that archive
GET    /spaces/estimates/{id}        - the state and the result of an estimate
DELETE /spaces/estimates/{id}        - cancel it, deleting what it stored
"""

import asyncio

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field, model_validator

from ...service.codekb_service import CodeKBService, ServiceError, zip_upload_enabled
from ...service.estimates import estimates_of
from ..auth import require_current_user
from ..gates import gate_repo_read

router = APIRouter()


class EstimateRequest(BaseModel):
    """A repository to clone, or the id of an archive sent to the upload URL."""

    git_url: str | None = Field(default=None, description="Git repository URL to estimate")
    branch: str | None = Field(default=None, description="Branch to estimate; the default if empty")
    estimate_id: str | None = Field(
        default=None, description="Id returned by the upload-url call, for an uploaded archive"
    )

    @model_validator(mode="after")
    def one_source(self) -> "EstimateRequest":
        if (self.git_url is None) == (self.estimate_id is None):
            raise ValueError("send exactly one of git_url and estimate_id")
        return self


def _require_sub(request: Request) -> str:
    """The caller's verified sub: the only key an estimate is owned by."""
    user = require_current_user(request)
    if not user.sub:
        raise HTTPException(status_code=403, detail="A verified user identity is required.")
    return user.sub


def _estimate_not_found() -> HTTPException:
    return HTTPException(status_code=404, detail="Estimate not found.")


@router.post("/estimate/upload-url", response_model=dict, status_code=200)
async def estimate_upload_url(request: Request) -> dict:
    """A presigned URL to upload the archive to estimate."""
    owner_sub = _require_sub(request)
    if not zip_upload_enabled():
        raise HTTPException(status_code=403, detail="Zip upload is disabled on this instance.")
    return await asyncio.to_thread(estimates_of(CodeKBService.instance()).upload_url, owner_sub)


@router.post("/estimate", response_model=dict, status_code=202)
async def start_estimate(body: EstimateRequest, request: Request) -> dict:
    """Start estimating the first analysis of a repository or an uploaded archive; no model is called."""
    owner_sub = _require_sub(request)
    estimates = estimates_of(CodeKBService.instance())
    try:
        if body.git_url is not None:
            await asyncio.to_thread(gate_repo_read, request, body.git_url)
            return await asyncio.to_thread(
                estimates.start_git, body.git_url, body.branch, owner_sub, owner_sub
            )
        return await asyncio.to_thread(estimates.start_upload, body.estimate_id, owner_sub)
    except ServiceError as error:
        raise HTTPException(status_code=error.status_code, detail=str(error))


@router.get("/estimates/{estimate_id}", response_model=dict)
async def get_estimate(estimate_id: str, request: Request) -> dict:
    """The state of an estimate and, once it has succeeded, its result."""
    owner_sub = _require_sub(request)
    answer = await asyncio.to_thread(
        estimates_of(CodeKBService.instance()).get, estimate_id, owner_sub
    )
    if answer is None:
        raise _estimate_not_found()
    return answer


@router.delete("/estimates/{estimate_id}", status_code=204, response_class=Response)
async def cancel_estimate(estimate_id: str, request: Request) -> Response:
    """Cancel an estimate; nothing is created, and a cancelled or unknown one is not an error."""
    owner_sub = _require_sub(request)
    await asyncio.to_thread(estimates_of(CodeKBService.instance()).cancel, estimate_id, owner_sub)
    return Response(status_code=204)
