"""Saved chats over HTTP: chat_id on the stream and the list, get and delete endpoints."""

import json
import logging
from contextlib import contextmanager
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

import src.api.auth as auth_mod
from src.api.app import authz_exception_handler
from src.api.auth import UserIdentity
from src.api.routes import agent
from src.authz.errors import AuthzError
from src.core.llm_settings import Workload
from src.core.llm_settings import resolve as resolve_llm_settings
from src.persistence.chat_store import ChatStore
from src.persistence.conditional_store import ConditionalStoreError
from src.service.codekb_service import CodeKBService

QUESTION = "How does the parser work?"
ANSWER = "It builds a tree."
NOT_FOUND = {"detail": "Chat not found."}


def sse(name: str, payload: dict) -> str:
    return f"event: {name}\ndata: {json.dumps(payload)}\n\n"


def answering(answer: str = ANSWER):
    async def stream(space_ids, message, **keywords):
        yield sse("text", {"text": answer[:3]})
        yield sse("text", {"text": answer[3:]})
        yield sse(
            "done",
            {"response": answer, "model_id": "m", "token_usage": {"total": 7}, "pricing_url": "u"},
        )

    return stream


def failing(space_ids, message, **keywords):
    async def stream():
        yield sse("text", {"text": "half"})
        yield sse("error", {"error": "model failed"})

    return stream()


@pytest.fixture
def subject() -> str:
    return f"sub-{uuid4().hex}"


@contextmanager
def signed_in_as(subject: str):
    identity = UserIdentity(email=f"{subject}@example.test", sub=subject)
    with patch("src.api.routes.agent.require_current_user", return_value=identity):
        yield


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(agent.router, prefix="/api/agent")
    app.add_exception_handler(AuthzError, authz_exception_handler)
    with patch.object(auth_mod, "_REQUIRE_AUTH", False):
        with TestClient(app, raise_server_exceptions=False) as test_client:
            yield test_client


@pytest.fixture(autouse=True)
def streaming_agent():
    with (
        patch.object(agent, "stream_agent_query", answering()),
        patch.object(agent, "require_authorization", return_value=False),
    ):
        yield


def done_of(response) -> dict:
    (done,) = [block for block in response.text.split("\n\n") if block.startswith("event: done")]
    return json.loads(done.split("data: ", 1)[1])


def ask(client, subject, message=QUESTION, **fields):
    with signed_in_as(subject):
        return client.post("/api/agent/chat/stream", json={"message": message, **fields})


def listed(client, subject) -> list[dict]:
    with signed_in_as(subject):
        return client.get("/api/agent/chats").json()


def test_stream_without_chat_id_creates_chat_and_returns_id_in_done(client, subject):
    response = ask(client, subject, space_ids=["space-a"], mode="impact_analysis")

    assert response.status_code == 200
    payload = done_of(response)
    assert payload["response"] == ANSWER
    assert payload["token_usage"] == {"total": 7}
    assert len(payload["chat_id"]) == 32
    assert [item["chat_id"] for item in listed(client, subject)] == [payload["chat_id"]]
    owned = CodeKBService.instance().chats.require_owned(subject, payload["chat_id"])
    assert owned["owner_subject"] == subject


def test_the_other_stream_events_are_unchanged(client, subject):
    response = ask(client, subject)

    announced = sse("chat", {"chat_id": done_of(response)["chat_id"]})
    assert response.text.startswith(
        announced + sse("text", {"text": "It "}) + sse("text", {"text": "builds a tree."})
    )


def test_a_continued_chat_is_not_announced_again(client, subject):
    chat_id = done_of(ask(client, subject))["chat_id"]

    response = ask(client, subject, chat_id=chat_id)

    assert response.text.startswith(sse("text", {"text": "It "}))
    assert done_of(response)["chat_id"] == chat_id


def test_the_saved_chat_records_the_question_answer_model_mode_and_scope(client, subject):
    chat_id = done_of(ask(client, subject, space_ids=["space-a"], mode="impact_analysis"))[
        "chat_id"
    ]

    with signed_in_as(subject):
        chat = client.get(f"/api/agent/chats/{chat_id}").json()

    assert chat["history"] == [
        {"role": "user", "content": QUESTION},
        {"role": "assistant", "content": ANSWER},
    ]
    assert chat["title"] == QUESTION
    assert chat["mode"] == "impact_analysis"
    assert chat["space_ids"] == ["space-a"]
    assert chat["model_id"] == resolve_llm_settings(Workload.CHAT, None).model_id
    assert chat["stopped"] is False
    assert set(chat) == {
        "token_usage",
        "usage_total",
        "pricing_url",
        "chat_id",
        "title",
        "model_id",
        "created_at",
        "updated_at",
        "history",
        "stopped",
        "failed",
        "pending",
        "mode",
        "space_ids",
    }


