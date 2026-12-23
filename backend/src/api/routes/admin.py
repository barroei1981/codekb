"""Administrator routes.

DELETE /admin/users/{subject}/chats   — delete every saved chat of one user (users:purge)
"""

import asyncio
import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Request

from ...authz.deployment_permissions import USERS_PURGE
from ...persistence.conditional_store import ConditionalStoreError
from ...service.codekb_service import CodeKBService
from ..audit_changes import audited_change
from ..gates import gate_permission

logger = logging.getLogger(__name__)

router = APIRouter()

MAX_SUBJECT_CHARS = 256


@router.delete("/users/{subject}/chats")
async def purge_user_chats_route(
    subject: Annotated[str, Path(max_length=MAX_SUBJECT_CHARS)],
    request: Request,
    _perm: None = Depends(gate_permission(USERS_PURGE)),
) -> dict[str, int]:
    """Delete every saved chat of ``subject``; the entry about it names the hashed owner key only."""
    chat_store = CodeKBService.instance().chats.store
    owner_key = await asyncio.to_thread(chat_store.owner_key, subject)
    try:
        async with audited_change(
            request,
            "chats.purge",
            "settings",
            "users",
            detail={"owner_key": owner_key},
            completes_on_exit=False,
        ) as change:
            deleted = await asyncio.to_thread(chat_store.delete_all, subject)
            await asyncio.to_thread(
                change.finish, "succeeded", {"owner_key": owner_key, "deleted": deleted}
            )
    except ConditionalStoreError as error:
        logger.error("chats could not be purged")
        raise HTTPException(status_code=503, detail="The chats could not be deleted.") from error
    logger.info("chats purged", extra={"deleted": deleted})
    return {"deleted": deleted}
