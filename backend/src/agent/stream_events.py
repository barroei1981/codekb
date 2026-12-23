"""Helpers for the agent's event stream: tool output as text, and stopping the model."""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncGenerator
from types import SimpleNamespace
from typing import Any

from strands import Agent

from ..core.llm_settings import Workload, settings_error_from_bedrock
from ..core.llm_settings import resolve as resolve_llm_settings
from ..core.prompt_spotlighting import publicize_markers
from ..core.token_usage import from_strands_metrics
from ..vector.answer_usage import AnswerUsage

logger = logging.getLogger(__name__)


def tool_result_text(result: dict) -> str:
    """Flatten a Strands ToolResult's content blocks into display text."""
    parts: list[str] = []
    for block in result.get("content", []) or []:
        if "text" in block:
            parts.append(block["text"])
        elif "json" in block:
            parts.append(json.dumps(block["json"], default=str))
    # Display-only: swap the internal markers the model saw for the public
    # pair, so the internal boundary never leaves the backend.
    return publicize_markers("\n".join(parts))


def log_settings_error(exc: BaseException, model_id: str | None = None) -> bool:
    """Log a clear error if ``exc`` is Bedrock rejecting the chat settings.

    Returns True when it was. Resolving again is cheap and matches the settings
    the agent was built with, since configuration doesn't change at runtime.
    """
    try:
        settings_error = settings_error_from_bedrock(
            exc, resolve_llm_settings(Workload.CHAT, model_id)
        )
    except Exception:  # pragma: no cover - never mask the original failure
        return False
    if settings_error is None:
        return False
    logger.error(str(settings_error))
    return True


def log_failed_query_usage(agent: Agent, model_id: str) -> None:
    """Log what a query that failed had used; its caller gets an error and no usage."""
    result = SimpleNamespace(metrics=agent.event_loop_metrics)
    usage = from_strands_metrics(result, model_id).to_dict()
    logger.info("agent query failed, token usage: %s", usage)


def log_answer_usage(outcome: str, token_usage: dict[str, Any] | None) -> None:
    """The one record of an answer's usage that exists whether or not chats are saved."""
    logger.info("agent answer usage: outcome=%s usage=%s", outcome, token_usage)


async def stop_model(agent: Agent, events: AsyncGenerator[Any, None], usage: AnswerUsage) -> None:
    """End an invocation whose consumer went away, including the model call behind it."""
    await events.aclose()
    # Ending the invocation clears the agent's cancel signal, possibly before the thread that
    # reads Bedrock has looked at it. Set again, it closes the connection at the next chunk.
    agent.cancel()
    log_answer_usage("stopped", usage.stopped())
