"""The audit query service and GET /api/audit: filters, newest-first paging, caps and the read entry."""

import base64
import json
import logging
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

import src.api.auth as auth_mod
from src.api.app import authz_exception_handler
from src.api.routes import audit as audit_route
from src.authz.errors import AuthzError
from src.core.config import ConfigurationManager
from src.persistence.audit_store import AuditStore
from src.persistence.conditional_store import ConditionalObjectStore, ConditionalStoreError
from src.service.audit_log import AuditActor, AuditLog
from src.service.audit_query import (
    AuditFilter,
    AuditQueryService,
    decode_cursor,
    encode_cursor,
)
from src.service.codekb_service import CodeKBService
from src.service.errors import AuditUnavailableError
from test.audit_support import entries_for

BUCKET = "codekb-knowledgebase"
ACTOR = AuditActor(subject="sub-writer", auth_mode="cognito")
LOCAL_DEV_SUBJECT = "local-dev"


def at(year: int, month: int, day: int, hour: int = 12, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=timezone.utc)


def month_filter(year: int, month: int, **narrowing: str | None) -> AuditFilter:
    """A filter spanning one whole month; a test owns its month so shared moto data never mixes in."""
    return AuditFilter(
        space=narrowing.get("space"),
        user=narrowing.get("user"),
        action=narrowing.get("action"),
        start=at(year, month, 1, 0),
        end=at(year, month, 28, 23, 59),
    )


@pytest.fixture
def audit_store(mock_s3) -> AuditStore:
    return AuditStore(ConditionalObjectStore(mock_s3, BUCKET))


@pytest.fixture
def space_id() -> str:
    return f"space-{uuid4().hex[:8]}"


def seed(
    audit_store: AuditStore,
    when: datetime,
    object_id: str,
    *,
    subject: str = "sub-writer",
    action: str = "space.refresh",
    object_type: str = "space",
) -> None:
    actor = AuditActor(subject=subject, auth_mode="cognito")
    AuditLog(audit_store, clock=lambda: when).record(
        actor, action, object_type, object_id, "succeeded"
    )


def times(entries: list[dict]) -> list[str]:
    return [entry["time"] for entry in entries]


def page_through(service: AuditQueryService, flt: AuditFilter, limit: int) -> list[list[dict]]:
    pages: list[list[dict]] = []
    cursor = None
    while True:
        entries, cursor = service.query(flt, cursor, limit)
        pages.append(entries)
        if cursor is None:
            return pages
        assert len(pages) < 50, "paging did not terminate"


def test_filters_by_space_newest_first_across_days(audit_store, space_id):
    other = f"other-{uuid4().hex[:8]}"
    seed(audit_store, at(2032, 1, 10, 10), space_id)
    seed(audit_store, at(2032, 1, 10, 11), other)
    seed(audit_store, at(2032, 1, 11, 9), space_id)
    seed(audit_store, at(2032, 1, 12, 12), space_id)
    seed(audit_store, at(2032, 1, 12, 8), other)

    entries, next_cursor = AuditQueryService(audit_store, max_days=31).query(
        month_filter(2032, 1, space=space_id), None, 50
    )

    assert times(entries) == [
        at(2032, 1, 12, 12).isoformat(),
        at(2032, 1, 11, 9).isoformat(),
        at(2032, 1, 10, 10).isoformat(),
    ]
    assert {entry["object"]["id"] for entry in entries} == {space_id}
    assert next_cursor is None


def test_space_filter_matches_space_and_settings_objects_only(audit_store, space_id):
    seed(audit_store, at(2032, 2, 3, 10), space_id, object_type="space")
    seed(audit_store, at(2032, 2, 3, 11), space_id, object_type="settings")
    seed(audit_store, at(2032, 2, 3, 12), space_id, object_type="hyperspace")

    entries, _ = AuditQueryService(audit_store, max_days=31).query(
        month_filter(2032, 2, space=space_id), None, 50
    )

    assert [entry["object"]["type"] for entry in entries] == ["settings", "space"]


