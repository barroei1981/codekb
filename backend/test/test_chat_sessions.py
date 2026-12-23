"""ChatSessions and persist_chat_stream against moto: ownership, history building and the stream wrapper."""

import asyncio
import json
import logging
import threading
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from uuid import uuid4

import pytest

from src.persistence.chat_store import ChatStore
from src.persistence.conditional_store import ConditionalObjectStore, ConditionalStoreError
from src.service.chat_sessions import (
    ChatNotFoundError,
    ChatSessions,
    ChatTurn,
    persist_chat_stream,
)
from src.service.codekb_service import CodeKBService
from src.service.errors import ServiceError

BUCKET = "codekb-knowledgebase"
START = datetime(2032, 5, 1, 9, 0, tzinfo=timezone.utc)


class SteppingClock:
    """A clock that moves one minute on every reading."""

    def __init__(self) -> None:
        self._now = START - timedelta(minutes=1)

    def __call__(self) -> datetime:
        self._now += timedelta(minutes=1)
        return self._now


@pytest.fixture
def chat_store(mock_s3) -> ChatStore:
    return ChatStore(ConditionalObjectStore(mock_s3, BUCKET))


@pytest.fixture
def sessions(chat_store) -> ChatSessions:
    return ChatSessions(chat_store, clock=SteppingClock())


@pytest.fixture
def subject() -> str:
    return f"sub-{uuid4().hex}"


def turn(message: str = "What does the parser do?", **overrides) -> ChatTurn:
    fields = {
        "message": message,
        "history": [],
        "mode": "chat",
        "space_ids": ["space-a"],
        "model_id": "model-one",
    }
    return ChatTurn(**{**fields, **overrides})


def save(sessions, subject, chat_id=None, *, answer="It parses.", **turn_overrides) -> str:
    return sessions.save_answer(
        subject, chat_id, turn(**turn_overrides), answer, stopped=False, token_usage={"total": 3}
    )


def test_first_answer_creates_a_chat_the_owner_can_read(sessions, subject):
    chat_id = save(sessions, subject)

    chat = sessions.get_chat(subject, chat_id)
    assert chat["chat_id"] == chat_id
    assert chat["title"] == "What does the parser do?"
    assert chat["history"] == [
        {"role": "user", "content": "What does the parser do?"},
        {"role": "assistant", "content": "It parses."},
    ]
    assert chat["model_id"] == "model-one"
    assert chat["mode"] == "chat"
    assert chat["space_ids"] == ["space-a"]
    assert chat["stopped"] is False
    assert chat["created_at"] == chat["updated_at"] == START.isoformat()


def test_the_stored_object_holds_the_owner_and_the_last_token_usage(sessions, chat_store, subject):
    chat_id = save(sessions, subject)

    stored = chat_store.get(subject, chat_id)
    assert stored["owner_subject"] == subject
    assert stored["schema_version"] == 1
    assert stored["token_usage"] == {"total": 3}


def test_title_is_the_first_user_message_with_whitespace_collapsed_and_cut_to_80(sessions, subject):
    chat_id = save(sessions, subject, message="  how\n\tdoes   it " + "word " * 40)

    title = sessions.get_chat(subject, chat_id)["title"]
    assert title.startswith("how does it word word")
    assert len(title) == 80


def test_title_comes_from_the_first_user_message_of_the_whole_history(sessions, subject):
    history = [
        {"role": "user", "content": "the first question"},
        {"role": "assistant", "content": "the first answer"},
    ]

    chat_id = save(sessions, subject, message="a later question", history=history)

    assert sessions.get_chat(subject, chat_id)["title"] == "the first question"


def test_continuing_a_chat_replaces_history_and_keeps_title_and_creation_time(sessions, subject):
    chat_id = save(sessions, subject)
    reopened = sessions.get_chat(subject, chat_id)

    same_id = save(
        sessions,
        subject,
        chat_id,
        message="And the lexer?",
        answer="It lexes.",
        history=reopened["history"],
        model_id="model-two",
    )

    assert same_id == chat_id
    chat = sessions.get_chat(subject, chat_id)
    assert [item["content"] for item in chat["history"]] == [
        "What does the parser do?",
        "It parses.",
        "And the lexer?",
        "It lexes.",
    ]
    assert chat["title"] == "What does the parser do?"
    assert chat["created_at"] == START.isoformat()
    assert chat["updated_at"] == (START + timedelta(minutes=1)).isoformat()
    assert chat["model_id"] == "model-two"


def test_a_stopped_answer_is_marked_stopped(sessions, subject):
    chat_id = sessions.save_answer(subject, None, turn(), "partial", stopped=True, token_usage=None)

    assert sessions.get_chat(subject, chat_id)["stopped"] is True


def test_history_items_that_are_not_user_or_assistant_text_are_not_saved(sessions, subject):
    history = [
        {"role": "system", "content": "ignored"},
        {"role": "user", "content": ["not", "text"]},
        {"role": "user", "content": "kept", "extra": "dropped"},
        "not a dict",
    ]

    chat_id = save(sessions, subject, history=history)

    assert [item["content"] for item in sessions.get_chat(subject, chat_id)["history"]] == [
        "kept",
        "What does the parser do?",
        "It parses.",
    ]
    assert all(
        set(item) == {"role", "content"} for item in sessions.get_chat(subject, chat_id)["history"]
    )


