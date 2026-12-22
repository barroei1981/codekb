"""The only place that creates Bedrock runtime clients and Strands Bedrock models.

Every workload obtains its model client here, so the settings that shape a
client (timeouts, retries, pool size, guardrail) are applied in one module. The
factory is stateless: it creates one client per call, and a caller that shares a
client keeps its own lock and cache.
"""

from __future__ import annotations

import logging
import os
import threading
from dataclasses import dataclass
from enum import Enum
from typing import Any
from urllib.parse import urlparse

import boto3
from botocore.config import Config
from strands.models import Model
from strands.models.bedrock import BedrockModel

from .bedrock_guardrail import GuardrailTarget, get_guardrail_kwargs
from .config import require_config
from .gateway_guardrail import GatewayCircuit, GuardedRuntimeClient, GuardedStrandsModel
from .llm_settings import LlmSettings, Workload, resolve, strands_model_kwargs
from .logging_utils import ConfigurationError

logger = logging.getLogger(__name__)


class ClientPurpose(Enum):
    GENERATION = "generation"
    EMBEDDING = "embedding"
    PROBE = "probe"


@dataclass(frozen=True)
class RuntimeClientOptions:
    """Botocore settings for a client; an option left as ``None`` is not sent."""

    read_timeout: int | None = None
    connect_timeout: int | None = None
    max_attempts: int | None = None
    retry_mode: str | None = None
    max_pool_connections: int | None = None


def _botocore_config(options: RuntimeClientOptions) -> Config:
    config_kwargs: dict[str, Any] = {}
    if options.read_timeout is not None:
        config_kwargs["read_timeout"] = options.read_timeout
    if options.connect_timeout is not None:
        config_kwargs["connect_timeout"] = options.connect_timeout
    retries: dict[str, Any] = {}
    if options.max_attempts is not None:
        retries["max_attempts"] = options.max_attempts
    if options.retry_mode is not None:
        retries["mode"] = options.retry_mode
    if retries:
        config_kwargs["retries"] = retries
    if options.max_pool_connections is not None:
        config_kwargs["max_pool_connections"] = options.max_pool_connections
    return Config(**config_kwargs)


_SUPPORTED_GATEWAY_PROTOCOL = "bedrock_compatible"
_GATEWAY_EVENT = "before-send.bedrock-runtime.*"
_STRANDS_WORKLOADS = frozenset({Workload.OVERVIEW, Workload.CHAT})

_gateway_circuit: GatewayCircuit | None = None
_gateway_circuit_lock = threading.Lock()


def gateway_enabled() -> bool:
    return bool(require_config("llm.gateway.enabled"))


def _guardrail_enabled() -> bool:
    return bool(require_config("llm.providers.bedrock.guardrail.enabled"))


def _shared_gateway_circuit() -> GatewayCircuit:
    """One circuit for the process, so every workload stops calling a gateway that is down."""
    global _gateway_circuit
    with _gateway_circuit_lock:
        if _gateway_circuit is None:
            _gateway_circuit = GatewayCircuit(
                int(require_config("llm.gateway.circuit_breaker_threshold"))
            )
        return _gateway_circuit


def _gateway_api_key() -> str:
    key_env = str(require_config("llm.gateway.api_key_env"))
    key = os.environ.get(key_env) if key_env else None
    if not key:
        raise ConfigurationError(
            "AI gateway enabled but the environment variable named by "
            f"CODEKB_LLM_GATEWAY_API_KEY_ENV ({key_env or 'unset'}) is not set"
        )
    return key


def _register_gateway_key(client: Any) -> None:
    header = str(require_config("llm.gateway.api_key_header"))
    key = _gateway_api_key()

    def add_gateway_key(request: Any, **_: Any) -> None:
        request.headers[header] = key

    client.meta.events.register(_GATEWAY_EVENT, add_gateway_key)


