"""ConditionalObjectStore against moto: the conditional-write semantics the space lock relies on."""

from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from botocore.exceptions import ClientError

from src.persistence.conditional_store import ConditionalObjectStore, ConditionalStoreError

BUCKET = "codekb-knowledgebase"


@pytest.fixture
def store(mock_s3) -> ConditionalObjectStore:
    return ConditionalObjectStore(mock_s3, BUCKET)


@pytest.fixture
def key() -> str:
    return f"conditional-store-test/{uuid4().hex}.json"


def test_create_json_absent_returns_etag(store, key):
    etag = store.create_json(key, {"n": 1})

    assert etag
    assert store.read_json(key) == ({"n": 1}, etag)


def test_create_json_present_returns_none(store, key):
    store.create_json(key, {"n": 1})

    assert store.create_json(key, {"n": 2}) is None
    body, _ = store.read_json(key)
    assert body == {"n": 1}


def test_replace_json_matching_etag_returns_new_etag(store, key):
    etag = store.create_json(key, {"n": 1})

    new_etag = store.replace_json(key, {"n": 2}, etag)

    assert new_etag and new_etag != etag
    assert store.read_json(key) == ({"n": 2}, new_etag)


def test_replace_json_stale_etag_returns_none(store, key):
    stale = store.create_json(key, {"n": 1})
    store.replace_json(key, {"n": 2}, stale)

    assert store.replace_json(key, {"n": 3}, stale) is None
    body, _ = store.read_json(key)
    assert body == {"n": 2}


def test_replace_json_missing_key_returns_none(store, key):
    assert store.replace_json(key, {"n": 1}, '"anything"') is None


def test_read_json_missing_key_returns_none(store, key):
    assert store.read_json(key) is None


def test_delete_if_match_removes_object(store, key):
    etag = store.create_json(key, {"n": 1})

    assert store.delete_if_match(key, etag) is True
    assert store.read_json(key) is None


def test_delete_if_match_stale_returns_false(store, key):
    stale = store.create_json(key, {"n": 1})
    store.replace_json(key, {"n": 2}, stale)

    assert store.delete_if_match(key, stale) is False
    assert store.read_json(key) is not None


def test_delete_if_match_missing_key_returns_false(store, key):
    assert store.delete_if_match(key, '"anything"') is False


def test_delete_removes_object_and_tolerates_absent_key(store, key):
    store.create_json(key, {"n": 1})

    store.delete(key)
    store.delete(key)

    assert store.read_json(key) is None


def test_list_keys_returns_prefix_in_order_after_start(store):
    prefix = f"conditional-store-list/{uuid4().hex}/"
    for name in ("c", "a", "b"):
        store.create_json(f"{prefix}{name}.json", {})

    assert store.list_keys(prefix) == [f"{prefix}{name}.json" for name in ("a", "b", "c")]
    assert store.list_keys(prefix, start_after=f"{prefix}a.json", limit=1) == [f"{prefix}b.json"]


def _client_error(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": "x"}}, "PutObject")


def test_other_client_error_raises_conditional_store_error(key):
    s3_client = MagicMock()
    s3_client.put_object.side_effect = _client_error("AccessDenied")
    store = ConditionalObjectStore(s3_client, BUCKET)

    with pytest.raises(ConditionalStoreError):
        store.create_json(key, {})
    with pytest.raises(ConditionalStoreError):
        store.replace_json(key, {}, '"etag"')


def test_conditional_request_conflict_counts_as_lost_race(key):
    s3_client = MagicMock()
    s3_client.put_object.side_effect = _client_error("ConditionalRequestConflict")
    s3_client.delete_object.side_effect = _client_error("ConditionalRequestConflict")
    store = ConditionalObjectStore(s3_client, BUCKET)

    assert store.create_json(key, {}) is None
    assert store.replace_json(key, {}, '"etag"') is None
    assert store.delete_if_match(key, '"etag"') is False


def test_unreadable_body_raises_conditional_store_error(store, key, mock_s3):
    mock_s3.put_object(Bucket=BUCKET, Key=key, Body=b"not json")

    with pytest.raises(ConditionalStoreError):
        store.read_json(key)
