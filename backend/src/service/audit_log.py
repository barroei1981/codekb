"""The audit log writer: the one place that builds and stores audit entries (IFACE-11).

An entry says who did what to which object, when and with what outcome. It is written once
and never changed. Entries are not copied into the operational logs (HLDA-9).
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Final

from opentelemetry import trace

from ..persistence.audit_store import AuditStore
from ..persistence.conditional_store import ConditionalObjectStore, ConditionalStoreError
from ..persistence.knowledge_base_manager import KnowledgeBaseManager
from .errors import AuditUnavailableError

logger = logging.getLogger(__name__)

SCHEMA_VERSION: Final = 1
OBJECT_TYPES: Final = frozenset({"space", "hyperspace", "settings"})
OUTCOMES: Final = frozenset({"allowed", "denied", "succeeded", "failed"})
ACTIONS: Final = frozenset(
    {
        "space.change",
        "space.create",
        "space.upload_create",
        "space.refresh",
        "space.stop",
        "space.delete",
        "space.overview",
        "space.settings.language",
        "space.settings.ignore_patterns",
        "space.settings.language_patterns",
        "space.settings.model",
        "space.schedule.set",
        "space.schedule.remove",
        "space.webhook.rotate",
        "space.webhook.refresh",
        "hyperspace.create",
        "hyperspace.update",
        "hyperspace.delete",
        "hyperspace.overview",
        "hyperspace.proposal.accept",
        "hyperspace.proposal.dismiss",
        "hyperspace.proposal.accept",
        "hyperspace.proposal.dismiss",
        "chats.purge",
        "audit.read",
    }
)
MAX_DETAIL_BYTES: Final = 2048
MAX_ERROR_CHARS: Final = 200
_URL_USERINFO = re.compile(r"(://)[^/\s@]+@")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def current_request_id() -> str | None:
    """The OpenTelemetry trace id of the current request, or None outside a traced request."""
    span_context = trace.get_current_span().get_span_context()
    return format(span_context.trace_id, "032x") if span_context.is_valid else None


def safe_text(message: str) -> str:
    """The first 200 characters of ``message`` with any credentials embedded in a URL removed."""
    return _URL_USERINFO.sub(r"\1", message)[:MAX_ERROR_CHARS]


@dataclass(frozen=True)
class AuditActor:
    subject: str
    auth_mode: str

    @classmethod
    def from_identity(cls, identity: Any | None, auth_mode: str) -> AuditActor:
        """``identity`` is a UserIdentity; the subject is its ``sub``, else its email."""
        if identity is None:
            return cls(subject="anonymous", auth_mode="anonymous")
        return cls(subject=identity.sub or identity.email, auth_mode=auth_mode)


@dataclass(frozen=True)
class AuditEntry:
    entry_id: str
    time: datetime
    actor: AuditActor
    action: str
    object_type: str
    object_id: str
    outcome: str
    detail: dict[str, Any] | None
    request_id: str | None

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "entry_id": self.entry_id,
            "time": self.time.astimezone(timezone.utc).isoformat(),
            "actor": {"subject": self.actor.subject, "auth_mode": self.actor.auth_mode},
            "action": self.action,
            "object": {"type": self.object_type, "id": self.object_id},
            "outcome": self.outcome,
            "detail": self.detail,
            "request_id": self.request_id,
        }

    @classmethod
    def from_json(cls, body: dict[str, Any]) -> AuditEntry:
        return cls(
            entry_id=body["entry_id"],
            time=datetime.fromisoformat(body["time"]),
            actor=AuditActor(body["actor"]["subject"], body["actor"]["auth_mode"]),
            action=body["action"],
            object_type=body["object"]["type"],
            object_id=body["object"]["id"],
            outcome=body["outcome"],
            detail=body["detail"],
            request_id=body["request_id"],
        )


class AuditLog:
    """Builds audit entries and stores them write-once."""

    def __init__(self, store: AuditStore, clock: Callable[[], datetime] = utc_now) -> None:
        self._store = store
        self._clock = clock

    @property
    def store(self) -> AuditStore:
        return self._store

    @classmethod
    def from_config(cls, kb_manager: KnowledgeBaseManager) -> AuditLog:
        conditional_store = ConditionalObjectStore(
            kb_manager.s3_client, kb_manager._get_s3_bucket()
        )
        return cls(AuditStore(conditional_store))

    def record(
        self,
        actor: AuditActor,
        action: str,
        object_type: str,
        object_id: str,
        outcome: str,
        detail: dict[str, Any] | None = None,
    ) -> None:
        """Write an entry. Raises AuditUnavailableError when it cannot be stored."""
        try:
            self._write(
                actor, action, object_type, object_id, outcome, detail, current_request_id()
            )
        except ConditionalStoreError as error:
            logger.error(
                "audit entry not written",
                extra=self._log_fields(action, object_type, object_id, outcome),
            )
            raise AuditUnavailableError() from error

    def record_completion(
        self,
        actor: AuditActor,
        action: str,
        object_type: str,
        object_id: str,
        outcome: str,
        detail: dict[str, Any] | None = None,
        request_id: str | None = None,
    ) -> None:
        """Write the entry for a change that already happened; a failure is logged, never raised."""
        try:
            self._write(actor, action, object_type, object_id, outcome, detail, request_id)
        except ConditionalStoreError:
            logger.error(
                "audit entry not written",
                extra=self._log_fields(action, object_type, object_id, outcome),
            )

    def _write(
        self,
        actor: AuditActor,
        action: str,
        object_type: str,
        object_id: str,
        outcome: str,
        detail: dict[str, Any] | None,
        request_id: str | None,
    ) -> None:
        if action not in ACTIONS:
            raise ValueError(f"unknown audit action: {action!r}")
        if object_type not in OBJECT_TYPES:
            raise ValueError(f"unknown audit object type: {object_type!r}")
        if outcome not in OUTCOMES:
            raise ValueError(f"unknown audit outcome: {outcome!r}")
        if detail is not None and len(json.dumps(detail).encode("utf-8")) > MAX_DETAIL_BYTES:
            raise ValueError(f"audit detail exceeds {MAX_DETAIL_BYTES} bytes")
        entry = AuditEntry(
            entry_id=uuid.uuid4().hex,
            time=self._clock(),
            actor=actor,
            action=action,
            object_type=object_type,
            object_id=object_id,
            outcome=outcome,
            detail=detail,
            request_id=request_id,
        )
        self._store.put(entry.time, entry.entry_id, entry.to_json())

    @staticmethod
    def _log_fields(action: str, object_type: str, object_id: str, outcome: str) -> dict[str, str]:
        return {
            "action": action,
            "object_type": object_type,
            "object_id": object_id,
            "outcome": outcome,
        }