def _gateway_runtime_client(region: str, options: RuntimeClientOptions, workload: Workload) -> Any:
    client = boto3.client(
        "bedrock-runtime",
        region_name=region,
        endpoint_url=str(require_config("llm.gateway.base_url")),
        config=_botocore_config(options),
    )
    _register_gateway_key(client)
    if not _guardrail_enabled():
        return client
    return GuardedRuntimeClient(client, workload, _shared_gateway_circuit())


def runtime_client(
    purpose: ClientPurpose,
    region: str,
    options: RuntimeClientOptions,
    workload: Workload | None = None,
) -> Any:
    """Create a ``bedrock-runtime`` boto3 client configured with only the set options.

    In gateway mode a generation client needs its ``workload`` and sends to the gateway.
    """
    logger.debug("Creating bedrock-runtime client: purpose=%s, region=%s", purpose.value, region)
    if purpose is ClientPurpose.GENERATION and gateway_enabled():
        if workload is None:
            raise ValueError("A gateway generation client needs the workload it serves")
        return _gateway_runtime_client(region, options, workload)
    return boto3.client("bedrock-runtime", region_name=region, config=_botocore_config(options))


def strands_model(settings: LlmSettings) -> Model:
    """Create the Strands Bedrock model for a workload, with the guardrail attached."""
    model_kwargs = strands_model_kwargs(settings)
    if not gateway_enabled():
        model_kwargs.update(get_guardrail_kwargs(GuardrailTarget.STRANDS_BEDROCK_MODEL))
        return BedrockModel(**model_kwargs)
    model = BedrockModel(**model_kwargs, endpoint_url=str(require_config("llm.gateway.base_url")))
    _register_gateway_key(model.client)
    if not _guardrail_enabled():
        return model
    return GuardedStrandsModel(model, settings.workload, _shared_gateway_circuit())


def invoke_guard_kwargs() -> dict[str, str]:
    """Guardrail kwargs for an ``invoke_model`` call, or ``{}`` when the guardrail is off."""
    return get_guardrail_kwargs(GuardrailTarget.BOTO3_INVOKE_MODEL)


def _workload_client(workload: Workload) -> Any:
    """The client the factory gives ``workload``, as its call site would create it."""
    if workload in _STRANDS_WORKLOADS:
        return strands_model(resolve(workload))
    return runtime_client(
        ClientPurpose.GENERATION,
        str(require_config("llm.providers.bedrock.region")),
        RuntimeClientOptions(),
        workload,
    )


def validate_gateway_config() -> None:
    """Refuse to start on an unusable gateway setting, or one that would skip the guardrail.

    Raises:
        ConfigurationError: the gateway is on and its URL, protocol or key variable is
            wrong, or the guardrail is on and a workload's model path would not apply it.
    """
    if not gateway_enabled():
        return
    base_url = urlparse(str(require_config("llm.gateway.base_url")))
    if base_url.scheme != "https" or not base_url.hostname:
        raise ConfigurationError(
            "llm.gateway.base_url must be an https URL with a host "
            "(set CODEKB_LLM_GATEWAY_BASE_URL)"
        )
    protocol = str(require_config("llm.gateway.protocol"))
    if protocol != _SUPPORTED_GATEWAY_PROTOCOL:
        raise ConfigurationError(
            f"llm.gateway.protocol '{protocol}' is not supported in this version; "
            f"set {_SUPPORTED_GATEWAY_PROTOCOL}"
        )
    _gateway_api_key()
    if _guardrail_enabled():
        for workload in Workload:
            if not isinstance(
                _workload_client(workload), (GuardedRuntimeClient, GuardedStrandsModel)
            ):
                raise ConfigurationError(
                    f"AI gateway enabled with the guardrail on, but the {workload.value} "
                    "workload's model path does not apply the guardrail"
                )
    logger.info(
        "AI gateway mode enabled for generation (protocol %s); embeddings use Bedrock "
        "directly (host %s)",
        protocol,
        base_url.hostname,
    )
