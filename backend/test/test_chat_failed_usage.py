"""A failed chat answer keeps the token usage of the model calls it made."""

import json
import logging
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient
from strands import Agent, tool
from strands.models import BedrockModel

import src.api.auth as auth_mod
from src.agent import codekb_agent
from src.api.auth import UserIdentity
from src.api.routes import agent
from src.service.codekb_service import CodeKBService

MODEL_ID = "test-model"
QUESTION = "How does the parser work?"


def tool_call(input_tokens: int, output_tokens: int) -> list[dict]:
    """A complete model call that asks for the lookup tool."""
    start = {"toolUse": {"toolUseId": uuid4().hex, "name": "lookup"}}
    usage = {
        "inputTokens": input_tokens,
        "outputTokens": output_tokens,
        "totalTokens": input_tokens + output_tokens,
    }
    return [
        {"messageStart": {"role": "assistant"}},
        {"contentBlockStart": {"contentBlockIndex": 0, "start": start}},
        {"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"toolUse": {"input": "{}"}}}},
        {"contentBlockStop": {"contentBlockIndex": 0}},
        {"messageStop": {"stopReason": "tool_use"}},
        {"metadata": {"usage": usage, "metrics": {"latencyMs": 1}}},
    ]


def breaking_off():
    """A call that fails after some of its answer has streamed."""
    yield {"messageStart": {"role": "assistant"}}
    yield {"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"text": "half an answer"}}}
    raise RuntimeError("connection lost")


REFUSED = RuntimeError("request refused")


@tool
def lookup() -> str:
    """Look something up."""
    return "found it"


@contextmanager
def agent_whose_calls_are(*calls):
    """The chat agent over a model that answers each call in turn; an exception refuses it."""
    remaining = list(calls)

    def converse_stream(_client, **_request):
        call = remaining.pop(0)
        if isinstance(call, Exception):
            raise call
        return {"stream": call}

    model = BedrockModel(model_id=MODEL_ID, region_name="us-east-1")
    model.client = type("Client", (), {"converse_stream": converse_stream})()
    built = Agent(model=model, tools=[lookup], callback_handler=None, system_prompt="Answer.")
    with (
        patch("src.agent.codekb_agent.create_agent", return_value=built),
        patch(
            "src.agent.codekb_agent.resolve_llm_settings",
            return_value=SimpleNamespace(model_id=MODEL_ID),
        ),
        patch.object(agent, "require_authorization", return_value=False),
        patch.object(auth_mod, "_REQUIRE_AUTH", False),
    ):
        yield


def ask(subject: str) -> dict:
    """Ask over the stream route and return the data of its error event."""
    app = FastAPI()
    app.include_router(agent.router, prefix="/api/agent")
    identity = UserIdentity(email=f"{subject}@example.test", sub=subject)
    with patch("src.api.routes.agent.require_current_user", return_value=identity):
        response = TestClient(app).post("/api/agent/chat/stream", json={"message": QUESTION})
    (error,) = [b for b in response.text.split("\n\n") if b.startswith("event: error")]
    return json.loads(error.split("data: ", 1)[1])


def saved_chat(subject: str, chat_id: str) -> dict:
    return CodeKBService.instance().chats.get_chat(subject, chat_id)


def test_a_call_that_breaks_off_is_estimated_beside_the_calls_before_it():
    subject = f"sub-{uuid4().hex}"
    with agent_whose_calls_are(tool_call(100, 10), breaking_off()):
        failure = ask(subject)

    usage = failure["token_usage"]
    assert usage["totals"]["input"] - usage["estimated"]["input"] == 100
    assert usage["totals"]["output"] - usage["estimated"]["output"] == 10
    assert usage["estimated"]["output"] == 3 * 2
    chat = saved_chat(subject, failure["chat_id"])
    assert chat["failed"] is True and chat["stopped"] is False
    assert chat["token_usage"] == usage == chat["usage_total"]
    assert chat["history"][-1] == {"role": "assistant", "content": "half an answer"}


def test_a_refused_call_adds_no_estimate():
    subject = f"sub-{uuid4().hex}"
    with agent_whose_calls_are(tool_call(100, 10), REFUSED):
        failure = ask(subject)

    assert failure["token_usage"]["totals"] == {"input": 100, "output": 10, "total": 110}
    assert "estimated" not in failure["token_usage"]
    assert saved_chat(subject, failure["chat_id"])["usage_total"] == failure["token_usage"]


def test_a_failure_before_any_model_usage_saves_no_chat():
    subject = f"sub-{uuid4().hex}"
    with agent_whose_calls_are(REFUSED):
        failure = ask(subject)

    assert "token_usage" not in failure and "chat_id" not in failure
    assert CodeKBService.instance().chats.list_chats(subject) == []


def test_a_failed_non_streaming_query_logs_the_usage_of_its_calls(caplog):
    with agent_whose_calls_are(tool_call(100, 10), REFUSED):
        with caplog.at_level(logging.INFO, logger="src.agent"):
            with pytest.raises(Exception, match="request refused"):
                codekb_agent.run_agent_query(None, QUESTION)

    (usage_line,) = [r for r in caplog.records if "token usage" in r.getMessage()]
    assert "'input': 100" in usage_line.getMessage()


def answered(input_tokens: int, output_tokens: int) -> list[dict]:
    """A complete model call that answers."""
    usage = {
        "inputTokens": input_tokens,
        "outputTokens": output_tokens,
        "totalTokens": input_tokens + output_tokens,
    }
    return [
        {"messageStart": {"role": "assistant"}},
        {"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"text": "Done."}}},
        {"contentBlockStop": {"contentBlockIndex": 0}},
        {"messageStop": {"stopReason": "end_turn"}},
        {"metadata": {"usage": usage, "metrics": {"latencyMs": 1}}},
    ]


@pytest.mark.parametrize(
    "last_call, outcome", [(answered(5, 1), "done"), (REFUSED, "failed")], ids=["done", "failed"]
)
def test_with_saved_chats_off_the_usage_of_an_answer_is_logged(caplog, last_call, outcome):
    chats = CodeKBService.instance().chats
    subject = f"sub-{uuid4().hex}"
    app = FastAPI()
    app.include_router(agent.router, prefix="/api/agent")
    identity = UserIdentity(email=f"{subject}@example.test", sub=subject)

    with (
        agent_whose_calls_are(tool_call(100, 10), last_call),
        patch.object(type(chats), "enabled", False),
        patch("src.api.routes.agent.require_current_user", return_value=identity),
        caplog.at_level(logging.INFO, logger="src.agent"),
    ):
        TestClient(app).post("/api/agent/chat/stream", json={"message": QUESTION})

    (line,) = [r.getMessage() for r in caplog.records if "agent answer usage" in r.getMessage()]
    assert f"outcome={outcome}" in line
    assert f"'input': {105 if outcome == 'done' else 100}" in line


def test_a_finished_tool_cycle_is_saved_while_the_answer_is_still_running(caplog):
    subject = f"sub-{uuid4().hex}"
    chats = CodeKBService.instance().chats
    seen_mid_answer: list[dict] = []

    @tool(name="lookup")
    def lookup_that_reads_the_chat() -> str:
        """Look something up."""
        for listed in chats.list_chats(subject):
            seen_mid_answer.append(chats.get_chat(subject, listed["chat_id"]))
        return "found it"

    app = FastAPI()
    app.include_router(agent.router, prefix="/api/agent")
    identity = UserIdentity(email=f"{subject}@example.test", sub=subject)

    with (
        patch(f"{__name__}.lookup", lookup_that_reads_the_chat),
        agent_whose_calls_are(tool_call(100, 10), answered(5, 1)),
        patch("src.api.routes.agent.require_current_user", return_value=identity),
        caplog.at_level(logging.INFO, logger="src.agent"),
    ):
        TestClient(app).post("/api/agent/chat/stream", json={"message": QUESTION})

    (mid_answer,) = seen_mid_answer
    assert mid_answer["usage_total"]["totals"] == {"input": 100, "output": 10, "total": 110}
    assert mid_answer["history"][0] == {"role": "user", "content": QUESTION}
    (finished,) = chats.list_chats(subject)
    total = chats.get_chat(subject, finished["chat_id"])["usage_total"]["totals"]
    assert total == {"input": 105, "output": 11, "total": 116}
    calls = [r.getMessage() for r in caplog.records if "model call usage" in r.getMessage()]
    assert len(calls) == 2


def test_an_answer_without_tool_calls_is_written_once():
    subject = f"sub-{uuid4().hex}"
    chats = CodeKBService.instance().chats
    app = FastAPI()
    app.include_router(agent.router, prefix="/api/agent")
    identity = UserIdentity(email=f"{subject}@example.test", sub=subject)

    with (
        agent_whose_calls_are(answered(5, 1)),
        patch("src.api.routes.agent.require_current_user", return_value=identity),
        patch.object(chats._store, "put", wraps=chats._store.put) as writes,
    ):
        TestClient(app).post("/api/agent/chat/stream", json={"message": QUESTION})

    assert writes.call_count == 1
