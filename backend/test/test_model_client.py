"""The model client factory: every client keeps today's configuration.

The characterization tests run through each call site, so they pass before and
after the sites move behind ``src.core.model_client``.
"""

import ast
import io
import json
from pathlib import Path

import boto3
import pytest

import src.agent.codekb_agent as agent_module
import src.core.bedrock_guardrail as guardrail_module
from src.analysis.repo_business_context_extractor import RepoBusinessContextExtractor
from src.core.config import require_config
from src.core.llm_settings import Workload
from src.core.llm_settings import resolve as resolve_llm_settings
from src.core.llm_startup_check import _default_client
from src.core.model_client import (
    ClientPurpose,
    RuntimeClientOptions,
    invoke_guard_kwargs,
    runtime_client,
    strands_model,
)
from src.vector.overview_common import OverviewGeneratorBase
from src.vector.s3_vectors_client import S3VectorsClient
from src.vector.topdown_summarizer import TopDownSummarizer

SRC_ROOT = Path(__file__).resolve().parents[1] / "src"
GUARDRAIL_ID = "gr-abc"
GUARDRAIL_VERSION = "3"


class _RecordedClient:
    def __init__(self, service_name, region_name, config):
        self.service_name = service_name
        self.region_name = region_name
        self.config = config

    def invoke_model(self, **kwargs):
        return {"body": io.BytesIO(json.dumps({"embedding": [0.0]}).encode("utf-8"))}


class _DummyService:
    def get_business_relevance_tier(self, *args, **kwargs):
        return None


@pytest.fixture
def created_clients(monkeypatch):
    """Record every ``boto3.client`` call as a ``_RecordedClient``."""
    clients: list[_RecordedClient] = []

    def record(service_name, *args, region_name=None, config=None, **kwargs):
        client = _RecordedClient(service_name, region_name, config)
        clients.append(client)
        return client

    monkeypatch.setattr(boto3, "client", record)
    return clients


@pytest.fixture(autouse=True)
def _reset_shared_embedding_client():
    S3VectorsClient._bedrock_client = None
    yield
    S3VectorsClient._bedrock_client = None


def _set_guardrail(monkeypatch, *, enabled):
    values = {
        "llm.providers.bedrock.guardrail.enabled": enabled,
        "llm.providers.bedrock.guardrail.id": GUARDRAIL_ID,
        "llm.providers.bedrock.guardrail.version": GUARDRAIL_VERSION,
    }
    monkeypatch.setattr(guardrail_module, "require_config", lambda key: values[key])


def _provided_options(client: _RecordedClient) -> dict:
    return dict(client.config._user_provided_options)


def _created_chat_model(monkeypatch):
    monkeypatch.setattr(agent_module, "Agent", lambda **kwargs: kwargs)
    return agent_module.create_agent(["space"])["model"]


def test_summarizer_client_config_unchanged(created_clients):
    summarizer = TopDownSummarizer("/tmp/proj", "space", codekb_service=_DummyService())
    summarizer._concurrency = 40
    summarizer._bedrock_client = None

    summarizer._get_bedrock_client()

    (client,) = created_clients
    assert client.service_name == "bedrock-runtime"
    assert client.region_name == require_config("llm.providers.bedrock.region")
    assert _provided_options(client) == {
        "read_timeout": int(require_config("llm.providers.bedrock.read_timeout")),
        "retries": {
            "max_attempts": TopDownSummarizer._MAX_BEDROCK_API_ATTEMPTS,
            "mode": "adaptive",
        },
        "max_pool_connections": 40,
    }


def test_summarizer_pool_has_floor_of_ten(created_clients):
    summarizer = TopDownSummarizer("/tmp/proj", "space", codekb_service=_DummyService())
    summarizer._concurrency = 2
    summarizer._bedrock_client = None

    summarizer._get_bedrock_client()

    assert _provided_options(created_clients[0])["max_pool_connections"] == 10


def test_business_context_client_config_unchanged(created_clients):
    extractor = RepoBusinessContextExtractor()
    extractor._bedrock_client = None

    extractor._get_bedrock_client()

    (client,) = created_clients
    assert client.service_name == "bedrock-runtime"
    assert client.region_name == require_config("llm.providers.bedrock.region")
    assert _provided_options(client) == {"read_timeout": extractor._bedrock_read_timeout}


def test_embedding_client_config_unchanged(created_clients):
    embeddings = S3VectorsClient(region="us-east-1")
    created_clients.clear()

    embeddings._generate_embedding("text")

    (client,) = created_clients
    assert client.service_name == "bedrock-runtime"
    assert client.region_name == "us-east-1"
    assert _provided_options(client) == {"max_pool_connections": S3VectorsClient._pool_size()}


def test_probe_client_config_unchanged(created_clients):
    _default_client()

    (client,) = created_clients
    assert client.service_name == "bedrock-runtime"
    assert client.region_name == require_config("llm.providers.bedrock.region")
    assert _provided_options(client) == {
        "connect_timeout": 5,
        "read_timeout": 60,
        "retries": {"max_attempts": 1},
    }


