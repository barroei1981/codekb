"""The model client factory: every client keeps today's configuration.

The characterization tests run through each call site, so they pass before and
after the sites move behind ``src.core.model_client``.
"""

import ast
import io
import json
import logging
from pathlib import Path
from types import SimpleNamespace

import boto3
import pytest

import src.agent.codekb_agent as agent_module
import src.core.bedrock_guardrail as guardrail_module
import src.core.model_client as model_client_module
from src.analysis.repo_business_context_extractor import RepoBusinessContextExtractor
from src.core.config import require_config
from src.core.llm_settings import Workload
from src.core.llm_settings import resolve as resolve_llm_settings
from src.core.gateway_guardrail import GatewayCircuit, GuardedRuntimeClient, GuardedStrandsModel
from src.core.llm_startup_check import _default_client
from src.core.logging_utils import ConfigurationError
from src.core.model_client import (
    ClientPurpose,
    RuntimeClientOptions,
    gateway_enabled,
    invoke_guard_kwargs,
    runtime_client,
    strands_model,
    validate_gateway_config,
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


GATEWAY_URL = "https://gateway.example.com/bedrock"
GATEWAY_KEY_ENV = "TEST_GATEWAY_KEY"
GATEWAY_KEY_VALUE = "sk-test-gateway-value"


class _GatewayRecordedClient(_RecordedClient):
    def __init__(self, service_name, region_name, config, endpoint_url):
        super().__init__(service_name, region_name, config)
        self.endpoint_url = endpoint_url
        self.hooks: list[tuple[str, object]] = []
        self.meta = SimpleNamespace(events=SimpleNamespace(register=self._register))

    def _register(self, event_name, handler):
        self.hooks.append((event_name, handler))


class _RecordedBedrockModel:
    """A ``BedrockModel`` stand-in that keeps its keyword arguments and a recorded client."""

    def __init__(self, **kwargs):
        self.config = {key: value for key, value in kwargs.items() if key != "endpoint_url"}
        self.client = boto3.client("bedrock-runtime", endpoint_url=kwargs.get("endpoint_url"))


@pytest.fixture
def gateway_clients(monkeypatch):
    """Record every ``boto3.client`` call, with the endpoint and the hooks registered on it."""
    clients: list[_GatewayRecordedClient] = []
    monkeypatch.setattr(model_client_module, "BedrockModel", _RecordedBedrockModel)

    def record(service_name, *args, region_name=None, config=None, endpoint_url=None, **kwargs):
        client = _GatewayRecordedClient(service_name, region_name, config, endpoint_url)
        clients.append(client)
        return client

    monkeypatch.setattr(boto3, "client", record)
    return clients


@pytest.fixture
def gateway_settings(monkeypatch):
    """Configuration with the gateway on and the guardrail on; tests change entries in place."""
    values = {
        "llm.gateway.enabled": True,
        "llm.gateway.base_url": GATEWAY_URL,
        "llm.gateway.api_key_env": GATEWAY_KEY_ENV,
        "llm.gateway.api_key_header": "x-api-key",
        "llm.gateway.protocol": "bedrock_compatible",
        "llm.gateway.circuit_breaker_threshold": 5,
        "llm.providers.bedrock.region": "us-east-1",
        "llm.providers.bedrock.guardrail.enabled": True,
        "llm.providers.bedrock.guardrail.id": GUARDRAIL_ID,
        "llm.providers.bedrock.guardrail.version": GUARDRAIL_VERSION,
    }
    monkeypatch.setattr(model_client_module, "require_config", lambda key: values[key])
    monkeypatch.setattr(guardrail_module, "require_config", lambda key: values[key])
    monkeypatch.setenv(GATEWAY_KEY_ENV, GATEWAY_KEY_VALUE)
    monkeypatch.setattr(model_client_module, "_gateway_circuit", None)
    return values


def test_gateway_is_off_by_default():
    assert gateway_enabled() is False


def test_gateway_disabled_is_todays_behaviour(created_clients, monkeypatch):
    client = runtime_client(ClientPurpose.GENERATION, "us-east-1", RuntimeClientOptions())
    model = strands_model(resolve_llm_settings(Workload.CHAT))

    assert client is created_clients[0]
    assert type(model).__name__ == "BedrockModel"
    validate_gateway_config()


def test_startup_refuses_openai_compatible(gateway_settings):
    gateway_settings["llm.gateway.protocol"] = "openai_compatible"

    with pytest.raises(ConfigurationError) as error:
        validate_gateway_config()

    assert str(error.value) == (
        "llm.gateway.protocol 'openai_compatible' is not supported in this version; "
        "set bedrock_compatible"
    )


@pytest.mark.parametrize(
    "base_url", ["http://gateway.example.com", "", "https://", "gateway.example.com"]
)
def test_startup_refuses_base_url_that_is_not_https_with_a_host(gateway_settings, base_url):
    gateway_settings["llm.gateway.base_url"] = base_url

    with pytest.raises(ConfigurationError, match="llm.gateway.base_url must be an https URL"):
        validate_gateway_config()


def test_startup_refuses_unset_api_key_variable(gateway_settings, monkeypatch):
    monkeypatch.delenv(GATEWAY_KEY_ENV)

    with pytest.raises(ConfigurationError) as error:
        validate_gateway_config()

    assert GATEWAY_KEY_ENV in str(error.value)


def test_startup_refuses_unset_api_key_variable_with_the_guardrail_off(
    gateway_settings, monkeypatch
):
    gateway_settings["llm.providers.bedrock.guardrail.enabled"] = False
    monkeypatch.delenv(GATEWAY_KEY_ENV)

    with pytest.raises(ConfigurationError, match=GATEWAY_KEY_ENV):
        validate_gateway_config()


def test_startup_refuses_blank_api_key_variable_name(gateway_settings):
    gateway_settings["llm.gateway.api_key_env"] = ""

    with pytest.raises(ConfigurationError, match="CODEKB_LLM_GATEWAY_API_KEY_ENV"):
        validate_gateway_config()


def test_startup_accepts_guarded_paths_and_logs_only_the_host(
    gateway_settings, gateway_clients, caplog
):
    with caplog.at_level(logging.INFO):
        validate_gateway_config()

    assert (
        "AI gateway mode enabled for generation (protocol bedrock_compatible); "
        "embeddings use Bedrock directly (host gateway.example.com)"
    ) in caplog.text
    assert GATEWAY_URL not in caplog.text
    assert GATEWAY_KEY_VALUE not in caplog.text


def test_startup_names_workload_without_guarded_path(
    gateway_settings, gateway_clients, monkeypatch
):
    real_strands_model = model_client_module.strands_model

    def unguarded_for_overview(settings):
        model = real_strands_model(settings)
        return model._inner if settings.workload is Workload.OVERVIEW else model

    monkeypatch.setattr(model_client_module, "strands_model", unguarded_for_overview)

    with pytest.raises(ConfigurationError) as error:
        validate_gateway_config()

    assert str(error.value) == (
        "AI gateway enabled with the guardrail on, but the overview workload's model path "
        "does not apply the guardrail"
    )


def test_startup_does_not_require_guarded_paths_with_the_guardrail_off(
    gateway_settings, gateway_clients, caplog
):
    gateway_settings["llm.providers.bedrock.guardrail.enabled"] = False

    validate_gateway_config()

    assert isinstance(
        runtime_client(
            ClientPurpose.GENERATION,
            "us-east-1",
            RuntimeClientOptions(),
            workload=Workload.SUMMARIZATION,
        ),
        _GatewayRecordedClient,
    )


@pytest.mark.parametrize("workload", [Workload.SUMMARIZATION, Workload.BUSINESS_CONTEXT])
def test_generation_client_goes_to_the_gateway_and_is_guarded(
    gateway_settings, gateway_clients, workload
):
    options = RuntimeClientOptions(read_timeout=7, max_attempts=3, retry_mode="adaptive")

    client = runtime_client(ClientPurpose.GENERATION, "eu-west-1", options, workload=workload)

    assert isinstance(client, GuardedRuntimeClient)
    (created,) = gateway_clients
    assert created.endpoint_url == GATEWAY_URL
    assert created.region_name == "eu-west-1"
    assert _provided_options(created) == {
        "read_timeout": 7,
        "retries": {"max_attempts": 3, "mode": "adaptive"},
    }


def test_generation_client_in_gateway_mode_needs_a_workload(gateway_settings, gateway_clients):
    with pytest.raises(ValueError, match="workload"):
        runtime_client(ClientPurpose.GENERATION, "us-east-1", RuntimeClientOptions())


def test_embeddings_and_probe_stay_direct_in_gateway_mode(gateway_settings, gateway_clients):
    embedding = runtime_client(ClientPurpose.EMBEDDING, "us-east-1", RuntimeClientOptions())
    probe = runtime_client(ClientPurpose.PROBE, "us-east-1", RuntimeClientOptions())

    assert embedding is gateway_clients[0] and probe is gateway_clients[1]
    assert [client.endpoint_url for client in gateway_clients] == [None, None]
    assert [client.hooks for client in gateway_clients] == [[], []]


def test_api_key_header_added_and_not_logged(gateway_settings, gateway_clients, caplog):
    with caplog.at_level(logging.DEBUG):
        runtime_client(
            ClientPurpose.GENERATION,
            "us-east-1",
            RuntimeClientOptions(),
            workload=Workload.SUMMARIZATION,
        )
        validate_gateway_config()

    ((event_name, hook), *_) = gateway_clients[0].hooks
    request = SimpleNamespace(headers={})
    hook(request=request)
    assert event_name == "before-send.bedrock-runtime.*"
    assert request.headers == {"x-api-key": GATEWAY_KEY_VALUE}
    assert GATEWAY_KEY_VALUE not in caplog.text


def test_api_key_header_name_is_configurable(gateway_settings, gateway_clients):
    gateway_settings["llm.gateway.api_key_header"] = "Authorization"

    runtime_client(
        ClientPurpose.GENERATION,
        "us-east-1",
        RuntimeClientOptions(),
        workload=Workload.SUMMARIZATION,
    )

    request = SimpleNamespace(headers={})
    gateway_clients[0].hooks[0][1](request=request)
    assert request.headers == {"Authorization": GATEWAY_KEY_VALUE}


def test_strands_model_in_gateway_mode_is_guarded_and_keeps_the_guardrail_off_the_wire(
    gateway_settings, gateway_clients
):
    settings = resolve_llm_settings(Workload.CHAT)

    model = strands_model(settings)

    assert isinstance(model, GuardedStrandsModel)
    inner = model._inner
    assert inner.client.endpoint_url == GATEWAY_URL
    assert inner.config["model_id"] == settings.model_id
    assert "guardrail_id" not in inner.config
    ((event_name, hook),) = inner.client.hooks
    request = SimpleNamespace(headers={})
    hook(request=request)
    assert event_name == "before-send.bedrock-runtime.*"
    assert request.headers == {"x-api-key": GATEWAY_KEY_VALUE}


def test_strands_model_without_guardrail_in_gateway_mode_is_a_plain_gateway_model(
    gateway_settings, gateway_clients
):
    gateway_settings["llm.providers.bedrock.guardrail.enabled"] = False

    model = strands_model(resolve_llm_settings(Workload.OVERVIEW))

    assert isinstance(model, _RecordedBedrockModel)
    assert model.client.endpoint_url == GATEWAY_URL


def test_every_gateway_client_shares_one_circuit(gateway_settings, gateway_clients):
    first = runtime_client(
        ClientPurpose.GENERATION, "us-east-1", RuntimeClientOptions(), Workload.SUMMARIZATION
    )
    second = runtime_client(
        ClientPurpose.GENERATION, "us-east-1", RuntimeClientOptions(), Workload.BUSINESS_CONTEXT
    )
    chat = strands_model(resolve_llm_settings(Workload.CHAT))

    assert first._circuit is second._circuit is chat._circuit
    assert isinstance(first._circuit, GatewayCircuit)
    assert first._circuit._threshold == 5


def test_app_checks_the_gateway_configuration_at_startup():
    app_tree = ast.parse((SRC_ROOT / "api" / "app.py").read_text(encoding="utf-8"))

    startup_calls = [
        statement.value.func.id
        for statement in app_tree.body
        if isinstance(statement, ast.Expr)
        and isinstance(statement.value, ast.Call)
        and isinstance(statement.value.func, ast.Name)
    ]

    assert "validate_gateway_config" in startup_calls