def test_user_and_action_filters_are_exact_matches(audit_store, space_id):
    seed(audit_store, at(2032, 3, 4, 10), space_id, subject="sub-ann", action="space.refresh")
    seed(audit_store, at(2032, 3, 4, 11), space_id, subject="sub-ann", action="space.delete")
    seed(audit_store, at(2032, 3, 4, 12), space_id, subject="sub-annabel", action="space.delete")
    service = AuditQueryService(audit_store, max_days=31)

    by_user, _ = service.query(month_filter(2032, 3, space=space_id, user="sub-ann"), None, 50)
    by_action, _ = service.query(
        month_filter(2032, 3, space=space_id, action="space.delete"), None, 50
    )
    by_both, _ = service.query(
        month_filter(2032, 3, space=space_id, user="sub-ann", action="space.delete"), None, 50
    )

    assert [entry["actor"]["subject"] for entry in by_user] == ["sub-ann", "sub-ann"]
    assert [entry["actor"]["subject"] for entry in by_action] == ["sub-annabel", "sub-ann"]
    assert [entry["action"] for entry in by_both] == ["space.delete"]


def test_entries_outside_the_time_range_are_left_out_on_the_boundary_days(audit_store, space_id):
    seed(audit_store, at(2032, 4, 5, 8), space_id)
    seed(audit_store, at(2032, 4, 5, 13), space_id)
    seed(audit_store, at(2032, 4, 6, 9), space_id)
    seed(audit_store, at(2032, 4, 6, 15), space_id)
    flt = AuditFilter(
        space=space_id, user=None, action=None, start=at(2032, 4, 5, 10), end=at(2032, 4, 6, 12)
    )

    entries, _ = AuditQueryService(audit_store, max_days=31).query(flt, None, 50)

    assert times(entries) == [at(2032, 4, 6, 9).isoformat(), at(2032, 4, 5, 13).isoformat()]


def test_cursor_pages_without_duplicates_or_gaps(audit_store, space_id):
    moments = [at(2032, 5, 2, 9), at(2032, 5, 2, 10), at(2032, 5, 3, 9), at(2032, 5, 4, 9)]
    moments.append(at(2032, 5, 4, 10))
    for moment in moments:
        seed(audit_store, moment, space_id)

    pages = page_through(
        AuditQueryService(audit_store, max_days=31), month_filter(2032, 5, space=space_id), 2
    )

    assert [len(page) for page in pages] == [2, 2, 1]
    assert [time for page in pages for time in times(page)] == [
        moment.isoformat() for moment in sorted(moments, reverse=True)
    ]


def test_no_cursor_when_the_page_ends_exactly_at_the_last_match(audit_store, space_id):
    for hour in (9, 10, 11, 12):
        seed(audit_store, at(2032, 6, 2, hour), space_id)
    service = AuditQueryService(audit_store, max_days=31)
    flt = month_filter(2032, 6, space=space_id)

    first, cursor = service.query(flt, None, 2)
    second, last_cursor = service.query(flt, cursor, 2)

    assert (len(first), len(second), last_cursor) == (2, 2, None)


def test_scan_cap_returns_a_partial_page_with_a_resume_cursor(audit_store, space_id):
    for hour in range(8, 13):
        seed(audit_store, at(2032, 7, 2, hour), space_id)
    service = AuditQueryService(audit_store, max_days=31, max_keys=2)
    flt = month_filter(2032, 7, space=space_id)

    first, cursor = service.query(flt, None, 50)

    assert len(first) == 2 and cursor is not None
    pages = page_through(service, flt, 50)
    assert [len(page) for page in pages] == [2, 2, 1]
    assert [time for page in pages for time in times(page)] == [
        at(2032, 7, 2, hour).isoformat() for hour in range(12, 7, -1)
    ]