def test_reopen_lists_and_returns_history(client, subject):
    chat_id = done_of(ask(client, subject))["chat_id"]

    CodeKBService._instance = None
    app = FastAPI()
    app.include_router(agent.router, prefix="/api/agent")
    with patch.object(auth_mod, "_REQUIRE_AUTH", False):
        with TestClient(app) as later_session, signed_in_as(subject):
            summaries = later_session.get("/api/agent/chats").json()
            chat = later_session.get(f"/api/agent/chats/{chat_id}").json()

    assert [item["chat_id"] for item in summaries] == [chat_id]
    assert set(summaries[0]) == {"chat_id", "title", "model_id", "updated_at", "stopped"}
    assert [item["content"] for item in chat["history"]] == [QUESTION, ANSWER]


def test_a_known_chat_id_continues_the_chat(client, subject):
    chat_id = done_of(ask(client, subject))["chat_id"]
    with signed_in_as(subject):
        history = client.get(f"/api/agent/chats/{chat_id}").json()["history"]

    follow_up = ask(client, subject, "And the lexer?", chat_id=chat_id, history=history)

    assert done_of(follow_up)["chat_id"] == chat_id
    with signed_in_as(subject):
        chat = client.get(f"/api/agent/chats/{chat_id}").json()
    assert [item["content"] for item in chat["history"]][-2:] == ["And the lexer?", ANSWER]
    assert len(listed(client, subject)) == 1


def test_other_user_gets_404_on_get_delete_and_stream(client, subject):
    chat_id = done_of(ask(client, subject))["chat_id"]
    intruder = subject + "-other"

    with signed_in_as(intruder):
        got = client.get(f"/api/agent/chats/{chat_id}")
        deleted = client.delete(f"/api/agent/chats/{chat_id}")
    streamed = ask(client, intruder, chat_id=chat_id)

    for response in (got, deleted, streamed):
        assert response.status_code == 404
        assert response.json() == NOT_FOUND
    assert [item["chat_id"] for item in listed(client, subject)] == [chat_id]
    assert listed(client, intruder) == []


def test_an_unknown_chat_looks_the_same_as_another_users_chat(client, subject):
    with signed_in_as(subject):
        unknown = client.get(f"/api/agent/chats/{uuid4().hex}")

    assert (unknown.status_code, unknown.json()) == (404, NOT_FOUND)


def test_a_malformed_id_in_the_path_is_404_and_in_the_body_is_422(client, subject):
    with signed_in_as(subject):
        assert client.get("/api/agent/chats/not-an-id").status_code == 404
        assert client.delete("/api/agent/chats/not-an-id").status_code == 404
    assert ask(client, subject, chat_id="../../x").status_code == 422


def test_a_refused_stream_has_not_started_the_agent(client, subject):
    with patch.object(agent, "stream_agent_query") as agent_stream:
        ask(client, subject + "-other", chat_id=uuid4().hex)

    agent_stream.assert_not_called()


def test_delete_then_list_omits_chat(client, subject):
    kept = done_of(ask(client, subject, "kept"))["chat_id"]
    removed = done_of(ask(client, subject, "removed"))["chat_id"]

    with signed_in_as(subject):
        response = client.delete(f"/api/agent/chats/{removed}")
        again = client.get(f"/api/agent/chats/{removed}")

    assert response.status_code == 204
    assert response.content == b""
    assert again.status_code == 404
    assert [item["chat_id"] for item in listed(client, subject)] == [kept]


def test_the_list_is_newest_first_and_limited(client, subject):
    ids = [done_of(ask(client, subject, f"question {number}"))["chat_id"] for number in range(3)]

    with patch("src.service.chat_sessions.get_positive_int", return_value=2):
        summaries = listed(client, subject)

    assert [item["chat_id"] for item in summaries] == [ids[2], ids[1]]


def test_error_event_saves_nothing(client, subject):
    with patch.object(agent, "stream_agent_query", failing):
        response = ask(client, subject)

    assert "event: error" in response.text
    assert "event: done" not in response.text
    assert listed(client, subject) == []


