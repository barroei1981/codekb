"""A client that stops a chat stream stops the model, and the partial answer is saved (LLD-52)."""

import asyncio
import json
import time
from contextlib import contextmanager
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi import FastAPI
from strands import Agent
from strands.models import BedrockModel

import src.api.auth as auth_mod
from src.api.auth import UserIdentity
from src.api.routes import agent
from src.service.codekb_service import CodeKBService

pytestmark = pytest.mark.anyio

QUESTION = "How does the parser work?"
CHUNKS = 200
SECONDS_PER_CHUNK = 0.02


class SlowModelStream:
    """A Bedrock converse stream that records whether it was closed before its end."""

    def __init__(self) -> None:
        self.produced = 0
        self.closed = False

    def __iter__(self):
        yield {"messageStart": {"role": "assistant"}}
        for _ in range(CHUNKS):
            if self.closed:
                return
            time.sleep(SECONDS_PER_CHUNK)
            self.produced += 1
            yield {"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"text": "word "}}}
        yield {"contentBlockStop": {"contentBlockIndex": 0}}
        yield {"messageStop": {"stopReason": "end_turn"}}

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def model_stream():
    stream = SlowModelStream()
    model = BedrockModel(model_id="test-model", region_name="us-east-1")
    model.client = type("Client", (), {"converse_stream": lambda self, **_: {"stream": stream}})()
    with (
        patch(
            "src.agent.codekb_agent.create_agent",
            return_value=Agent(model=model, callback_handler=None),
        ),
        patch.object(agent, "require_authorization", return_value=False),
        patch.object(auth_mod, "_REQUIRE_AUTH", False),
    ):
        yield stream
    # Ends the worker thread of a run that was not cancelled.
    stream.closed = True


@contextmanager
def signed_in_as(subject: str):
    identity = UserIdentity(email=f"{subject}@example.test", sub=subject)
    with patch("src.api.routes.agent.require_current_user", return_value=identity):
        yield


async def stop_after_first_text(subject: str, stalled_send: bool) -> str:
    """Call the stream route and disconnect once the first text event is on its way.

    With ``stalled_send`` the write of that event never returns, so the disconnect finds the
    response suspended in the send and not in the model.
    """
    app = FastAPI()
    app.include_router(agent.router, prefix="/api/agent")
    request_body = [
        {"type": "http.request", "body": json.dumps({"message": QUESTION}).encode()},
    ]
    text_sent = asyncio.Event()

    async def receive():
        if request_body:
            return request_body.pop()
        await text_sent.wait()
        return {"type": "http.disconnect"}

    sent: list[bytes] = []

    async def send(message):
        sent.append(message.get("body", b""))
        if message["type"] == "http.response.body" and b"event: text" in message["body"]:
            text_sent.set()
            if stalled_send:
                await asyncio.Event().wait()

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/api/agent/chat/stream",
        "raw_path": b"/api/agent/chat/stream",
        "root_path": "",
        "query_string": b"",
        "headers": [(b"content-type", b"application/json")],
        "client": ("127.0.0.1", 1),
        "server": ("testserver", 80),
    }
    with signed_in_as(subject):
        await asyncio.wait_for(app(scope, receive, send), timeout=10)
    return b"".join(sent).decode()


async def until(predicate) -> bool:
    deadline = time.monotonic() + 2
    while not predicate() and time.monotonic() < deadline:
        await asyncio.sleep(0.01)
    return predicate()


def saved_chats(subject: str) -> list[dict]:
    chats = CodeKBService.instance().chats
    return [chats.get_chat(subject, item["chat_id"]) for item in chats.list_chats(subject)]


@pytest.mark.parametrize("stalled_send", [False, True], ids=["in-model", "in-send"])
async def test_disconnect_stops_the_model_and_saves_the_partial_answer(model_stream, stalled_send):
    subject = f"sub-{uuid4().hex}"

    await stop_after_first_text(subject, stalled_send)

    assert await until(lambda: model_stream.closed), "the model stream was left running"
    assert model_stream.produced < CHUNKS
    assert await until(lambda: saved_chats(subject) != [])
    (chat,) = saved_chats(subject)
    assert chat["stopped"] is True
    question, answer = chat["history"]
    assert question == {"role": "user", "content": QUESTION}
    assert answer["content"].startswith("word ")
    assert len(answer["content"]) < len("word ") * CHUNKS


async def test_disconnect_stops_the_model_when_chats_are_not_saved(model_stream):
    subject = f"sub-{uuid4().hex}"
    chats = CodeKBService.instance().chats

    with patch.object(type(chats), "enabled", False):
        await stop_after_first_text(subject, stalled_send=False)

    assert await until(lambda: model_stream.closed), "the model stream was left running"
    assert model_stream.produced < CHUNKS


async def test_a_stopped_new_chat_keeps_the_id_the_client_was_told(model_stream):
    subject = f"sub-{uuid4().hex}"

    received = await stop_after_first_text(subject, stalled_send=False)

    announced = received.split("\n\n")[0]
    assert announced.startswith("event: chat\n")
    assert await until(lambda: saved_chats(subject) != [])
    (chat,) = saved_chats(subject)
    assert json.loads(announced.split("data: ", 1)[1]) == {"chat_id": chat["chat_id"]}