def test_keys_that_do_not_match_still_count_toward_the_cap_and_are_not_dropped(
    audit_store, space_id
):
    for hour in range(12, 16):
        seed(audit_store, at(2032, 8, 2, hour), f"noise-{uuid4().hex[:6]}")
    seed(audit_store, at(2032, 8, 2, 9), space_id)
    service = AuditQueryService(audit_store, max_days=31, max_keys=2)
    flt = month_filter(2032, 8, space=space_id)

    first, cursor = service.query(flt, None, 50)
    pages = page_through(service, flt, 50)

    assert first == [] and cursor is not None
    assert [time for page in pages for time in times(page)] == [at(2032, 8, 2, 9).isoformat()]


def test_day_cap_returns_a_partial_page_and_the_next_page_resumes_at_the_next_day(
    audit_store, space_id
):
    for day in (2, 3, 4, 5):
        seed(audit_store, at(2032, 9, day, 10), space_id)
    service = AuditQueryService(audit_store, max_days=2)
    flt = month_filter(2032, 9, space=space_id)

    first, cursor = service.query(flt, None, 50)
    pages = page_through(service, flt, 50)

    assert times(first) == []
    assert cursor is not None
    assert [time for page in pages for time in times(page)] == [
        at(2032, 9, day, 10).isoformat() for day in (5, 4, 3, 2)
    ]


def test_a_body_that_cannot_be_read_as_an_entry_is_skipped_and_logged(
    audit_store, mock_s3, space_id, caplog
):
    seed(audit_store, at(2032, 10, 2, 10), space_id)
    bad_key = AuditStore.day_prefix(date(2032, 10, 2)) + "235959000000Z-" + "b" * 32 + ".json"
    ConditionalObjectStore(mock_s3, BUCKET).create_json(bad_key, {"unexpected": True})

    with caplog.at_level(logging.WARNING, logger="src.service.audit_query"):
        entries, _ = AuditQueryService(audit_store, max_days=31).query(
            month_filter(2032, 10), None, 50
        )

    assert [entry["object"]["id"] for entry in entries] == [space_id]
    assert [
        record.key for record in caplog.records if record.getMessage() == "audit entry skipped"
    ] == [bad_key]


def test_a_key_that_vanishes_between_listing_and_reading_is_skipped(
    audit_store, space_id, monkeypatch
):
    seed(audit_store, at(2032, 11, 2, 10), space_id)
    seed(audit_store, at(2032, 11, 2, 11), space_id)
    vanished = audit_store.list_day(date(2032, 11, 2), None, 10)[-1]
    original_read = audit_store.read
    monkeypatch.setattr(
        audit_store, "read", lambda key: None if key == vanished else original_read(key)
    )

    entries, _ = AuditQueryService(audit_store, max_days=31).query(
        month_filter(2032, 11, space=space_id), None, 50
    )

    assert times(entries) == [at(2032, 11, 2, 10).isoformat()]


def test_query_logs_counts_and_no_filter_values(audit_store, space_id, caplog):
    seed(audit_store, at(2032, 12, 2, 10), space_id, subject="sub-secret-person")

    with caplog.at_level(logging.INFO, logger="src.service.audit_query"):
        AuditQueryService(audit_store, max_days=31).query(
            month_filter(2032, 12, space=space_id, user="sub-secret-person"), None, 50
        )

    (record,) = [entry for entry in caplog.records if entry.getMessage() == "audit query"]
    assert (record.days_scanned, record.keys_read, record.returned) == (28, 1, 1)
    assert "sub-secret-person" not in caplog.text and space_id not in caplog.text


START = at(2033, 1, 1, 0)
END = at(2033, 1, 20, 0)


def raw_cursor(payload) -> str:
    return base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")


def test_cursor_round_trips():
    key = AuditStore.day_prefix(date(2033, 1, 10)) + "101010000000Z-" + "a" * 32 + ".json"

    assert decode_cursor(encode_cursor(date(2033, 1, 10), key), START, END) == (
        date(2033, 1, 10),
        key,
    )


def test_cursor_is_url_safe_without_padding():
    cursor = encode_cursor(date(2033, 1, 10), AuditStore.day_prefix(date(2033, 1, 10)) + "~")

    assert "=" not in cursor and "+" not in cursor and "/" not in cursor


