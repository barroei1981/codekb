"""Helpers for tests that read the audit entries a run wrote to the moto bucket."""

import time
from collections.abc import Callable
from typing import Any

from src.persistence.audit_store import AUDIT_PREFIX
from src.persistence.conditional_store import ConditionalObjectStore

BUCKET = "codekb-knowledgebase"
WAIT_SECONDS = 15.0


def entries_for(s3_client, object_id: str) -> list[dict[str, Any]]:
    """Every stored entry about ``object_id``, oldest first (other tests store bare bodies too)."""
    store = ConditionalObjectStore(s3_client, BUCKET)
    bodies = [store.read_json(key)[0] for key in store.list_keys(AUDIT_PREFIX)]
    return sorted(
        (body for body in bodies if body.get("object", {}).get("id") == object_id),
        key=lambda body: body["time"],
    )


def wait_for_entries(
    s3_client, object_id: str, accepted: Callable[[list[dict[str, Any]]], bool]
) -> list[dict[str, Any]]:
    """Poll until the entries about ``object_id`` satisfy ``accepted``; fail at the deadline."""
    deadline = time.monotonic() + WAIT_SECONDS
    while True:
        entries = entries_for(s3_client, object_id)
        if accepted(entries):
            return entries
        assert time.monotonic() < deadline, f"audit entries never settled: {entries}"
        time.sleep(0.02)
