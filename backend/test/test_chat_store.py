"""ChatStore against moto: the deployment salt, owner keys, the size cap and per-owner deletes."""

import json
from unittest.mock import patch
from uuid import uuid4

import pytest

from src.persistence.chat_store import (
    CHATS_PREFIX,
    SALT_KEY,
    ChatStore,
    is_valid_chat_id,
)
from src.persistence.conditional_store import ConditionalObjectStore, ConditionalStoreError

BUCKET = "codekb-knowledgebase"


@pytest.fixture
def conditional_store(mock_s3) -> ConditionalObjectStore:
    return ConditionalObjectStore(mock_s3, BUCKET)


@pytest.fixture
def chat_store(conditional_store) -> ChatStore:
    return ChatStore(conditional_store)


@pytest.fixture
def subject() -> str:
    return f"sub-{uuid4().hex}"


def new_chat_id() -> str:
    return uuid4().hex


def chat_body(chat_id: str, subject: str, *, history_pairs: int = 1, text: str = "x") -> dict:
    history = []
    for turn in range(history_pairs):
        history.append({"role": "user", "content": f"{turn}:{text}"})
        history.append({"role": "assistant", "content": f"{turn}:{text}"})
    return {
        "schema_version": 1,
        "chat_id": chat_id,
        "owner_subject": subject,
        "title": "a title",
        "updated_at": "2032-01-01T00:00:00+00:00",
        "history": history,
    }


def test_salt_created_once_across_two_stores(conditional_store):
    conditional_store.delete(SALT_KEY)
    first = ChatStore(conditional_store)
    second = ChatStore(conditional_store)

    first_key = first.owner_key("sub-shared")
    second_key = second.owner_key("sub-shared")

    assert first_key == second_key
    stored, _ = conditional_store.read_json(SALT_KEY)
    assert stored["schema_version"] == 1
    assert len(stored["salt"]) == 64
    assert stored["created_at"]


def test_salt_is_read_from_the_bucket_once_per_store(conditional_store):
    store = ChatStore(conditional_store)
    store.owner_key("sub-a")

    with patch.object(conditional_store, "read_json") as read_json:
        store.owner_key("sub-b")

    read_json.assert_not_called()


def test_losing_the_salt_race_uses_the_winners_salt(conditional_store):
    conditional_store.delete(SALT_KEY)
    winner = ChatStore(conditional_store)
    winner_key = winner.owner_key("sub-race")
    loser = ChatStore(conditional_store)
    real_read = conditional_store.read_json
    reads: list[str] = []

    def read_missing_once(key):
        reads.append(key)
        return None if len(reads) == 1 else real_read(key)

    with patch.object(conditional_store, "read_json", side_effect=read_missing_once):
        loser_key = loser.owner_key("sub-race")

    assert loser_key == winner_key
    assert reads == [SALT_KEY, SALT_KEY]


def test_owner_key_has_no_subject(chat_store, subject):
    key = chat_store.owner_key(subject)

    assert len(key) == 64
    assert set(key) <= set("0123456789abcdef")
    assert subject not in key
    assert chat_store.owner_key(subject) == key
    assert chat_store.owner_key(subject + "x") != key


def test_object_key_holds_no_subject_and_the_body_does(chat_store, conditional_store, subject):
    chat_id = new_chat_id()

    chat_store.put(subject, chat_body(chat_id, subject))

    keys = conditional_store.list_keys(f"{CHATS_PREFIX}{chat_store.owner_key(subject)}/")
    assert keys == [f"{CHATS_PREFIX}{chat_store.owner_key(subject)}/{chat_id}.json"]
    assert subject not in keys[0]
    assert chat_store.get(subject, chat_id)["owner_subject"] == subject


def test_get_of_an_unknown_chat_is_none(chat_store, subject):
    assert chat_store.get(subject, new_chat_id()) is None


def test_another_subject_cannot_read_a_chat(chat_store, subject):
    chat_id = new_chat_id()
    chat_store.put(subject, chat_body(chat_id, subject))

    assert chat_store.get(subject + "-other", chat_id) is None


@pytest.mark.parametrize("bad_id", ["", "../x", "A" * 32, "a" * 31, "a" * 33, "g" * 32])
def test_a_malformed_chat_id_is_refused_before_any_key_is_built(chat_store, subject, bad_id):
    assert not is_valid_chat_id(bad_id)
    with pytest.raises(ValueError):
        chat_store.get(subject, bad_id)
    with pytest.raises(ValueError):
        chat_store.delete(subject, bad_id)