@pytest.mark.parametrize(
    "cursor",
    [
        "!!not base64!!",
        base64.urlsafe_b64encode(b"not json").decode(),
        raw_cursor(["a", "list"]),
        raw_cursor({"day": "2033-01-10"}),
        raw_cursor({"after": "audit/2033/01/10/x"}),
        raw_cursor({"day": "10 January", "after": "audit/2033/01/10/x"}),
        raw_cursor({"day": 20330110, "after": "audit/2033/01/10/x"}),
        raw_cursor({"day": "2033-01-10", "after": 5}),
    ],
)
def test_malformed_cursor_is_rejected(cursor):
    with pytest.raises(ValueError):
        decode_cursor(cursor, START, END)


def test_cursor_outside_range_rejected():
    before = encode_cursor(date(2032, 12, 31), AuditStore.day_prefix(date(2032, 12, 31)) + "~")
    after = encode_cursor(date(2033, 1, 21), AuditStore.day_prefix(date(2033, 1, 21)) + "~")

    for cursor in (before, after):
        with pytest.raises(ValueError):
            decode_cursor(cursor, START, END)


def test_cursor_key_must_stay_inside_its_day():
    other_day_key = AuditStore.day_prefix(date(2033, 1, 11)) + "~"

    with pytest.raises(ValueError):
        decode_cursor(encode_cursor(date(2033, 1, 10), other_day_key), START, END)
    with pytest.raises(ValueError):
        decode_cursor(encode_cursor(date(2033, 1, 10), "spaces/some-space/status.json"), START, END)


def test_the_service_refuses_a_cursor_outside_the_filter_range(audit_store):
    stale = encode_cursor(date(2020, 1, 1), AuditStore.day_prefix(date(2020, 1, 1)) + "~")

    with pytest.raises(ValueError):
        AuditQueryService(audit_store, max_days=31).query(month_filter(2033, 1), stale, 10)


# --- GET /api/audit ---


@pytest.fixture
def svc() -> CodeKBService:
    return CodeKBService.instance()


@pytest.fixture
def client(svc):
    app = FastAPI()
    app.include_router(audit_route.router, prefix="/api/audit")
    app.add_exception_handler(AuthzError, authz_exception_handler)
    with patch.object(auth_mod, "_REQUIRE_AUTH", False):
        with TestClient(app, raise_server_exceptions=False) as test_client:
            yield test_client


@contextmanager
def administrators(*subjects: str):
    values = {"authz.admin_subjects": list(subjects), "authz.admin_groups": []}
    with patch(
        "src.authz.deployment_permissions.get_config",
        side_effect=lambda key, default=None: values.get(key, default),
    ):
        yield


@pytest.fixture
def admin():
    with administrators(LOCAL_DEV_SUBJECT):
        yield


def whole_year(year: int) -> dict[str, str]:
    return {"from": f"{year}-01-01T00:00:00Z", "to": f"{year}-01-31T00:00:00Z"}


def test_non_admin_gets_403(client, space_id):
    with administrators("someone-else"):
        response = client.get("/api/audit", params={"space": space_id})

    assert response.status_code == 403
    assert response.json()["error"] == "permission_denied"


def test_nobody_is_an_administrator_by_default(client, space_id):
    with administrators():
        assert client.get("/api/audit", params={"space": space_id}).status_code == 403


def test_denied_request_reads_no_entries_and_writes_no_read_entry(client, svc, space_id):
    with administrators("someone-else"):
        client.get("/api/audit", params={"space": space_id})

    assert [
        body
        for body in entries_for(svc.kb_manager.s3_client, "audit")
        if body["detail"] and body["detail"]["filters"]["space"] == space_id
    ] == []


