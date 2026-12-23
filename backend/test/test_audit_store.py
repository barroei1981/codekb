"""AuditStore against moto: write-once entries under per-day prefixes."""

from datetime import date, datetime, timezone
from uuid import uuid4

import pytest

from src.persistence.audit_store import AUDIT_PREFIX, AuditStore
from src.persistence.conditional_store import ConditionalObjectStore, ConditionalStoreError

BUCKET = "codekb-knowledgebase"


@pytest.fixture
def conditional_store(mock_s3) -> ConditionalObjectStore:
    return ConditionalObjectStore(mock_s3, BUCKET)


@pytest.fixture
def audit_store(conditional_store) -> AuditStore:
    return AuditStore(conditional_store)


def _time(day: int, hour: int = 13, second: int = 1, microsecond: int = 123456) -> datetime:
    return datetime(2031, 3, day, hour, 45, second, microsecond, tzinfo=timezone.utc)


def test_key_layout_is_day_prefix_then_time_and_entry_id():
    key = AuditStore.entry_key(_time(20), "a" * 32)

    assert key == f"{AUDIT_PREFIX}2031/03/20/134501123456Z-{'a' * 32}.json"
    assert AuditStore.day_prefix(date(2031, 3, 20)) == "audit/2031/03/20/"


def test_key_time_is_converted_to_utc():
    from datetime import timedelta

    local = datetime(2031, 3, 21, 1, 0, 0, tzinfo=timezone(timedelta(hours=2)))

    assert AuditStore.entry_key(local, "b" * 32).startswith("audit/2031/03/20/230000000000Z-")


def test_put_then_read_returns_the_body(audit_store):
    entry_id = uuid4().hex
    audit_store.put(_time(21), entry_id, {"entry_id": entry_id})

    key = audit_store.list_day(date(2031, 3, 21), None, 10)[0]

    assert audit_store.read(key) == {"entry_id": entry_id}


def test_put_is_write_once_412_on_existing_key(audit_store):
    entry_id = uuid4().hex
    audit_store.put(_time(22), entry_id, {"outcome": "allowed"})

    with pytest.raises(ConditionalStoreError, match="audit entry exists"):
        audit_store.put(_time(22), entry_id, {"outcome": "succeeded"})

    key = audit_store.list_day(date(2031, 3, 22), None, 10)[0]
    assert audit_store.read(key) == {"outcome": "allowed"}


def test_retry_with_identical_body_is_success(audit_store):
    entry_id = uuid4().hex
    audit_store.put(_time(23), entry_id, {"outcome": "allowed"})

    audit_store.put(_time(23), entry_id, {"outcome": "allowed"})

    assert len(audit_store.list_day(date(2031, 3, 23), None, 10)) == 1


def test_list_day_sorted_by_time(audit_store):
    for hour in (15, 9, 12):
        entry_id = uuid4().hex
        audit_store.put(_time(24, hour=hour), entry_id, {"entry_id": entry_id, "hour": hour})

    keys = audit_store.list_day(date(2031, 3, 24), None, 10)

    assert [audit_store.read(key)["hour"] for key in keys] == [9, 12, 15]


def test_list_day_pages_with_start_after_and_limit(audit_store):
    for hour in (1, 2, 3):
        audit_store.put(_time(25, hour=hour), uuid4().hex, {"hour": hour})

    first_page = audit_store.list_day(date(2031, 3, 25), None, 2)
    second_page = audit_store.list_day(date(2031, 3, 25), first_page[-1], 2)

    assert [audit_store.read(key)["hour"] for key in first_page] == [1, 2]
    assert [audit_store.read(key)["hour"] for key in second_page] == [3]


def test_list_day_excludes_other_days(audit_store):
    audit_store.put(_time(26), uuid4().hex, {"day": 26})
    audit_store.put(_time(27), uuid4().hex, {"day": 27})

    keys = audit_store.list_day(date(2031, 3, 26), None, 10)

    assert [audit_store.read(key)["day"] for key in keys] == [26]


def test_read_missing_key_is_none(audit_store):
    assert audit_store.read("audit/2031/03/28/000000000000Z-missing.json") is None


def test_store_exposes_no_way_to_change_an_entry_or_delete_one_but_a_whole_day():
    public = {name for name in dir(AuditStore) if not name.startswith("_")}

    assert public == {
        "day_prefix",
        "days_before",
        "delete_day",
        "entry_key",
        "list_day",
        "put",
        "read",
    }
