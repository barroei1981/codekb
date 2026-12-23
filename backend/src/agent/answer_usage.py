"""Token usage of one streamed answer, read off its events so that a stop loses none of it."""

from __future__ import annotations

import json
from typing import Any

from strands import Agent

from ..analysis.summarization_estimate import text_tokens
from ..core.config import get_config
from ..core.token_usage import TokenUsage
from ..vector.summarization_budget import TOKENS_PER_WORD


class AnswerUsage:
    """What the model calls of one answer have used so far.

    Bedrock reports a call's usage at the end of its stream. A finished call is therefore exact,
    and a call that was stopped has no reported usage at all: it is estimated, and marked so.
    """

    def __init__(self) -> None:
        self._agent: Agent | None = None
        self._model_id = ""
        self._reported = TokenUsage()
        self._call_open = False
        self._streamed: list[str] = []

    def bind(self, agent: Agent, model_id: str) -> None:
        self._agent = agent
        self._model_id = model_id

    def observe(self, event: dict[str, Any]) -> None:
        """Take in one event of ``Agent.stream_async``."""
        if event.get("start_event_loop"):
            self._call_open = True
            self._streamed = []
        chunk = event.get("event")
        if not isinstance(chunk, dict):
            return
        if "contentBlockDelta" in chunk:
            delta = chunk["contentBlockDelta"]["delta"]
            self._streamed.append(
                delta.get("text")
                or delta.get("toolUse", {}).get("input")
                or delta.get("reasoningContent", {}).get("text")
                or ""
            )
        elif "metadata" in chunk:
            reported = chunk["metadata"].get("usage", {})
            self._reported.add(
                self._model_id,
                input=reported.get("inputTokens", 0),
                output=reported.get("outputTokens", 0),
            )
            self._call_open = False

    def stopped(self) -> dict[str, Any] | None:
        """The usage of an answer stopped now; None when no model call was made.

        ``estimated`` names the part of the totals that the provider did not report.
        """
        usage = TokenUsage().merge(self._reported)
        estimate = self._open_call_estimate()
        if estimate:
            usage.add(self._model_id, **estimate)
        if usage.is_empty():
            return None
        record = usage.to_dict()
        if estimate:
            record["estimated"] = estimate
        return record

    def _open_call_estimate(self) -> dict[str, int] | None:
        if not self._call_open or self._agent is None:
            return None
        request = json.dumps(
            [
                self._agent.system_prompt,
                self._agent.messages,
                self._agent.tool_registry.get_all_tool_specs(),
            ],
            default=str,
        )
        return {"input": _tokens(request), "output": _tokens("".join(self._streamed))}


def _tokens(text: str) -> int:
    chars_per_token = get_config("estimates.chars_per_token")
    return text_tokens(text, float(chars_per_token) if chars_per_token else None, TOKENS_PER_WORD)
