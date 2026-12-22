"""Audit entries around a state-changing route: one before the change, one when it ends."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import HTTPException, Request

from ..service.audit_completion import AuditedChange, activated
from ..service.audit_log import AuditActor, current_request_id, safe_text
from ..service.codekb_service import CodeKBService
from ..service.errors import AuditUnavailableError, SpaceBusyError
from .auth import authentication_mode, is_auth_enforced, require_current_user


# Object id of a change that creates its object: the id exists only once the change has run.
NEW_OBJECT_ID = "new"


def actor_from_request(request: Request) -> AuditActor:
    auth_mode = authentication_mode() if is_auth_enforced() else "local_dev"
    return AuditActor.from_identity(require_current_user(request), auth_mode)


def _read_record(service: CodeKBService, kind: str, target: str) -> dict[str, Any] | None:
    if kind == "hyperspace_overview":
        return service.read_hyperspace_config(target)
    return service.read_status(target)


@asynccontextmanager
async def audited_change(
    request: Request,
    action: str,
    object_type: str,
    object_id: str,
    *,
    detail: dict[str, Any] | None = None,
    completes_on_exit: bool = True,
) -> AsyncIterator[AuditedChange]:
    """Record the change as allowed, refuse it with 503 if that fails, record how it ended.

    A block that raises ends as ``failed``, or ``denied`` when another operation holds the
    space. A block that returns ends as ``succeeded`` when ``completes_on_exit``; otherwise
    the work goes on in the background and its ending is recorded by the job (or by the
    caller through ``AuditedChange.finish``).
    """
    service = CodeKBService.instance()
    change = AuditedChange(
        service.audit,
        actor_from_request(request),
        action,
        object_type,
        object_id,
        current_request_id(),
        lambda kind, target: _read_record(service, kind, target),
    )
    try:
        await asyncio.to_thread(change.start, detail)
    except AuditUnavailableError as error:
        raise HTTPException(status_code=error.status_code, detail=str(error)) from error
    with activated(change):
        try:
            yield change
        except SpaceBusyError as error:
            busy = {"reason": "space_busy", "operation": error.operation}
            await asyncio.to_thread(change.finish, "denied", busy)
            raise
        except Exception as error:
            await asyncio.to_thread(change.finish, "failed", {"error": safe_text(str(error))})
            raise
        if completes_on_exit:
            await asyncio.to_thread(change.finish, "succeeded")
