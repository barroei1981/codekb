"""The listing and deleting operations the retention job needs from the object stores."""

from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

import pytest

from src.persistence.audit_store import AuditStore
from src.persistence.chat_store import SALT_KEY, ChatStore
from src.persistence.conditional_store import ConditionalObjectStore


@pytest.fixture
def conditional_store(mock_s3) -> ConditionalObjectStore:
    bucket = f"retention-stores-{uuid4().hex}"
    mock_s3.create_bucket(Bucket=bucket)
    return ConditionalObjectStore(mock_s3, bucket)


def entry_time(year: int, month: int, day: int) -> datetime:
    return datetime(year, month, day, 10, 0, 0, tzinfo=timezone.utc)


def test_list_child_prefixes_returns_only_the_next_level(conditional_store):
    conditional_store.put_json("audit/2031/03/20/a.json", {})
    conditional_store.put_json("audit/2031/04/01/b.json", {})
    conditional_store.put_json("audit/2032/01/01/c.json", {})
    conditional_store.put_json("audit/loose.json", {})

    assert conditional_store.list_child_prefixes("audit/") == ["audit/2031/", "audit/2032/"]
    assert conditional_store.list_child_prefixes("audit/2031/") == [
        "audit/2031/03/",
        "audit/2031/04/",
    ]


def test_list_child_prefixes_pages_past_one_thousand(conditional_store):
    for index in range(1001):
        conditional_store.put_json(f"wide/{index:04d}/x.json", {})

    assert len(conditional_store.list_child_prefixes("wide/")) == 1001


def test_list_modified_gives_each_key_with_its_modification_time(conditional_store):
    before = datetime.now(timezone.utc) - timedelta(minutes=1)
    conditional_store.put_json("stamped/one.json", {})

    [(key, modified)] = conditional_store.list_modified("stamped/")

    assert key == "stamped/one.json"
    assert modified.tzinfo is not None
    assert before < modified < datetime.now(timezone.utc) + timedelta(minutes=1)


def test_delete_keys_removes_them_in_batches_and_reports_none_failed(conditional_store):
    keys = [f"bulk/{index:04d}.json" for index in range(2001)]
    for key in keys:
        conditional_store.put_json(key, {})
    conditional_store.put_json("kept/one.json", {})

    assert conditional_store.delete_keys(keys) == []

    assert conditional_store.list_keys("bulk/", limit=10) == []
    assert conditional_store.list_keys("kept/") == ["kept/one.json"]


def test_delete_keys_returns_the_keys_s3_refuses(conditional_store):
    class RefusingClient:
        def delete_objects(self, **request):
            return {"Errors": [{"Key": "bulk/b.json", "Code": "AccessDenied"}]}

    store = ConditionalObjectStore(RefusingClient(), "bucket")

    assert store.delete_keys(["bulk/a.json", "bulk/b.json"]) == ["bulk/b.json"]


def test_days_before_walks_years_months_and_days_up_to_the_cutoff(conditional_store):
    audit_store = AuditStore(conditional_store)
    for year, month, day in [(2030, 12, 31), (2031, 3, 1), (2031, 3, 20), (2031, 4, 2)]:
        audit_store.put(entry_time(year, month, day), uuid4().hex, {})

    assert audit_store.days_before(date(2031, 3, 20)) == [date(2030, 12, 31), date(2031, 3, 1)]
    assert audit_store.days_before(date(2030, 1, 1)) == []


def test_delete_day_removes_the_whole_day_and_nothing_else(conditional_store):
    audit_store = AuditStore(conditional_store)
    for _ in range(3):
        audit_store.put(entry_time(2031, 3, 1), uuid4().hex, {})
    audit_store.put(entry_time(2031, 3, 2), uuid4().hex, {})

    assert audit_store.delete_day(date(2031, 3, 1)) == (3, 0)

    assert audit_store.list_day(date(2031, 3, 1), None, 10) == []
    assert len(audit_store.list_day(date(2031, 3, 2), None, 10)) == 1
    assert audit_store.delete_day(date(2031, 3, 1)) == (0, 0)


def chat_body(chat_id: str, subject: str, updated_at: datetime) -> dict:
    return {
        "schema_version": 1,
        "chat_id": chat_id,
        "owner_subject": subject,
        "title": "t",
        "updated_at": updated_at.isoformat(),
        "history": [],
    }


def test_delete_older_than_deletes_by_the_updated_at_in_each_chat(conditional_store):
    chat_store = ChatStore(conditional_store)
    now = datetime.now(timezone.utc) + timedelta(days=400)
    old_id, new_id, other_id = uuid4().hex, uuid4().hex, uuid4().hex
    chat_store.put("sub-a", chat_body(old_id, "sub-a", now - timedelta(days=100)))
    chat_store.put("sub-a", chat_body(new_id, "sub-a", now - timedelta(days=10)))
    chat_store.put("sub-b", chat_body(other_id, "sub-b", now - timedelta(days=200)))

    assert chat_store.delete_older_than(now - timedelta(days=90)) == (2, 0)

    assert chat_store.get("sub-a", old_id) is None
    assert chat_store.get("sub-a", new_id) is not None
    assert chat_store.get("sub-b", other_id) is None


def test_delete_older_than_never_deletes_the_salt(conditional_store):
    chat_store = ChatStore(conditional_store)
    owner_key = chat_store.owner_key("sub-a")

    chat_store.delete_older_than(datetime.now(timezone.utc) + timedelta(days=3650))

    assert conditional_store.read_json(SALT_KEY) is not None
    assert ChatStore(conditional_store).owner_key("sub-a") == owner_key


def test_delete_older_than_does_not_read_chats_modified_after_the_cutoff(conditional_store):
    chat_store = ChatStore(conditional_store)
    chat_id = uuid4().hex
    chat_store.put(
        "sub-a", chat_body(chat_id, "sub-a", datetime.now(timezone.utc) - timedelta(days=500))
    )
    reads: list[str] = []
    original_read = conditional_store.read_json
    conditional_store.read_json = lambda key: reads.append(key) or original_read(key)

    deleted = chat_store.delete_older_than(datetime.now(timezone.utc) - timedelta(days=90))

    assert deleted == (0, 0)
    assert [key for key in reads if key != SALT_KEY] == []
    assert chat_store.get("sub-a", chat_id) is not None
