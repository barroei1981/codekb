"""Retention: deletes audit days and saved chats that are past their configured period.

This is the only code that deletes audit entries (FR-19 AC5). Deleted objects stay readable as
noncurrent versions until the bucket's lifecycle rule expires them (IREQ-5).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import TYPE_CHECKING

from ..core.config import get_positive_int, require_config
from ..core.logging_utils import ConfigurationError
from ..persistence.audit_store import AuditStore
from ..persistence.chat_store import ChatStore
from ..persistence.conditional_store import ConditionalStoreError
from .audit_log import utc_now

if TYPE_CHECKING:
    from .codekb_service import CodeKBService

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RetentionResult:
    audit_days_deleted: int
    chats_deleted: int
    errors: int

    def to_json(self) -> dict[str, int]:
        return {
            "audit_days": self.audit_days_deleted,
            "chats": self.chats_deleted,
            "errors": self.errors,
        }


class RetentionJob:
    """Deletes the audit days and chats that are older than their period."""

    def __init__(
        self,
        audit_store: AuditStore,
        chat_store: ChatStore,
        audit_days: int,
        chat_days: int,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._audit_store = audit_store
        self._chat_store = chat_store
        self._audit_period = timedelta(days=audit_days)
        self._chat_period = timedelta(days=chat_days)
        self._clock = clock

    def run_once(self) -> RetentionResult:
        now = self._clock()
        audit_days_deleted, audit_errors = self._delete_old_audit_days(
            (now - self._audit_period).date()
        )
        chats_deleted, chat_errors = self._delete_old_chats(now - self._chat_period)
        result = RetentionResult(audit_days_deleted, chats_deleted, audit_errors + chat_errors)
        logger.info(
            "retention run",
            extra={
                "audit_days_deleted": result.audit_days_deleted,
                "chats_deleted": result.chats_deleted,
                "errors": result.errors,
            },
        )
        return result

    def _delete_old_audit_days(self, cutoff_day: date) -> tuple[int, int]:
        try:
            days = self._audit_store.days_before(cutoff_day)
        except ConditionalStoreError:
            logger.warning("retention could not list the audit days", exc_info=True)
            return 0, 1
        days_deleted = errors = 0
        for day in days:
            try:
                _, refused = self._audit_store.delete_day(day)
            except ConditionalStoreError:
                logger.warning("retention could not delete an audit day", exc_info=True)
                errors += 1
                continue
            if refused:
                logger.warning("retention left audit entries behind", extra={"refused": refused})
                errors += 1
            else:
                days_deleted += 1
        return days_deleted, errors

    def _delete_old_chats(self, cutoff: datetime) -> tuple[int, int]:
        try:
            return self._chat_store.delete_older_than(cutoff)
        except ConditionalStoreError:
            logger.warning("retention could not delete old chats", exc_info=True)
            return 0, 1


def retention_run_time() -> time:
    """The UTC time of day after which the daily job runs; refuses a value that is not HH:MM."""
    raw = require_config("retention.run_at_utc")
    try:
        return datetime.strptime(str(raw), "%H:%M").time()
    except ValueError:
        raise ConfigurationError(f"retention.run_at_utc must be HH:MM, got {raw!r}") from None


def retention_job_for(service: CodeKBService) -> RetentionJob:
    """The job with its periods from configuration; a period below one day refuses startup."""
    return RetentionJob(
        service.audit.store,
        service.chats.store,
        get_positive_int("audit.retention_days"),
        get_positive_int("chats.retention_days"),
    )
