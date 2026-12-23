"""Token usage of one streamed answer, read off its events so that a stop loses none of it."""

from __future__ import annotations

import json
import logging
from typing import Any

from strands import Agent

from ..analysis.summarization_estimate import text_tokens
from ..core.config import get_config
from ..core.token_usage import TokenUsage
from ..vector.summarization_budget import TOKENS_PER_WORD


logger = logging.getLogger(__name__)


class AnswerUsage:
    """What the model calls of one answer have used so far.

    Bedrock reports a call's usage at the end of its stream. A finished call is therefore exact,
    and a call that was stopped or broke off has none: it is estimated, and marked so.
    """

    def __init__(self) -> None:
        self._agent: Agent | None = None
        self._model_id = ""
        self._reported = TokenUsage()
        self._call_open = False
        self._call_streaming = False
        self._streamed: list[str] = []
        self._stop_reason: str | None = None
        # Calls that broke off mid-answer and were then tried again.
        self._abandoned = {"input": 0, "output": 0}

    def bind(self, agent: Agent, model_id: str) -> None:
        self._agent = agent
        self._model_id = model_id

    def observe(self, event: dict[str, Any]) -> dict[str, Any] | None:
        """Take in one event of ``Agent.stream_async``.

        Returns the usage so far when a call that asked for tools has just finished, so that it
        can be saved while the answer goes on.
        """
        if event.get("start_event_loop"):
            self._abandon_streaming_call()
            self._call_open = True
            self._streamed = []
        chunk = event.get("event")
        if not isinstance(chunk, dict):
            return None
        if "messageStart" in chunk:
            self._abandon_streaming_call()
            self._call_open = self._call_streaming = True
        elif "contentBlockDelta" in chunk:
            delta = chunk["contentBlockDelta"]["delta"]
            self._streamed.append(
                delta.get("text")
                or delta.get("toolUse", {}).get("input")
                or delta.get("reasoningContent", {}).get("text")
                or ""
            )
        elif "messageStop" in chunk:
            self._stop_reason = chunk["messageStop"].get("stopReason")
        elif "metadata" in chunk:
            reported = chunk["metadata"].get("usage", {})
            self._reported.add(
                self._model_id,
                input=reported.get("inputTokens", 0),
                output=reported.get("outputTokens", 0),
            )
            self._call_open = self._call_streaming = False
            logger.info(
                "agent model call usage: model=%s input=%s output=%s",
                self._model_id,
                reported.get("inputTokens", 0),
                reported.get("outputTokens", 0),
            )
            if self._stop_reason == "tool_use":
                return self._record(False)
        return None

    def _abandon_streaming_call(self) -> None:
        if not self._call_streaming:
            return
        for side, tokens in (self._open_call_estimate() or {}).items():
            self._abandoned[side] += tokens
        self._call_streaming = False
        self._streamed = []

    def stopped(self) -> dict[str, Any] | None:
        """The usage of an answer stopped now; None when no model call was made.

        ``estimated`` names the part of the totals that the provider did not report.
        """
        return self._record(self._call_open)

    def failed(self) -> dict[str, Any] | None:
        """The usage of an answer that failed now, as ``stopped`` reports it.

        A call that was refused before it streamed anything is not billed, so not estimated.
        """
        return self._record(self._call_streaming)

    def _record(self, include_open_call: bool) -> dict[str, Any] | None:
        usage = TokenUsage().merge(self._reported)
        estimate = dict(self._abandoned)
        for side, tokens in ((include_open_call and self._open_call_estimate()) or {}).items():
            estimate[side] += tokens
        if not any(estimate.values()):
            estimate = {}
        if estimate:
            usage.add(self._model_id, **estimate)
        if usage.is_empty():
            return None
        record = usage.to_dict()
        if estimate:
            record["estimated"] = estimate
        return record

    def _open_call_estimate(self) -> dict[str, int] | None:
        if self._agent is None:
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
