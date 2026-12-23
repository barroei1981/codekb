"""Helpers for the agent's event stream: tool output as text, and stopping the model."""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncGenerator
from typing import Any

from strands import Agent

from ..core.prompt_spotlighting import publicize_markers
from .answer_usage import AnswerUsage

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


async def stop_model(agent: Agent, events: AsyncGenerator[Any, None], usage: AnswerUsage) -> None:
    """End an invocation whose consumer went away, including the model call behind it."""
    await events.aclose()
    # Ending the invocation clears the agent's cancel signal, possibly before the thread that
    # reads Bedrock has looked at it. Set again, it closes the connection at the next chunk.
    agent.cancel()
    logger.info("agent stream stopped by client, token usage: %s", usage.stopped())
