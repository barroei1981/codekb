"""GET /api/audit: the audit log for holders of the deployment permission audit:read."""

import logging
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator

from ...authz.deployment_permissions import AUDIT_READ
from ...core.config import get_positive_int
from ...persistence.conditional_store import ConditionalStoreError
from ...service.audit_log import ACTIONS, utc_now
from ...service.audit_query import AuditFilter, AuditQueryService
from ...service.codekb_service import CodeKBService
from ...service.errors import AuditUnavailableError
from ..audit_changes import actor_from_request
from ..gates import gate_permission

logger = logging.getLogger(__name__)

router = APIRouter()

DEFAULT_WINDOW_DAYS = 7
# Bounded so the read entry, which repeats the filters, stays under the audit detail limit.
MAX_FILTER_CHARS = 128


class AuditQueryParams(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    space: str | None = Field(default=None, max_length=MAX_FILTER_CHARS)
    user: str | None = Field(default=None, max_length=MAX_FILTER_CHARS)
    action: str | None = None
    from_: datetime | None = Field(default=None, alias="from")
    to: datetime | None = None
    cursor: str | None = None
    limit: int = Field(default=50, ge=1, le=200)

    @field_validator("action")
    @classmethod
    def action_is_known(cls, action: str | None) -> str | None:
        if action is not None and action not in ACTIONS:
            raise ValueError("unknown audit action")
        return action


def _as_utc(moment: datetime) -> datetime:
    return (
        moment.replace(tzinfo=timezone.utc)
        if moment.tzinfo is None
        else moment.astimezone(timezone.utc)
    )


def _time_range(params: AuditQueryParams, max_days: int) -> tuple[datetime, datetime]:
    end = _as_utc(params.to) if params.to else utc_now()
    default_start = end - timedelta(days=min(DEFAULT_WINDOW_DAYS, max_days))
    start = _as_utc(params.from_) if params.from_ else default_start
    if start > end:
        raise HTTPException(status_code=422, detail="The start of the time range is after its end.")
    if end - start > timedelta(days=max_days):
        raise HTTPException(
            status_code=422, detail=f"The time range may not exceed {max_days} days."
        )
    return start, end


@router.get("")
def list_audit_entries(
    request: Request,
    params: Annotated[AuditQueryParams, Query()],
    _permission: None = Depends(gate_permission(AUDIT_READ)),
) -> dict[str, Any]:
    """Audit entries newest first, filtered by space, user, action and time, with a cursor."""
    max_days = get_positive_int("audit.query_max_days")
    start, end = _time_range(params, max_days)
    flt = AuditFilter(params.space, params.user, params.action, start, end)
    service = CodeKBService.instance()
    try:
        entries, next_cursor = AuditQueryService(service.audit.store, max_days).query(
            flt, params.cursor, params.limit
        )
    except ValueError as error:
        raise HTTPException(status_code=422, detail="Invalid cursor.") from error
    except ConditionalStoreError as error:
        logger.error("audit log could not be read")
        raise HTTPException(status_code=503, detail="The audit log could not be read.") from error
    try:
        service.audit.record(
            actor_from_request(request),
            "audit.read",
            "settings",
            "audit",
            "succeeded",
            {
                "filters": {
                    "space": params.space,
                    "user": params.user,
                    "action": params.action,
                    "from": start.isoformat(),
                    "to": end.isoformat(),
                }
            },
        )
    except AuditUnavailableError as error:
        raise HTTPException(status_code=error.status_code, detail=str(error)) from error
    return {"entries": entries, "next_cursor": next_cursor}
