"""The only place that creates Bedrock runtime clients and Strands Bedrock models.

Every workload obtains its model client here, so the settings that shape a
client (timeouts, retries, pool size, guardrail) are applied in one module. The
factory is stateless: it creates one client per call, and a caller that shares a
client keeps its own lock and cache.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import Enum
from typing import Any

import boto3
from botocore.config import Config
from strands.models.bedrock import BedrockModel

from .bedrock_guardrail import GuardrailTarget, get_guardrail_kwargs
from .llm_settings import LlmSettings, strands_model_kwargs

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


def runtime_client(purpose: ClientPurpose, region: str, options: RuntimeClientOptions) -> Any:
    """Create a ``bedrock-runtime`` boto3 client configured with only the set options."""
    logger.debug("Creating bedrock-runtime client: purpose=%s, region=%s", purpose.value, region)
    return boto3.client("bedrock-runtime", region_name=region, config=_botocore_config(options))


def strands_model(settings: LlmSettings) -> BedrockModel:
    """Create the Strands Bedrock model for a workload, with the guardrail attached."""
    model_kwargs = strands_model_kwargs(settings)
    model_kwargs.update(get_guardrail_kwargs(GuardrailTarget.STRANDS_BEDROCK_MODEL))
    return BedrockModel(**model_kwargs)


def invoke_guard_kwargs() -> dict[str, str]:
    """Guardrail kwargs for an ``invoke_model`` call, or ``{}`` when the guardrail is off."""
    return get_guardrail_kwargs(GuardrailTarget.BOTO3_INVOKE_MODEL)
