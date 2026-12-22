"""AuditLog: entry schema, key layout, validation and the raise-or-log rule."""

import json
import logging
import re
from datetime import datetime, timezone
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from opentelemetry import trace

from src.persistence.audit_store import AuditStore
from src.persistence.conditional_store import ConditionalObjectStore, ConditionalStoreError
from src.service.audit_log import (
    ACTIONS,
    AuditActor,
    AuditEntry,
    AuditLog,
    current_request_id,
    error_summary,
)
from src.service.errors import AuditUnavailableError, ServiceError
from test.audit_support import BUCKET, entries_for

FIXED_TIME = datetime(2031, 5, 6, 7, 8, 9, 123456, tzinfo=timezone.utc)
ACTOR = AuditActor(subject="sub-1234", auth_mode="cognito")


@pytest.fixture
def audit_log(mock_s3) -> AuditLog:
    store = AuditStore(ConditionalObjectStore(mock_s3, BUCKET))
    return AuditLog(store, clock=lambda: FIXED_TIME)


@pytest.fixture
def object_id() -> str:
    return f"space-{uuid4().hex[:8]}"


def _failing_log() -> AuditLog:
    store = MagicMock(spec=AuditStore)
    store.put.side_effect = ConditionalStoreError("bucket unreachable")
    return AuditLog(store)


def test_entry_schema_matches_iface_11(audit_log, mock_s3, object_id):
    audit_log.record(ACTOR, "space.refresh", "space", object_id, "allowed", {"operation": "refresh"})

    (body,) = entries_for(mock_s3, object_id)

    assert set(body) == {
        "schema_version", "entry_id", "time", "actor", "action", "object", "outcome",
        "detail", "request_id",
    }  # fmt: skip
    assert body["schema_version"] == 1
    assert re.fullmatch(r"[0-9a-f]{32}", body["entry_id"])
    assert body["time"] == "2031-05-06T07:08:09.123456+00:00"
    assert body["actor"] == {"subject": "sub-1234", "auth_mode": "cognito"}
    assert body["action"] == "space.refresh"
    assert body["object"] == {"type": "space", "id": object_id}
    assert body["outcome"] == "allowed"
    assert body["detail"] == {"operation": "refresh"}
    assert body["request_id"] is None


def test_key_contains_no_identity(audit_log, mock_s3, object_id):
    actor = AuditActor(subject="someone@example.com", auth_mode="local_dev")
    audit_log.record(actor, "space.delete", "space", object_id, "allowed")

    keys = ConditionalObjectStore(mock_s3, BUCKET).list_keys("audit/2031/05/06/")
    entry_id = entries_for(mock_s3, object_id)[0]["entry_id"]
    (key,) = [key for key in keys if entry_id in key]

    assert key == f"audit/2031/05/06/070809123456Z-{entry_id}.json"
    assert "someone" not in key and "example.com" not in key and object_id not in key


def test_entry_round_trips_through_json(audit_log, mock_s3, object_id):
    audit_log.record(ACTOR, "hyperspace.update", "hyperspace", object_id, "denied", {"reason": "x"})
    (body,) = entries_for(mock_s3, object_id)

    entry = AuditEntry.from_json(body)

    assert entry.to_json() == body
    assert entry.actor == ACTOR and entry.time == FIXED_TIME


def test_record_stamps_the_current_trace_id(audit_log, mock_s3, object_id):
    span_context = trace.SpanContext(
        trace_id=0xABCDEF, span_id=1, is_remote=False, trace_flags=trace.TraceFlags(1)
    )
    with trace.use_span(trace.NonRecordingSpan(span_context)):
        assert current_request_id() == format(0xABCDEF, "032x")
        audit_log.record(ACTOR, "space.create", "space", object_id, "allowed")

    assert entries_for(mock_s3, object_id)[0]["request_id"] == format(0xABCDEF, "032x")


def test_request_id_is_none_outside_a_traced_request():
    assert current_request_id() is None


def test_record_completion_keeps_the_request_id_it_is_given(audit_log, mock_s3, object_id):
    audit_log.record_completion(
        ACTOR, "space.refresh", "space", object_id, "succeeded", request_id="f" * 32
    )

    assert entries_for(mock_s3, object_id)[0]["request_id"] == "f" * 32


def test_detail_redacts_git_userinfo():
    message = "clone of https://user:s3cret-token@github.com/o/r.git failed"

    summary = error_summary(message)

    assert "s3cret" not in summary and "user:" not in summary
    assert "https://github.com/o/r.git" in summary


def test_error_summary_keeps_only_the_first_200_characters():
    assert len(error_summary("x" * 500)) == 200


def test_audit_unavailable_when_the_store_raises():
    with pytest.raises(AuditUnavailableError) as raised:
        _failing_log().record(ACTOR, "space.create", "space", "s1", "allowed")

    assert isinstance(raised.value, ServiceError) and raised.value.status_code == 503
    assert str(raised.value) == "The audit log is unavailable; the change was not started."


def test_completion_failure_is_logged_not_raised(caplog):
    with caplog.at_level(logging.ERROR, logger="src.service.audit_log"):
        _failing_log().record_completion(ACTOR, "space.refresh", "space", "s1", "failed")

    (record,) = [r for r in caplog.records if r.getMessage() == "audit entry not written"]
    assert (record.action, record.object_type, record.object_id, record.outcome) == (
        "space.refresh", "space", "s1", "failed",
    )  # fmt: skip
    assert "sub-1234" not in caplog.text


@pytest.mark.parametrize(
    ("action", "object_type", "outcome"),
    [
        ("space.explode", "space", "allowed"),
        ("space.create", "planet", "allowed"),
        ("space.create", "space", "maybe"),
    ],
)
def test_unknown_values_are_a_programming_error(audit_log, action, object_type, outcome):
    with pytest.raises(ValueError):
        audit_log.record(ACTOR, action, object_type, "s1", outcome)


def test_detail_over_two_kilobytes_is_refused(audit_log):
    with pytest.raises(ValueError, match="2048"):
        audit_log.record(ACTOR, "space.create", "space", "s1", "allowed", {"note": "x" * 3000})


def test_actor_from_identity_prefers_sub_then_email():
    with_sub = MagicMock(sub="sub-9", email="a@b.c")
    without_sub = MagicMock(sub=None, email="a@b.c")

    assert AuditActor.from_identity(with_sub, "cognito") == AuditActor("sub-9", "cognito")
    assert AuditActor.from_identity(without_sub, "local_dev") == AuditActor("a@b.c", "local_dev")
    assert AuditActor.from_identity(None, "cognito") == AuditActor("anonymous", "anonymous")


def test_actions_are_the_shared_contract():
    assert "space.delete" in ACTIONS and "hyperspace.overview" in ACTIONS
    assert all(re.fullmatch(r"[a-z_]+(\.[a-z_]+)+", action) for action in ACTIONS)


def test_facade_exposes_the_audit_log(mock_s3, object_id):
    from src.service.codekb_service import CodeKBService

    service = CodeKBService.instance()
    service.audit.record(ACTOR, "space.create", "space", object_id, "allowed")

    assert isinstance(service.audit, AuditLog)
    assert json.dumps(entries_for(mock_s3, object_id)[0]["object"]) == json.dumps(
        {"type": "space", "id": object_id}
    )
