"""Push webhook REST routes.

PUT  /spaces/{id}/webhook                    - create or rotate the secret the Git provider signs its pushes with
POST /webhooks/{provider}/{space_id}         - the Git provider's push delivery; public, authenticated by its signature
"""

import asyncio

from fastapi import APIRouter, Body, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from ...core.config import get_positive_int
from ...service.codekb_service import CodeKBService
from ...service.errors import (
    ServiceError,
    SpaceBusyError,
    SpaceLockUnavailableError,
    SpaceNotFoundError,
)
from ...service.webhooks import SUPPORTED_PROVIDERS, webhooks_of
from ..audit_changes import audited_change
from ..auth import get_cognito_config, require_current_user
from ..error_bodies import space_busy_response
from ..gates import gate_write
from ..oauth_relay import _safe_base_url

router = APIRouter()
receiver_router = APIRouter()


class WebhookRotateRequest(BaseModel):
    """No fields: the provider is the one the space is hosted on."""

    model_config = ConfigDict(extra="forbid")


class WebhookResponse(BaseModel):
    url: str
    secret: str
    provider: str
    created_at: str


@router.put("/{space_id}/webhook", response_model=WebhookResponse)
async def rotate_webhook(
    space_id: str,
    request: Request,
    response: Response,
    body: WebhookRotateRequest = Body(default_factory=WebhookRotateRequest),
    _authz: None = Depends(gate_write),
) -> WebhookResponse | JSONResponse:
    """Create the push webhook secret of a Git-sourced space, or replace it. The secret is shown once."""
    user = require_current_user(request)
    try:
        async with audited_change(request, "space.webhook.rotate", "space", space_id):
            rotated = await asyncio.to_thread(
                webhooks_of(CodeKBService.instance()).rotate, space_id, user.email
            )
    except SpaceNotFoundError:
        raise HTTPException(status_code=404, detail=f"Space not found: {space_id}")
    except SpaceBusyError as error:
        return space_busy_response(error)
    except (SpaceLockUnavailableError, ServiceError) as error:
        raise HTTPException(status_code=error.status_code, detail=str(error))
    response.headers["Cache-Control"] = "no-store"
    base_url = _safe_base_url(request, get_cognito_config()["public_base_url"])
    return WebhookResponse(
        url=f"{base_url}/api/webhooks/{rotated.provider}/{space_id}",
        secret=rotated.secret,
        provider=rotated.provider,
        created_at=rotated.created_at,
    )


async def _read_body_within(request: Request, max_bytes: int) -> bytes | None:
    """The request body, or None as soon as it is known to exceed ``max_bytes``; reads at most one byte more."""
    declared_length = request.headers.get("content-length", "")
    if declared_length.isdigit() and int(declared_length) > max_bytes:
        return None
    chunks: list[bytes] = []
    received = 0
    async for chunk in request.stream():
        received += len(chunk)
        if received > max_bytes:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


@receiver_router.post("/{provider}/{space_id}", status_code=202, response_model=None)
async def receive_webhook(provider: str, space_id: str, request: Request) -> JSONResponse:
    """Receive a push delivery. Public: the provider's signature is its only authentication."""
    if provider not in SUPPORTED_PROVIDERS:
        raise HTTPException(status_code=404, detail="Not found")
    raw_body = await _read_body_within(request, get_positive_int("webhooks.max_body_bytes"))
    if raw_body is None:
        return JSONResponse(status_code=413, content={"detail": "Payload too large."})
    result = await asyncio.to_thread(
        webhooks_of(CodeKBService.instance()).handle,
        provider,
        space_id,
        dict(request.headers),
        raw_body,
    )
    return JSONResponse(status_code=result.status_code, content=result.body)
