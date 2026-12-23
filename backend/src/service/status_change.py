"""Read-modify-write of a space's status.json that survives another writer getting in between."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from botocore.exceptions import ClientError

from .errors import ServiceError, SpaceNotFoundError

if TYPE_CHECKING:
    from .codekb_service import CodeKBService

_MAX_STATUS_WRITE_ATTEMPTS = 3


def change_status(
    facade: "CodeKBService", space_id: str, change: Callable[[dict[str, Any]], dict[str, Any]]
) -> None:
    """Rewrite status.json, starting again from a fresh read when another writer got in between."""
    for _ in range(_MAX_STATUS_WRITE_ATTEMPTS):
        status, etag = facade._read_status_with_etag(space_id)
        if status is None:
            raise SpaceNotFoundError(space_id)
        try:
            facade._write_status(space_id, change(status), if_match=etag)
            return
        except ClientError as error:
            if not facade._is_precondition_failed(error):
                raise
    raise ServiceError(
        f"Space '{space_id}' is busy: its status kept changing. Try again.", status_code=409
    )