def test_another_subject_cannot_continue_get_or_delete_a_chat(sessions, subject):
    chat_id = save(sessions, subject)
    intruder = subject + "-other"

    with pytest.raises(ChatNotFoundError):
        save(sessions, intruder, chat_id)
    with pytest.raises(ChatNotFoundError):
        sessions.get_chat(intruder, chat_id)
    with pytest.raises(ChatNotFoundError):
        sessions.delete_chat(intruder, chat_id)
    assert sessions.get_chat(subject, chat_id)["chat_id"] == chat_id


def test_a_stored_owner_that_differs_from_the_caller_is_refused(sessions, chat_store, subject):
    chat_id = save(sessions, subject)
    stored = chat_store.get(subject, chat_id)
    stored["owner_subject"] = "someone-else"
    chat_store.put(subject, stored)

    with pytest.raises(ChatNotFoundError):
        sessions.get_chat(subject, chat_id)


@pytest.mark.parametrize("chat_id", [uuid4().hex, "not-an-id", "../escape", ""])
def test_an_unknown_or_malformed_id_is_not_found(sessions, subject, chat_id):
    with pytest.raises(ChatNotFoundError):
        sessions.require_owned(subject, chat_id)


def test_not_found_is_a_404_service_error_that_does_not_say_why():
    error = ChatNotFoundError()

    assert isinstance(error, ServiceError)
    assert error.status_code == 404
    assert str(error) == "Chat not found."


def test_list_returns_summaries_newest_first_for_the_owner_only(sessions, subject):
    first = save(sessions, subject, message="first")
    second = save(sessions, subject, message="second")
    save(sessions, subject + "-other", message="not mine")

    summaries = sessions.list_chats(subject)

    assert [item["chat_id"] for item in summaries] == [second, first]
    assert set(summaries[0]) == {"chat_id", "title", "model_id", "updated_at", "stopped"}


def test_list_is_limited_by_the_configured_count(sessions, subject):
    for number in range(3):
        save(sessions, subject, message=f"question {number}")

    with patch("src.service.chat_sessions.get_positive_int", return_value=2):
        summaries = sessions.list_chats(subject)

    assert [item["title"] for item in summaries] == ["question 2", "question 1"]


def test_delete_removes_the_chat(sessions, subject):
    chat_id = save(sessions, subject)

    sessions.delete_chat(subject, chat_id)

    assert sessions.list_chats(subject) == []
    with pytest.raises(ChatNotFoundError):
        sessions.get_chat(subject, chat_id)


def test_with_saving_off_nothing_is_listed_and_every_chat_is_not_found(sessions, subject):
    chat_id = save(sessions, subject)

    with patch("src.service.chat_sessions.require_config", return_value=False):
        assert sessions.enabled is False
        assert sessions.list_chats(subject) == []
        with pytest.raises(ChatNotFoundError):
            sessions.require_owned(subject, chat_id)


# --- persist_chat_stream ---


def sse(name: str, payload: dict) -> str:
    return f"event: {name}\ndata: {json.dumps(payload)}\n\n"


def run_stream(sessions, subject, events, chat_id=None, chat_turn=None) -> list[str]:
    async def source():
        for event in events:
            yield event

    async def collect():
        return [
            event
            async for event in persist_chat_stream(
                source(), sessions, subject, chat_id, chat_turn or turn(), lambda: None
            )
        ]

    return asyncio.run(collect())


def done_payload(events: list[str]) -> dict:
    (done,) = [event for event in events if event.startswith("event: done")]
    return json.loads(done.split("data: ", 1)[1])


ANSWER_EVENTS = [
    sse("tool_start", {"tool": "search"}),
    sse("text", {"text": "It "}),
    sse("text", {"text": "parses."}),
    sse("done", {"response": "It parses.", "model_id": "model-one", "token_usage": {"total": 3}}),
]


def test_every_event_passes_through_and_done_gains_the_new_chat_id(sessions, subject):
    events = run_stream(sessions, subject, ANSWER_EVENTS)

    assert events[0].startswith("event: chat\n")
    assert events[1:4] == ANSWER_EVENTS[:3]
    payload = done_payload(events)
    assert payload["response"] == "It parses."
    assert payload["model_id"] == "model-one"
    assert payload["token_usage"] == {"total": 3}
    saved = sessions.get_chat(subject, payload["chat_id"])
    assert saved["history"][-1] == {"role": "assistant", "content": "It parses."}
    assert "chat_saved" not in payload


def test_a_known_chat_id_appends_to_that_chat(sessions, subject):
    chat_id = save(sessions, subject)
    history = sessions.get_chat(subject, chat_id)["history"]

    events = run_stream(
        sessions, subject, ANSWER_EVENTS, chat_id, turn("And the lexer?", history=history)
    )

    assert done_payload(events)["chat_id"] == chat_id
    assert len(sessions.get_chat(subject, chat_id)["history"]) == 4
    assert len(sessions.list_chats(subject)) == 1