def test_chat_model_kwargs_include_guardrail(monkeypatch):
    _set_guardrail(monkeypatch, enabled=True)

    model = _created_chat_model(monkeypatch)

    assert model.config["guardrail_id"] == GUARDRAIL_ID
    assert model.config["guardrail_version"] == GUARDRAIL_VERSION


def test_overview_model_kwargs_include_guardrail(monkeypatch):
    _set_guardrail(monkeypatch, enabled=True)

    model = OverviewGeneratorBase(log_prefix="[test]")._create_model()

    assert model.config["guardrail_id"] == GUARDRAIL_ID
    assert model.config["guardrail_version"] == GUARDRAIL_VERSION


def test_guardrail_disabled_sends_no_kwargs(monkeypatch):
    _set_guardrail(monkeypatch, enabled=False)

    chat_model = _created_chat_model(monkeypatch)
    overview_model = OverviewGeneratorBase(log_prefix="[test]")._create_model()

    for model in (chat_model, overview_model):
        assert "guardrail_id" not in model.config
        assert "guardrail_version" not in model.config


def test_runtime_client_sends_only_the_options_that_are_set(created_clients):
    runtime_client(ClientPurpose.GENERATION, "eu-west-1", RuntimeClientOptions(read_timeout=7))
    runtime_client(
        ClientPurpose.PROBE,
        "eu-west-1",
        RuntimeClientOptions(
            read_timeout=1,
            connect_timeout=2,
            max_attempts=3,
            retry_mode="adaptive",
            max_pool_connections=4,
        ),
    )
    runtime_client(ClientPurpose.EMBEDDING, "eu-west-1", RuntimeClientOptions())

    only_read_timeout, everything, nothing = created_clients
    assert only_read_timeout.service_name == "bedrock-runtime"
    assert only_read_timeout.region_name == "eu-west-1"
    assert _provided_options(only_read_timeout) == {"read_timeout": 7}
    assert _provided_options(everything) == {
        "read_timeout": 1,
        "connect_timeout": 2,
        "retries": {"max_attempts": 3, "mode": "adaptive"},
        "max_pool_connections": 4,
    }
    assert _provided_options(nothing) == {}


def test_runtime_client_keeps_retry_mode_without_attempts(created_clients):
    runtime_client(
        ClientPurpose.GENERATION, "eu-west-1", RuntimeClientOptions(retry_mode="standard")
    )

    assert _provided_options(created_clients[0]) == {"retries": {"mode": "standard"}}


def test_strands_model_merges_settings_and_guardrail(monkeypatch):
    _set_guardrail(monkeypatch, enabled=True)

    model = strands_model(resolve_llm_settings(Workload.OVERVIEW))

    assert model.config["model_id"] == resolve_llm_settings(Workload.OVERVIEW).model_id
    assert model.config["guardrail_id"] == GUARDRAIL_ID


def test_invoke_guard_kwargs_follow_the_guardrail_setting(monkeypatch):
    _set_guardrail(monkeypatch, enabled=True)
    assert invoke_guard_kwargs() == {
        "guardrailIdentifier": GUARDRAIL_ID,
        "guardrailVersion": GUARDRAIL_VERSION,
    }

    _set_guardrail(monkeypatch, enabled=False)
    assert invoke_guard_kwargs() == {}


def _calls_outside_the_factory(is_forbidden_call) -> list[str]:
    factory_path = SRC_ROOT / "core" / "model_client.py"
    offenders = []
    for path in sorted(SRC_ROOT.rglob("*.py")):
        if path == factory_path:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and is_forbidden_call(node):
                offenders.append(f"{path.relative_to(SRC_ROOT)}:{node.lineno}")
    return offenders


def _is_bedrock_runtime_client_call(call: ast.Call) -> bool:
    function = call.func
    is_boto3_client = (
        isinstance(function, ast.Attribute)
        and function.attr == "client"
        and isinstance(function.value, ast.Name)
        and function.value.id == "boto3"
    )
    return (
        is_boto3_client
        and bool(call.args)
        and isinstance(call.args[0], ast.Constant)
        and call.args[0].value == "bedrock-runtime"
    )


def _is_named_call(call: ast.Call, name: str) -> bool:
    function = call.func
    return (isinstance(function, ast.Name) and function.id == name) or (
        isinstance(function, ast.Attribute) and function.attr == name
    )


def test_no_other_module_creates_bedrock_clients():
    assert _calls_outside_the_factory(_is_bedrock_runtime_client_call) == []
    assert _calls_outside_the_factory(lambda call: _is_named_call(call, "BedrockModel")) == []


def test_no_other_module_reads_guardrail_kwargs():
    assert (
        _calls_outside_the_factory(lambda call: _is_named_call(call, "get_guardrail_kwargs")) == []
    )
