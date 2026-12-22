"""The completion entry of an audited change whose work goes on after the request returns.

The request records ``allowed`` before it starts the change and activates an
``AuditedChange``. When the change starts a background job on a pipeline slot, the slot
wraps the job so that the entry for its terminal state (``succeeded`` or ``failed``) is
written when the job ends, with the actor and request id captured at the start.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from .audit_log import AuditActor, AuditLog, safe_text

logger = logging.getLogger(__name__)

# A stopped refresh published nothing, so the change it asked for did not happen.
_FAILED_STATUSES = frozenset({"FAILED", "REFRESH_FAILED", "STOPPED"})
_OVERVIEW_KINDS = frozenset({"space_overview", "hyperspace_overview"})


class AuditedChange:
    """One change that has been recorded as allowed and still owes its completion entry."""

    def __init__(
        self,
        audit: AuditLog,
        actor: AuditActor,
        action: str,
        object_type: str,
        object_id: str,
        request_id: str | None,
        read_record: Callable[[str, str], dict[str, Any] | None],
    ) -> None:
        self._audit = audit
        self._actor = actor
        self._action = action
        self._object_type = object_type
        self._request_id = request_id
        self._read_record = read_record
        self.object_id = object_id
        self.claimed_by_job = False

    def start(self, detail: dict[str, Any] | None) -> None:
        """Write the ``allowed`` entry; raises AuditUnavailableError when it cannot be stored."""
        self._audit.record(
            self._actor, self._action, self._object_type, self.object_id, "allowed", detail
        )

    def finish(
        self, outcome: str, detail: dict[str, Any] | None = None, object_id: str | None = None
    ) -> None:
        """Write the completion entry; never raises (the change has already happened)."""
        self._audit.record_completion(
            self._actor,
            self._action,
            self._object_type,
            object_id or self.object_id,
            outcome,
            detail,
            request_id=self._request_id,
        )

    def finish_job(self, kind: str, target: str, error: BaseException | None) -> None:
        """Write the entry for a background job that has ended, from the state it left behind."""
        try:
            outcome, detail = self._job_outcome(kind, target, error)
        except Exception:
            logger.exception("audit completion could not read the job's final state")
            outcome, detail = "failed", {"error": "the final state could not be read"}
        self.finish(outcome, detail, object_id=target)

    def _job_outcome(
        self, kind: str, target: str, error: BaseException | None
    ) -> tuple[str, dict[str, Any] | None]:
        if error is not None:
            return "failed", {"error": safe_text(str(error))}
        record = self._read_record(kind, target)
        if record is None:
            return "failed", {"error": "the final state could not be read"}
        if kind in _OVERVIEW_KINDS:
            failed, message = record.get("overview_status") == "failed", record.get("overview_error")
        else:
            failed, message = record.get("status") in _FAILED_STATUSES, record.get("error")
        if not failed:
            return "succeeded", None
        return "failed", {"error": safe_text(str(message))} if message else None


_active_change: ContextVar[AuditedChange | None] = ContextVar("active_audited_change", default=None)


@contextmanager
def activated(change: AuditedChange) -> Iterator[None]:
    """Make ``change`` the one a job started inside the block reports its completion for."""
    token = _active_change.set(change)
    try:
        yield
    finally:
        _active_change.reset(token)


def report_completion_of(
    job: Callable[..., Any], kind: str, target: str | None
) -> Callable[..., Any]:
    """``job`` wrapped to write the active change's completion entry, or ``job`` itself.

    Only the first job started under an active change is wrapped.
    """
    change = _active_change.get()
    if change is None or change.claimed_by_job or target is None:
        return job
    change.claimed_by_job = True

    def run_then_report(*args: Any, **kwargs: Any) -> Any:
        error: BaseException | None = None
        try:
            return job(*args, **kwargs)
        except BaseException as raised:
            error = raised
            raise
        finally:
            change.finish_job(kind, target, error)

    return run_then_report
