"""A stopped chat answer keeps its token usage: reported calls exactly, the open one estimated."""

import asyncio
import json
import math
import time
from contextlib import contextmanager
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi import FastAPI
from strands import Agent, tool
from strands.models import BedrockModel

import src.api.auth as auth_mod
from src.api.auth import UserIdentity
from src.api.routes import agent
from src.service.codekb_service import CodeKBService

pytestmark = pytest.mark.anyio

MODEL_ID = "test-model"
QUESTION = "How does the parser work?"
CHUNKS = 200


@pytest.fixture
def anyio_backend():
    return "asyncio"


def reported(input_tokens: int, output_tokens: int) -> dict:
    return {
        "metadata": {
            "usage": {
                "inputTokens": input_tokens,
                "outputTokens": output_tokens,
                "totalTokens": input_tokens + output_tokens,
            },
            "metrics": {"latencyMs": 1},
        }
    }


def tool_call(tool_use_id: str, input_tokens: int, output_tokens: int) -> list[dict]:
    """A complete model call that asks for the lookup tool."""
    start = {"toolUse": {"toolUseId": tool_use_id, "name": "lookup"}}
    return [
        {"messageStart": {"role": "assistant"}},
        {"contentBlockStart": {"contentBlockIndex": 0, "start": start}},
        {"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"toolUse": {"input": "{}"}}}},
        {"contentBlockStop": {"contentBlockIndex": 0}},
        {"messageStop": {"stopReason": "tool_use"}},
        reported(input_tokens, output_tokens),
    ]


class Answer:
    """The stream of a last model call, slow enough to be stopped half way."""

    def __init__(self) -> None:
        self.closed = False

    def __iter__(self):
        yield {"messageStart": {"role": "assistant"}}
        for _ in range(CHUNKS):
            if self.closed:
                return
            time.sleep(0.02)
            yield {"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"text": "word "}}}
        yield {"contentBlockStop": {"contentBlockIndex": 0}}
        yield {"messageStop": {"stopReason": "end_turn"}}
        yield reported(900, 800)

    def close(self) -> None:
        self.closed = True


@tool
def lookup() -> str:
    """Look something up."""
    return "found it"


@contextmanager
def agent_answering(*tool_calls: list[dict]):
    """The chat agent with a model that makes ``tool_calls`` and then answers slowly."""
    answer = Answer()
    streams = [*tool_calls, answer]
    model = BedrockModel(model_id=MODEL_ID, region_name="us-east-1")
    model.client = type(
        "Client", (), {"converse_stream": lambda self, **_: {"stream": streams.pop(0)}}
    )()
    built = Agent(model=model, tools=[lookup], callback_handler=None, system_prompt="Answer.")
    with (
        patch("src.agent.codekb_agent.create_agent", return_value=built),
        patch(
            "src.agent.codekb_agent.resolve_llm_settings",
            return_value=type("Settings", (), {"model_id": MODEL_ID})(),
        ),
        patch.object(agent, "require_authorization", return_value=False),
        patch.object(auth_mod, "_REQUIRE_AUTH", False),
    ):
        yield
    answer.closed = True


async def stopped_chat(subject: str, words_before_stop: int = 3) -> dict:
    """Ask over the stream route, disconnect after a few words and return the saved chat."""
    app = FastAPI()
    app.include_router(agent.router, prefix="/api/agent")
    body = [{"type": "http.request", "body": json.dumps({"message": QUESTION}).encode()}]
    enough = asyncio.Event()
    words: list[bytes] = []

    async def receive():
        if body:
            return body.pop()
        await enough.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if b"event: text" in message.get("body", b""):
            words.append(message["body"])
            if len(words) >= words_before_stop:
                enough.set()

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
    identity = UserIdentity(email=f"{subject}@example.test", sub=subject)
    chats = CodeKBService.instance().chats
    with patch("src.api.routes.agent.require_current_user", return_value=identity):
        await asyncio.wait_for(app(scope, receive, send), timeout=10)
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        saved = [chats.get_chat(subject, item["chat_id"]) for item in chats.list_chats(subject)]
        # A tool cycle saves the chat before the answer has ended.
        if saved and not saved[0]["pending"]:
            break
        await asyncio.sleep(0.01)
    (chat,) = saved
    return chat


async def test_completed_tool_cycles_are_counted_exactly_and_the_open_call_is_estimated():
    with agent_answering(tool_call("one", 100, 10), tool_call("two", 200, 20)):
        chat = await stopped_chat(f"sub-{uuid4().hex}")

    usage = chat["token_usage"]
    estimated = usage["estimated"]
    assert estimated["input"] > 0 and estimated["output"] >= 2 * 3
    assert usage["totals"]["input"] - estimated["input"] == 300
    assert usage["totals"]["output"] - estimated["output"] == 30
    assert usage["by_model"][MODEL_ID]["input"] == usage["totals"]["input"]


async def test_the_estimate_uses_the_configured_characters_per_token():
    with (
        agent_answering(),
        patch("src.vector.answer_usage.get_config", return_value=1),
    ):
        chat = await stopped_chat(f"sub-{uuid4().hex}")

    (question, answer) = chat["history"]
    # The server may have read a word or two more than it had sent when it stopped.
    assert chat["token_usage"]["estimated"]["output"] >= len(answer["content"])
    assert chat["token_usage"]["estimated"]["input"] > math.ceil(len(QUESTION))