def test_a_valid_chat_id_is_32_lowercase_hex():
    assert is_valid_chat_id(uuid4().hex)


def test_put_replaces_the_whole_object(chat_store, subject):
    chat_id = new_chat_id()
    chat_store.put(subject, chat_body(chat_id, subject, history_pairs=1))
    chat_store.put(subject, chat_body(chat_id, subject, history_pairs=3))

    assert len(chat_store.get(subject, chat_id)["history"]) == 6


def test_put_returns_the_stored_size(chat_store, conditional_store, subject):
    chat_id = new_chat_id()

    size = chat_store.put(subject, chat_body(chat_id, subject))

    key = f"{CHATS_PREFIX}{chat_store.owner_key(subject)}/{chat_id}.json"
    assert size == len(json.dumps(conditional_store.read_json(key)[0]).encode("utf-8"))


def test_cap_truncates_oldest_pairs(chat_store, subject):
    chat_id = new_chat_id()
    body = chat_body(chat_id, subject, history_pairs=6, text="y" * 400)
    with patch("src.persistence.chat_store.get_positive_int", return_value=2000):
        size = chat_store.put(subject, body)

    stored = chat_store.get(subject, chat_id)
    assert size <= 2000
    assert stored["truncated"] is True
    kept = stored["history"]
    assert 0 < len(kept) < 12
    assert len(kept) % 2 == 0
    assert kept[0]["role"] == "user"
    assert kept[-1]["content"] == "5:" + "y" * 400
    assert kept[0]["content"].startswith(f"{6 - len(kept) // 2}:")


def test_a_body_under_the_cap_is_not_marked_truncated(chat_store, subject):
    chat_id = new_chat_id()

    chat_store.put(subject, chat_body(chat_id, subject, history_pairs=3))

    assert "truncated" not in chat_store.get(subject, chat_id)


def test_a_single_pair_over_the_cap_is_still_saved_without_history(chat_store, subject):
    chat_id = new_chat_id()
    body = chat_body(chat_id, subject, history_pairs=1, text="z" * 5000)
    with patch("src.persistence.chat_store.get_positive_int", return_value=1000):
        chat_store.put(subject, body)

    stored = chat_store.get(subject, chat_id)
    assert stored["history"] == []
    assert stored["truncated"] is True


def test_list_is_newest_first_and_limited(chat_store, subject):
    for day in (3, 1, 4, 2):
        body = chat_body(new_chat_id(), subject)
        body["updated_at"] = f"2032-01-0{day}T00:00:00+00:00"
        chat_store.put(subject, body)

    listed = chat_store.list(subject, limit=3)

    assert [item["updated_at"][:10] for item in listed] == [
        "2032-01-04",
        "2032-01-03",
        "2032-01-02",
    ]


def test_list_returns_only_the_callers_chats(chat_store, subject):
    mine = new_chat_id()
    chat_store.put(subject, chat_body(mine, subject))
    chat_store.put(subject + "-other", chat_body(new_chat_id(), subject + "-other"))

    assert [item["chat_id"] for item in chat_store.list(subject, limit=10)] == [mine]


def test_delete_removes_the_chat_and_reports_whether_it_existed(chat_store, subject):
    chat_id = new_chat_id()
    chat_store.put(subject, chat_body(chat_id, subject))

    assert chat_store.delete(subject, chat_id) is True
    assert chat_store.get(subject, chat_id) is None
    assert chat_store.delete(subject, chat_id) is False


def test_delete_all_removes_only_that_owner(chat_store, subject):
    other = subject + "-other"
    for _ in range(3):
        chat_store.put(subject, chat_body(new_chat_id(), subject))
    kept = new_chat_id()
    chat_store.put(other, chat_body(kept, other))

    removed = chat_store.delete_all(subject)

    assert removed == 3
    assert chat_store.list(subject, limit=10) == []
    assert [item["chat_id"] for item in chat_store.list(other, limit=10)] == [kept]


def test_delete_all_never_removes_the_salt(chat_store, conditional_store, subject):
    chat_store.put(subject, chat_body(new_chat_id(), subject))

    chat_store.delete_all(subject)

    assert conditional_store.read_json(SALT_KEY) is not None


def test_a_failing_bucket_surfaces_as_a_store_error(conditional_store, subject):
    store = ChatStore(conditional_store)
    with patch.object(conditional_store, "read_json", side_effect=ConditionalStoreError("down")):
        with pytest.raises(ConditionalStoreError):
            store.get(subject, new_chat_id())