def test_admin_filters_by_space_newest_first(client, admin, audit_store, space_id):
    other = f"other-{uuid4().hex[:8]}"
    seed(audit_store, at(2034, 1, 5, 10), space_id)
    seed(audit_store, at(2034, 1, 6, 10), other)
    seed(audit_store, at(2034, 1, 7, 10), space_id)
    seed(audit_store, at(2034, 1, 9, 10), space_id)

    response = client.get("/api/audit", params={"space": space_id, **whole_year(2034)})

    assert response.status_code == 200
    body = response.json()
    assert times(body["entries"]) == [
        at(2034, 1, 9, 10).isoformat(),
        at(2034, 1, 7, 10).isoformat(),
        at(2034, 1, 5, 10).isoformat(),
    ]
    assert body["next_cursor"] is None
    assert set(body["entries"][0]) == {
        "schema_version", "entry_id", "time", "actor", "action", "object", "outcome",
        "detail", "request_id",
    }  # fmt: skip


def test_cursor_pages_through_the_route(client, admin, audit_store, space_id):
    for day in range(2, 7):
        seed(audit_store, at(2035, 1, day, 10), space_id)
    params = {"space": space_id, "limit": 2, **whole_year(2035)}

    collected: list[str] = []
    cursor = None
    for _ in range(5):
        response = client.get(
            "/api/audit", params={**params, **({"cursor": cursor} if cursor else {})}
        )
        assert response.status_code == 200
        collected += times(response.json()["entries"])
        cursor = response.json()["next_cursor"]
        if cursor is None:
            break

    assert collected == [at(2035, 1, day, 10).isoformat() for day in range(6, 1, -1)]
    assert cursor is None


def test_default_window_is_the_last_seven_days(client, admin, audit_store):
    subject = f"sub-{uuid4().hex[:8]}"
    now = datetime.now(timezone.utc)
    seed(audit_store, now - timedelta(days=2), "recent-space", subject=subject)
    seed(audit_store, now - timedelta(days=9), "old-space", subject=subject)

    response = client.get("/api/audit", params={"user": subject})
    widened = client.get(
        "/api/audit",
        params={"user": subject, "from": (now - timedelta(days=12)).isoformat()},
    )

    assert [entry["object"]["id"] for entry in response.json()["entries"]] == ["recent-space"]
    assert [entry["object"]["id"] for entry in widened.json()["entries"]] == [
        "recent-space",
        "old-space",
    ]


def test_a_time_without_an_offset_is_read_as_utc(client, admin, audit_store, space_id):
    seed(audit_store, at(2036, 1, 5, 0, 30), space_id)

    response = client.get(
        "/api/audit",
        params={"space": space_id, "from": "2036-01-05T00:00:00", "to": "2036-01-05T01:00:00"},
    )

    assert len(response.json()["entries"]) == 1


def test_range_over_max_days_422(client, admin):
    response = client.get(
        "/api/audit", params={"from": "2036-01-01T00:00:00Z", "to": "2036-02-02T00:00:00Z"}
    )

    assert response.status_code == 422
    assert response.json() == {"detail": "The time range may not exceed 31 days."}


def test_range_limit_follows_the_configured_days(client, admin):
    with patch.object(audit_route, "get_positive_int", return_value=2):
        response = client.get(
            "/api/audit", params={"from": "2036-01-01T00:00:00Z", "to": "2036-01-04T00:00:00Z"}
        )

    assert response.status_code == 422
    assert response.json() == {"detail": "The time range may not exceed 2 days."}


def test_range_of_exactly_max_days_is_accepted(client, admin):
    response = client.get(
        "/api/audit", params={"from": "2036-01-01T00:00:00Z", "to": "2036-02-01T00:00:00Z"}
    )

    assert response.status_code == 200


def test_from_after_to_422(client, admin):
    response = client.get(
        "/api/audit", params={"from": "2036-01-05T00:00:00Z", "to": "2036-01-04T00:00:00Z"}
    )

    assert response.status_code == 422
    assert response.json() == {"detail": "The start of the time range is after its end."}


def test_invalid_cursor_422(client, admin):
    response = client.get("/api/audit", params={"cursor": "garbage", **whole_year(2036)})

    assert response.status_code == 422
    assert response.json() == {"detail": "Invalid cursor."}


