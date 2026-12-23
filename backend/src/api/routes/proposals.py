"""Hyperspace proposal routes.

GET  /hyperspaces/proposals                — open proposals the caller may read in full
POST /hyperspaces/proposals/{id}/accept    — create the proposed hyperspace
POST /hyperspaces/proposals/{id}/dismiss   — never show the proposal again
"""

import asyncio

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from ...authz.startup import require_authorization
from ...service.codekb_service import CodeKBService, ServiceError, SpaceNotFoundError
from ...service.hyperspace_proposals import ProposalAlreadyDecided, ProposalNotFound
from ...service.audit_log import current_request_id
from ..audit_changes import NEW_OBJECT_ID, actor_from_request, audited_change
from ..auth import current_auth_context, require_current_user

router = APIRouter()


class AcceptProposalRequest(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=120)


def _auth_context(request: Request):
    return current_auth_context(request) if require_authorization() else None


def _refusal(error: Exception) -> HTTPException:
    if isinstance(error, ProposalNotFound):
        return HTTPException(status_code=404, detail="Proposal not found.")
    if isinstance(error, ProposalAlreadyDecided):
        return HTTPException(status_code=409, detail="This proposal was already decided.")
    return HTTPException(status_code=400, detail=str(error))


_REFUSALS = (ProposalNotFound, ProposalAlreadyDecided, SpaceNotFoundError, ServiceError)


@router.get("")
async def list_proposals(request: Request) -> list[dict]:
    """Open proposals whose every member space the caller may read."""
    require_current_user(request)
    return await asyncio.to_thread(
        CodeKBService.instance().proposals.list_visible, _auth_context(request)
    )


@router.post("/{proposal_id}/accept", status_code=201)
async def accept_proposal(
    proposal_id: str, body: AcceptProposalRequest, request: Request
) -> dict:
    """Create the proposed hyperspace, owned by the caller."""
    user = require_current_user(request)
    service = CodeKBService.instance()
    try:
        async with audited_change(
            request,
            "hyperspace.proposal.accept",
            "hyperspace",
            NEW_OBJECT_ID,
            detail={"proposal_id": proposal_id},
        ) as change:
            created = await asyncio.to_thread(
                service.proposals.accept, proposal_id, body.name, user, _auth_context(request)
            )
            change.object_id = created["hyperspace_id"]
    except _REFUSALS as error:
        raise _refusal(error)
    await asyncio.to_thread(
        service.audit.record_completion,
        actor_from_request(request),
        "hyperspace.create",
        "hyperspace",
        created["hyperspace_id"],
        "succeeded",
        {"proposal_id": proposal_id},
        current_request_id(),
    )
    return created


@router.post("/{proposal_id}/dismiss", status_code=204)
async def dismiss_proposal(proposal_id: str, request: Request) -> Response:
    """Keep the proposal from being shown again."""
    user = require_current_user(request)
    try:
        async with audited_change(
            request, "hyperspace.proposal.dismiss", "hyperspace", proposal_id
        ):
            await asyncio.to_thread(
                CodeKBService.instance().proposals.dismiss,
                proposal_id,
                user,
                _auth_context(request),
            )
    except _REFUSALS as error:
        raise _refusal(error)
    return Response(status_code=204)