def test_an_error_event_saves_nothing(sessions, subject):
    events = [sse("text", {"text": "half"}), sse("error", {"error": "model failed"})]

    assert run_stream(sessions, subject, events)[1:] == events
    assert sessions.list_chats(subject) == []


def test_a_stream_that_ends_without_done_saves_nothing(sessions, subject):
    events = [sse("text", {"text": "half"})]

    assert run_stream(sessions, subject, events)[1:] == events
    assert sessions.list_chats(subject) == []


def test_a_failed_save_still_delivers_done_without_a_chat_id(sessions, subject, caplog):
    with patch.object(ChatStore, "put", side_effect=ConditionalStoreError("bucket down")):
        with caplog.at_level(logging.ERROR, logger="src.service.chat_sessions"):
            events = run_stream(sessions, subject, ANSWER_EVENTS)

    payload = done_payload(events)
    assert payload["response"] == "It parses."
    assert payload["chat_saved"] is False
    assert "chat_id" not in payload
    assert [record.getMessage() for record in caplog.records] == ["chat not saved"]
    assert subject not in caplog.text
    assert "parses" not in caplog.text


def test_a_chat_deleted_during_the_answer_does_not_lose_the_answer(sessions, subject):
    chat_id = save(sessions, subject)
    sessions.delete_chat(subject, chat_id)

    events = run_stream(sessions, subject, ANSWER_EVENTS, chat_id)

    assert done_payload(events)["chat_saved"] is False
    assert sessions.list_chats(subject) == []


def test_saving_does_not_block_the_event_loop(sessions, subject):
    save_threads: list[str] = []
    real_save = ChatSessions.save_answer

    def record_thread(self, *args, **kwargs):
        save_threads.append(threading.current_thread().name)
        return real_save(self, *args, **kwargs)

    with patch.object(ChatSessions, "save_answer", record_thread):
        run_stream(sessions, subject, ANSWER_EVENTS)

    assert save_threads
    assert save_threads[0] != threading.main_thread().name


def test_the_service_facade_exposes_the_sessions_on_the_kb_bucket(mock_s3, subject):
    service = CodeKBService.instance()

    chat_id = save(service.chats, subject)

    assert service.chats is service.chats
    assert service.chats.get_chat(subject, chat_id)["chat_id"] == chat_id
    ChatStore(ConditionalObjectStore(mock_s3, BUCKET)).delete(subject, chat_id)


def usage_of(model_id: str, input_tokens: int, output_tokens: int, **extra) -> dict:
    by_model = {model_id: {"input": input_tokens, "output": output_tokens}}
    totals = {"input": input_tokens, "output": output_tokens, "total": input_tokens + output_tokens}
    return {"by_model": by_model, "totals": totals, **extra}


def answer_with(sessions, subject, chat_id, token_usage, *, stopped=False) -> str:
    return sessions.save_answer(
        subject, chat_id, turn(), "It parses.", stopped=stopped, token_usage=token_usage
    )


def test_a_chat_adds_up_the_usage_of_its_answers_per_model(sessions, subject):
    chat_id = answer_with(sessions, subject, None, usage_of("model-one", 10, 2))
    stopped = usage_of("model-two", 100, 20, estimated={"input": 90, "output": 5})
    answer_with(sessions, subject, chat_id, stopped, stopped=True)
    answer_with(sessions, subject, chat_id, None)
    last = usage_of("model-one", 7, 3)
    answer_with(sessions, subject, chat_id, last)

    chat = sessions.get_chat(subject, chat_id)

    assert chat["token_usage"] == last
    assert chat["usage_total"] == {
        "by_model": {
            "model-one": {"input": 17, "output": 5},
            "model-two": {"input": 100, "output": 20},
        },
        "totals": {"input": 117, "output": 25, "total": 142},
        "estimated": {"input": 90, "output": 5},
    }


def test_a_chat_saved_before_totals_starts_from_its_last_answer(sessions, subject, chat_store):
    chat_id = answer_with(sessions, subject, None, usage_of("model-one", 10, 2))
    stored = chat_store.get(subject, chat_id)
    del stored["usage_total"]
    chat_store.put(subject, stored)

    answer_with(sessions, subject, chat_id, usage_of("model-one", 1, 1))

    totals = sessions.get_chat(subject, chat_id)["usage_total"]["totals"]
    assert totals == {"input": 11, "output": 3, "total": 14}


def test_usage_of_an_answer_that_never_ended_is_added_by_the_next_one(sessions, subject):
    chat_id = answer_with(sessions, subject, None, usage_of("model-one", 10, 2))
    sessions.save_pending_usage(subject, chat_id, turn(), "dead", usage_of("model-one", 40, 4))

    running = sessions.get_chat(subject, chat_id)
    assert running["pending"] is True and running["usage_total"]["totals"]["total"] == 56
    answer_with(sessions, subject, chat_id, usage_of("model-one", 1, 1))

    ended = sessions.get_chat(subject, chat_id)
    assert ended["pending"] is False and ended["usage_total"]["totals"]["total"] == 58
