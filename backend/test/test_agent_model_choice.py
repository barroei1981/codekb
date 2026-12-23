"""FR-22 AC2 and AC3: a chat request can name an allowed model.

The route refuses an id that is not on the deployment's allowed list before any
stream starts; the model that answers is named in the done event.
"""

import asyncio
import json

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

import src.agent.codekb_agent as agent_module
import src.core.config as config_module
import src.core.model_client as model_client_module
from src.api.auth import UserIdentity
from src.api.routes import agent
from src.core.config import ConfigurationManager

DEFAULT_MODEL = "us.anthropic.claude-opus-4-6-v1"
CHOSEN_MODEL = "eu.anthropic.claude-haiku-5-5"
FORBIDDEN_MODEL = "eu.anthropic.claude-sonnet-5-5"


@pytest.fixture(autouse=True)
def allowed_models_config(monkeypatch):
    monkeypatch.setenv("CODEKB_LLM_ALLOWED_MODELS", CHOSEN_MODEL)
    manager = ConfigurationManager()
    manager.load_configuration()
    monkeypatch.setattr(config_module, "_config_manager", manager)


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(agent.router, prefix="/api/agent")
    return TestClient(app, raise_server_exceptions=False)


class _AnsweringAgent:
    def __call__(self, message):
        return "answer"

    async def stream_async(self, message):
        yield {"result": "answer"}


@pytest.fixture
def recorded_models(monkeypatch):
    """Strands model ids the chat built, with the agent replaced by a fake."""
    model_ids: list[str] = []

    class _FakeModel:
        def __init__(self, **kwargs):
            model_ids.append(kwargs["model_id"])

    monkeypatch.setattr(model_client_module, "BedrockModel", _FakeModel)
    monkeypatch.setattr(agent_module, "Agent", lambda **kwargs: _AnsweringAgent())
    monkeypatch.setattr("src.api.routes.agent.require_authorization", lambda: False)
    monkeypatch.setattr(
        "src.api.routes.agent.require_current_user",
        lambda request: UserIdentity(email="user@example.test", sub="sub-model-choice"),
    )
    return model_ids


def _done_event_payload(stream_text: str) -> dict:
    done_blocks = [b for b in stream_text.split("\n\n") if b.startswith("event: done")]
    assert len(done_blocks) == 1
    return json.loads(done_blocks[0].split("data: ", 1)[1])


def test_chat_model_override_used_and_named_in_done_event(recorded_models):
    response = _client().post(
        "/api/agent/chat/stream", json={"message": "hi", "model_id": CHOSEN_MODEL}
    )

    assert response.status_code == 200
    assert recorded_models == [CHOSEN_MODEL]
    assert _done_event_payload(response.text)["model_id"] == CHOSEN_MODEL


def test_done_event_names_the_default_model_without_a_choice(recorded_models):
    response = _client().post("/api/agent/chat/stream", json={"message": "hi"})

    assert recorded_models == [DEFAULT_MODEL]
    assert _done_event_payload(response.text)["model_id"] == DEFAULT_MODEL


def test_non_streaming_chat_uses_and_names_the_chosen_model(recorded_models):
    response = _client().post("/api/agent/chat", json={"message": "hi", "model_id": CHOSEN_MODEL})

    assert response.status_code == 200
    assert recorded_models == [CHOSEN_MODEL]
    assert response.json()["model_id"] == CHOSEN_MODEL


def test_non_streaming_chat_names_the_default_model_without_a_choice(recorded_models):
    response = _client().post("/api/agent/chat", json={"message": "hi"})

    assert response.json()["model_id"] == DEFAULT_MODEL


@pytest.mark.parametrize("path", ["/api/agent/chat", "/api/agent/chat/stream"])
def test_unknown_chat_model_400_before_stream(recorded_models, path):
    response = _client().post(path, json={"message": "hi", "model_id": FORBIDDEN_MODEL})

    assert response.status_code == 400
    assert response.json() == {
        "detail": f"Model '{FORBIDDEN_MODEL}' is not allowed in this deployment."
    }
    assert recorded_models == []


def test_model_id_is_length_limited(recorded_models):
    response = _client().post("/api/agent/chat", json={"message": "hi", "model_id": "m" * 257})

    assert response.status_code == 422


def test_stream_query_names_the_model_it_used(recorded_models):
    async def collect():
        return [
            event
            async for event in agent_module.stream_agent_query(
                ["space"], "hi", model_id=CHOSEN_MODEL
            )
        ]

    events = asyncio.run(collect())

    assert _done_event_payload("\n\n".join(events))["model_id"] == CHOSEN_MODEL