def test_cursor_from_another_range_is_422(client, admin):
    stale = encode_cursor(date(2020, 1, 1), AuditStore.day_prefix(date(2020, 1, 1)) + "~")

    response = client.get("/api/audit", params={"cursor": stale, **whole_year(2036)})

    assert response.status_code == 422
    assert response.json() == {"detail": "Invalid cursor."}


@pytest.mark.parametrize(
    "params",
    [{"action": "space.explode"}, {"limit": 0}, {"limit": 201}, {"from": "not a time"}],
)
def test_invalid_parameters_422(client, admin, params):
    assert client.get("/api/audit", params=params).status_code == 422


def test_an_overlong_filter_value_is_refused_so_the_read_entry_always_fits(client, admin):
    assert client.get("/api/audit", params={"user": "u" * 129}).status_code == 422
    assert client.get("/api/audit", params={"space": "s" * 129}).status_code == 422


def test_every_known_action_is_accepted(client, admin):
    assert client.get("/api/audit", params={"action": "audit.read"}).status_code == 200


def test_query_writes_audit_read_entry(client, admin, svc, space_id):
    response = client.get(
        "/api/audit",
        params={
            "space": space_id,
            "user": "sub-asked",
            "action": "space.delete",
            **whole_year(2037),
        },
    )

    assert response.status_code == 200
    (entry,) = [
        body
        for body in entries_for(svc.kb_manager.s3_client, "audit")
        if body["detail"]["filters"]["space"] == space_id
    ]
    assert entry["action"] == "audit.read"
    assert entry["object"] == {"type": "settings", "id": "audit"}
    assert entry["outcome"] == "succeeded"
    assert entry["actor"]["subject"] == LOCAL_DEV_SUBJECT
    assert entry["detail"] == {
        "filters": {
            "space": space_id,
            "user": "sub-asked",
            "action": "space.delete",
            "from": "2037-01-01T00:00:00+00:00",
            "to": "2037-01-31T00:00:00+00:00",
        }
    }


def test_the_read_entry_is_written_once_per_query_not_per_page(client, admin, svc, space_id):
    client.get("/api/audit", params={"space": space_id, **whole_year(2037)})
    client.get("/api/audit", params={"space": space_id, **whole_year(2037)})

    assert (
        len(
            [
                body
                for body in entries_for(svc.kb_manager.s3_client, "audit")
                if body["detail"]["filters"]["space"] == space_id
            ]
        )
        == 2
    )


def test_when_the_read_entry_cannot_be_written_nothing_is_returned(
    client, admin, svc, audit_store, space_id, monkeypatch
):
    seed(audit_store, at(2038, 1, 5, 10), space_id)
    monkeypatch.setattr(
        svc.audit, "record", lambda *args, **kwargs: (_ for _ in ()).throw(AuditUnavailableError())
    )

    response = client.get("/api/audit", params={"space": space_id, **whole_year(2038)})

    assert response.status_code == 503
    assert "entries" not in response.json()


def test_a_bucket_failure_while_reading_is_503_and_writes_no_read_entry(
    client, admin, svc, space_id, monkeypatch
):
    def unreachable(self, day, start_after, limit):
        raise ConditionalStoreError("bucket unreachable")

    monkeypatch.setattr(AuditStore, "list_day", unreachable)

    response = client.get("/api/audit", params={"space": space_id, **whole_year(2038)})

    assert response.status_code == 503
    assert [
        body
        for body in entries_for(svc.kb_manager.s3_client, "audit")
        if body["detail"] and body["detail"]["filters"]["space"] == space_id
    ] == []


def test_the_query_range_setting_defaults_to_31_days_and_has_an_environment_override(monkeypatch):
    default = ConfigurationManager()
    default.load_configuration()
    monkeypatch.setenv("CODEKB_AUDIT_QUERY_MAX_DAYS", "10")
    overridden = ConfigurationManager()
    overridden.load_configuration()

    assert int(default.get_config_value("audit.query_max_days")) == 31
    assert int(overridden.get_config_value("audit.query_max_days")) == 10
