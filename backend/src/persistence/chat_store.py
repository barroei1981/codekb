"""Saved Agent Hopper chats in the KB bucket, one object per chat under a hashed owner key.

The key is ``chats/{owner_key}/{chat_id}.json`` where ``owner_key`` is a SHA-256 of a
deployment salt and the subject, so the bucket's access logs never show who owns a chat
(ADR-2). The subject itself lives only inside the body. The salt is created once and must
never be deleted: without it every owner key changes and every saved chat is orphaned.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import threading
from datetime import datetime, timezone
from typing import Any, Final

from ..core.config import get_positive_int
from .conditional_store import ConditionalObjectStore, ConditionalStoreError

CHATS_PREFIX: Final = "chats/"
SALT_KEY: Final = f"{CHATS_PREFIX}_salt.json"
SCHEMA_VERSION: Final = 1
_CHAT_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")
# Listing a user's chats reads each object, because S3 lists keys in id order and the list
# is shown by update time; this bounds the keys one list call may read.
_MAX_KEYS_PER_OWNER: Final = 10_000


def is_valid_chat_id(chat_id: str) -> bool:
    return _CHAT_ID_PATTERN.fullmatch(chat_id) is not None


def _encoded_size(body: dict[str, Any]) -> int:
    return len(json.dumps(body).encode("utf-8"))


class ChatStore:
    """Puts, reads, lists and deletes the chats of one subject at a time."""

    def __init__(self, store: ConditionalObjectStore) -> None:
        self._store = store
        self._salt: str | None = None
        self._salt_lock = threading.Lock()

    def owner_key(self, subject: str) -> str:
        return hashlib.sha256(f"{self._deployment_salt()}\n{subject}".encode()).hexdigest()

    def put(self, subject: str, body: dict[str, Any]) -> int:
        """Write the chat, dropping its oldest question and answer pairs to fit the size cap.

        Returns the number of bytes stored.
        """
        max_bytes = get_positive_int("chats.max_bytes")
        history = list(body["history"])
        stored = dict(body)
        while _encoded_size({**stored, "history": history}) > max_bytes and history:
            history = history[2:]
            stored["truncated"] = True
        stored["history"] = history
        self._store.put_json(self._chat_key(subject, body["chat_id"]), stored)
        return _encoded_size(stored)

    def get(self, subject: str, chat_id: str) -> dict[str, Any] | None:
        found = self._store.read_json(self._chat_key(subject, chat_id))
        return None if found is None else found[0]

    def list(self, subject: str, limit: int) -> list[dict[str, Any]]:
        """The subject's chats, newest update first, at most ``limit``."""
        keys = self._store.list_keys(self._owner_prefix(subject), limit=_MAX_KEYS_PER_OWNER)
        chats = [found[0] for key in keys if (found := self._store.read_json(key)) is not None]
        chats.sort(key=lambda chat: chat["updated_at"], reverse=True)
        return chats[:limit]

    def delete(self, subject: str, chat_id: str) -> bool:
        """Delete the chat. False when there was none."""
        key = self._chat_key(subject, chat_id)
        if self._store.read_json(key) is None:
            return False
        self._store.delete(key)
        return True

    def delete_all(self, subject: str) -> int:
        """Delete every chat of the subject and return how many there were. The salt stays."""
        keys = self._store.list_keys(self._owner_prefix(subject), limit=_MAX_KEYS_PER_OWNER)
        for key in keys:
            self._store.delete(key)
        return len(keys)

    def delete_older_than(self, cutoff: datetime) -> tuple[int, int]:
        """Delete every chat last updated before cutoff; returns how many were deleted and failed.

        A chat modified after the cutoff cannot have been updated before it, so those are not read.
        The salt is not under an owner prefix and is never listed.
        """
        expired: list[str] = []
        unreadable = 0
        for owner_prefix in self._store.list_child_prefixes(CHATS_PREFIX):
            for key, modified in self._store.list_modified(owner_prefix, _MAX_KEYS_PER_OWNER):
                if modified >= cutoff:
                    continue
                try:
                    found = self._store.read_json(key)
                except ConditionalStoreError:
                    unreadable += 1
                    continue
                if found is not None and datetime.fromisoformat(found[0]["updated_at"]) < cutoff:
                    expired.append(key)
        refused = self._store.delete_keys(expired)
        return len(expired) - len(refused), len(refused) + unreadable

    def _owner_prefix(self, subject: str) -> str:
        return f"{CHATS_PREFIX}{self.owner_key(subject)}/"

    def _chat_key(self, subject: str, chat_id: str) -> str:
        if not is_valid_chat_id(chat_id):
            raise ValueError("chat id must be 32 lowercase hex characters")
        return f"{self._owner_prefix(subject)}{chat_id}.json"

    def _deployment_salt(self) -> str:
        with self._salt_lock:
            if self._salt is None:
                self._salt = self._read_or_create_salt()
            return self._salt

    def _read_or_create_salt(self) -> str:
        found = self._store.read_json(SALT_KEY)
        if found is None:
            created = {
                "schema_version": SCHEMA_VERSION,
                "salt": secrets.token_hex(32),
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            if self._store.create_json(SALT_KEY, created) is not None:
                return created["salt"]
            found = self._store.read_json(SALT_KEY)
        if found is None:
            raise ConditionalStoreError("the chat salt exists but could not be read")
        return found[0]["salt"]
