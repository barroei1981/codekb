"""Pending MCP sign-ins in the KB bucket, so the callback can land on any replica (ADR-3).

One short-lived object per sign-in under ``oauth-relay/``. The key is the SHA-256 of the
state, never the state itself: bucket access logs record keys.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Final

from ..core.config import get_positive_int
from .conditional_store import ConditionalObjectStore
from .knowledge_base_manager import KnowledgeBaseManager

logger = logging.getLogger(__name__)

RELAY_PREFIX: Final = "oauth-relay/"
SCHEMA_VERSION: Final = 1
CLEANUP_INTERVAL_SECONDS: Final = 3600
_CLEANUP_BATCH_LIMIT: Final = 1000
_RELAY_REF_LENGTH: Final = 8


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def relay_ref(state: str) -> str:
    """A short value that ties the authorize and callback log lines together without the state."""
    return hashlib.sha256(state.encode("utf-8")).hexdigest()[:_RELAY_REF_LENGTH]


@dataclass(frozen=True)
class RelayRecord:
    redirect_uri: str
    client_id: str
    created_at: str
    expires_at: str

    def is_expired(self, now: datetime) -> bool:
        return datetime.fromisoformat(self.expires_at) <= now


class OAuthRelayStore:
    """Creates a record when a sign-in starts and hands it out once when the callback arrives."""

    def __init__(
        self,
        store: ConditionalObjectStore,
        *,
        ttl_seconds: int = 600,
        clock: Callable[[], datetime] = _utcnow,
    ) -> None:
        self._store = store
        self._ttl = timedelta(seconds=ttl_seconds)
        self._clock = clock

    @classmethod
    def from_config(cls, kb_manager: KnowledgeBaseManager) -> OAuthRelayStore:
        store = ConditionalObjectStore(kb_manager.s3_client, kb_manager._get_s3_bucket())
        return cls(store, ttl_seconds=get_positive_int("oauth.relay_ttl_seconds"))

    @staticmethod
    def key_for(state: str) -> str:
        return f"{RELAY_PREFIX}{hashlib.sha256(state.encode('utf-8')).hexdigest()}.json"

    def create(self, state: str, redirect_uri: str, client_id: str) -> bool:
        """Store the sign-in. False when a record for this state already exists."""
        created_at = self._clock()
        body = {
            "schema_version": SCHEMA_VERSION,
            "redirect_uri": redirect_uri,
            "client_id": client_id,
            "created_at": created_at.isoformat(),
            "expires_at": (created_at + self._ttl).isoformat(),
        }
        if self._store.create_json(self.key_for(state), body) is None:
            logger.warning("oauth_relay.state_reused relay_ref=%s", relay_ref(state))
            return False
        logger.info("oauth_relay.record_created relay_ref=%s", relay_ref(state))
        return True

    def take(self, state: str) -> RelayRecord | None:
        """The record for this state, removed so no second callback can use it.

        None when there is none, it has expired, or another callback took it first.
        """
        key = self.key_for(state)
        stored = self._store.read_json(key)
        if stored is None:
            return None
        body, etag = stored
        record = _record_from(body)
        if record.is_expired(self._clock()):
            return None
        if not self._store.delete_if_match(key, etag):
            return None
        return record

    def delete_expired(self, limit: int = _CLEANUP_BATCH_LIMIT) -> int:
        """Remove up to ``limit`` expired records; the number removed."""
        now = self._clock()
        deleted = 0
        for key in self._store.list_keys(RELAY_PREFIX, limit=limit):
            stored = self._store.read_json(key)
            if stored is None:
                continue
            body, etag = stored
            if _record_from(body).is_expired(now) and self._store.delete_if_match(key, etag):
                deleted += 1
        return deleted


def _record_from(body: dict[str, Any]) -> RelayRecord:
    return RelayRecord(
        redirect_uri=body["redirect_uri"],
        client_id=body["client_id"],
        created_at=body["created_at"],
        expires_at=body["expires_at"],
    )


class OAuthRelayCleanup:
    """The hourly job that removes records no callback ever claimed."""

    name = "oauth_relay_cleanup"
    interval_seconds = CLEANUP_INTERVAL_SECONDS

    def __init__(self, relay_store: OAuthRelayStore) -> None:
        self._relay_store = relay_store

    def run_once(self) -> None:
        logger.info("oauth_relay.cleanup deleted=%d", self._relay_store.delete_expired())