def test_no_access_stream_saves_nothing(client, subject):
    with (
        patch("src.api.routes.agent.require_authorization", return_value=True),
        patch("src.api.routes.agent.current_auth_context"),
        patch("src.api.routes.agent.resolve_scope", return_value=[]),
    ):
        response = ask(client, subject)

    payload = done_of(response)
    assert payload["response"] == agent._NO_ACCESS_MESSAGE
    assert "chat_id" not in payload
    assert listed(client, subject) == []


def test_save_failure_still_delivers_done(client, subject):
    with patch.object(ChatStore, "put", side_effect=ConditionalStoreError("bucket down")):
        response = ask(client, subject)

    payload = done_of(response)
    assert response.status_code == 200
    assert payload["response"] == ANSWER
    assert payload["chat_saved"] is False
    assert "chat_id" not in payload
    assert listed(client, subject) == []


def test_chats_disabled_saves_nothing(client, subject):
    with patch("src.service.chat_sessions.require_config", return_value=False):
        payload = done_of(ask(client, subject))
        with signed_in_as(subject):
            listing = client.get("/api/agent/chats")
            single = client.get(f"/api/agent/chats/{uuid4().hex}")
            deleting = client.delete(f"/api/agent/chats/{uuid4().hex}")

    assert "chat_id" not in payload
    assert "chat_saved" not in payload
    assert listing.json() == []
    assert single.status_code == deleting.status_code == 404
    assert listed(client, subject) == []


def test_chats_disabled_refuses_a_stream_that_names_a_chat(client, subject):
    chat_id = done_of(ask(client, subject))["chat_id"]

    with patch("src.service.chat_sessions.require_config", return_value=False):
        response = ask(client, subject, chat_id=chat_id)

    assert response.status_code == 404


def test_an_unreadable_store_answers_503_on_the_chat_endpoints(client, subject):
    with (
        signed_in_as(subject),
        patch.object(ChatStore, "list", side_effect=ConditionalStoreError("down")),
    ):
        listing = client.get("/api/agent/chats")
    with (
        signed_in_as(subject),
        patch.object(ChatStore, "get", side_effect=ConditionalStoreError("down")),
    ):
        single = client.get(f"/api/agent/chats/{uuid4().hex}")
        streamed = ask(client, subject, chat_id=uuid4().hex)

    assert listing.status_code == single.status_code == streamed.status_code == 503


def test_chat_endpoints_refuse_when_agent_hopper_is_off(client, subject):
    chat_id = uuid4().hex
    with signed_in_as(subject), patch.object(agent, "agent_hopper_enabled", return_value=False):
        responses = [
            client.get("/api/agent/chats"),
            client.get(f"/api/agent/chats/{chat_id}"),
            client.delete(f"/api/agent/chats/{chat_id}"),
        ]

    assert [response.status_code for response in responses] == [403, 403, 403]


def test_without_authentication_the_chat_endpoints_refuse():
    app = FastAPI()
    app.include_router(agent.router, prefix="/api/agent")
    with patch.object(auth_mod, "_REQUIRE_AUTH", True), TestClient(app) as anonymous:
        responses = [
            anonymous.get("/api/agent/chats"),
            anonymous.get(f"/api/agent/chats/{uuid4().hex}"),
            anonymous.delete(f"/api/agent/chats/{uuid4().hex}"),
        ]

    assert [response.status_code for response in responses] == [401, 401, 401]


def test_the_subject_without_a_sub_falls_back_to_the_email(client):
    identity = UserIdentity(email=f"{uuid4().hex}@example.test", sub=None)
    with patch("src.api.routes.agent.require_current_user", return_value=identity):
        chat_id = done_of(client.post("/api/agent/chat/stream", json={"message": "hi"}))["chat_id"]
        assert [item["chat_id"] for item in client.get("/api/agent/chats").json()] == [chat_id]


def test_message_text_and_subject_are_not_logged(client, subject, caplog):
    secret_question = f"private question {uuid4().hex}"

    with caplog.at_level(logging.INFO, logger="src.service.chat_sessions"):
        ask(client, subject, secret_question)

    saved = [record for record in caplog.records if record.getMessage() == "chat saved"]
    assert len(saved) == 1
    assert saved[0].turns == 1
    assert saved[0].bytes > 0
    assert secret_question not in caplog.text
    assert subject not in caplog.text
