"""Apply the secret/PII guardrail ourselves on generation calls sent to an AI gateway.

On the direct Bedrock path the guardrail is attached to the call and Bedrock
evaluates it. A gateway signs the onward call with its own credentials and does
not evaluate it, so CodeKB runs ``ApplyGuardrail`` on every request before it is
sent and on every response before it is used.

The deployed guardrail anonymizes: ``ApplyGuardrail`` reports
``GUARDRAIL_INTERVENED`` for every masked e-mail or key. To match the direct
path, masked text is sent or used as is, and a call is refused only when an
assessment blocks.
"""

from __future__ import annotations

import copy
import io
import json
import logging
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import contextmanager
from typing import Any, Literal

from botocore import exceptions as botocore_exceptions
from strands.models import Model

from .circuit_breaker import CircuitBreaker
from .config import require_config
from .llm_settings import Workload

logger = logging.getLogger(__name__)

GuardSource = Literal["INPUT", "OUTPUT"]

GATEWAY_PROBE_INTERVAL_SECONDS = 60

_ANONYMIZED_ONLY = frozenset({"ANONYMIZED", "NONE"})
_TEXT_KEYS = frozenset({"text", "content"})
_STREAM_END = object()


class GuardrailBlocked(Exception):
    """The guardrail refused the text of a gateway call."""

    def __init__(self, source: GuardSource, workload: Workload) -> None:
        self.source = source
        self.workload = workload
        subject = "request" if source == "INPUT" else "answer"
        super().__init__(f"The {subject} was blocked by the content guardrail.")


class GatewayUnavailable(Exception):
    """The AI gateway could not be reached, or answered with a server error."""

    def __init__(self, workload: Workload, status: int | None = None) -> None:
        self.workload = workload
        self.status = status
        super().__init__("The AI gateway could not be reached.")


class GatewayCircuit:
    """Stops generation calls while the gateway is down, and lets one probe through per minute.

    ``CircuitBreaker`` only opens, so a successful probe replaces it with a new one.
    """

    def __init__(self, threshold: int, clock: Callable[[], float] = time.monotonic) -> None:
        self._threshold = threshold
        self._clock = clock
        self._breaker = CircuitBreaker(threshold)
        self._next_probe_at = 0.0
        self._lock = threading.Lock()

    def admit(self, workload: Workload) -> None:
        """Raise ``GatewayUnavailable`` while the circuit is open, except for the probe call."""
        with self._lock:
            if not self._breaker.is_open:
                return
            now = self._clock()
            if now >= self._next_probe_at:
                self._next_probe_at = now + GATEWAY_PROBE_INTERVAL_SECONDS
                return
        raise GatewayUnavailable(workload)

    @contextmanager
    def observe(self, workload: Workload) -> Iterator[None]:
        """Record the outcome of one gateway request; unreachable becomes ``GatewayUnavailable``."""
        try:
            yield
        except Exception as exc:
            reachable, status = _classify_failure(exc)
            if reachable:
                self._record_success()
                raise
            self._record_failure()
            logger.error(
                "AI gateway unavailable for the %s workload (HTTP status %s)",
                workload.value,
                status,
            )
            raise GatewayUnavailable(workload, status) from exc
        self._record_success()

    def _record_success(self) -> None:
        with self._lock:
            if self._breaker.is_open:
                self._breaker = CircuitBreaker(self._threshold)
            else:
                self._breaker.record_success()

    def _record_failure(self) -> None:
        with self._lock:
            was_open = self._breaker.is_open
            self._breaker.record_failure()
            if self._breaker.is_open and not was_open:
                self._next_probe_at = self._clock() + GATEWAY_PROBE_INTERVAL_SECONDS


def _classify_failure(exc: Exception) -> tuple[bool, int | None]:
    """Return ``(gateway_answered, http_status)`` for an exception from a gateway request."""
    if isinstance(exc, (botocore_exceptions.ConnectionError, botocore_exceptions.HTTPClientError)):
        return False, None
    if isinstance(exc, botocore_exceptions.ClientError):
        status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
        if isinstance(status, int) and status >= 500:
            return False, status
    return True, None


_guardrail_client_lock = threading.Lock()
_guardrail_client: Any = None


def _apply_guardrail_client() -> Any:
    """The direct-Bedrock client that runs ``ApplyGuardrail``, created once."""
    from .model_client import ClientPurpose, RuntimeClientOptions, runtime_client

    global _guardrail_client
    with _guardrail_client_lock:
        if _guardrail_client is None:
            _guardrail_client = runtime_client(
                ClientPurpose.PROBE,
                require_config("llm.providers.bedrock.region"),
                RuntimeClientOptions(),
            )
        return _guardrail_client


def _action_values(node: Any) -> set[str]:
    """Every ``action`` value found anywhere in an ApplyGuardrail ``assessments`` tree."""
    if isinstance(node, dict):
        found = {value for key, value in node.items() if key == "action" and isinstance(value, str)}
        for child in node.values():
            found |= _action_values(child)
        return found
    if isinstance(node, list):
        return set().union(*(_action_values(child) for child in node))
    return set()


def guard_texts(texts: list[str], source: GuardSource, workload: Workload) -> list[str]:
    """Run one ``ApplyGuardrail`` call over ``texts`` and return the texts to use.

    Raises:
        GuardrailBlocked: an assessment blocks, or the answer cannot be read as a
            plain masking (the call fails closed).
    """
    if not texts:
        return []
    # Imported here because model_client imports this module for its wrappers.
    from .model_client import invoke_guard_kwargs

    response = _apply_guardrail_client().apply_guardrail(
        source=source,
        content=[{"text": {"text": text}} for text in texts],
        **invoke_guard_kwargs(),
    )
    action = response.get("action")
    if action == "NONE":
        return list(texts)
    outputs = response.get("outputs") or []
    actions = _action_values(response.get("assessments") or [])
    if (
        action == "GUARDRAIL_INTERVENED"
        and actions
        and actions <= _ANONYMIZED_ONLY
        and len(outputs) == len(texts)
    ):
        return [output.get("text", "") for output in outputs]
    logger.warning(
        "Guardrail blocked a gateway %s for the %s workload", source.lower(), workload.value
    )
    raise GuardrailBlocked(source, workload)


def _text_slots(node: Any) -> list[tuple[dict[str, Any], str]]:
    """The ``(container, key)`` of every non-blank text string in a request or response tree."""
    slots: list[tuple[dict[str, Any], str]] = []
    if isinstance(node, dict):
        for key, value in node.items():
            if key in _TEXT_KEYS and isinstance(value, str):
                if value.strip():
                    slots.append((node, key))
            else:
                slots.extend(_text_slots(value))
    elif isinstance(node, list):
        for child in node:
            slots.extend(_text_slots(child))
    return slots


def _guard_tree(node: Any, source: GuardSource, workload: Workload) -> None:
    """Replace every text string under ``node`` with its guarded text."""
    slots = _text_slots(node)
    guarded = guard_texts([container[key] for container, key in slots], source, workload)
    for (container, key), text in zip(slots, guarded):
        container[key] = text


class GuardedRuntimeClient:
    """A gateway ``bedrock-runtime`` client whose ``invoke_model`` applies the guardrail."""

    def __init__(self, gateway_client: Any, workload: Workload, circuit: GatewayCircuit) -> None:
        self._gateway_client = gateway_client
        self._workload = workload
        self._circuit = circuit

    def invoke_model(self, *, modelId: str, body: str, **kwargs: Any) -> dict[str, Any]:
        # The gateway cannot evaluate the guardrail; CodeKB already did.
        kwargs.pop("guardrailIdentifier", None)
        kwargs.pop("guardrailVersion", None)
        request = json.loads(body)
        _guard_tree(request.get("messages"), "INPUT", self._workload)
        self._circuit.admit(self._workload)
        with self._circuit.observe(self._workload):
            response = self._gateway_client.invoke_model(
                modelId=modelId, body=json.dumps(request), **kwargs
            )
            raw_body = response["body"].read()
        response_body = json.loads(raw_body, strict=False)
        _guard_tree(response_body, "OUTPUT", self._workload)
        return {**response, "body": io.BytesIO(json.dumps(response_body).encode("utf-8"))}


class GuardedStrandsModel(Model):
    """A Strands model on a gateway endpoint that applies the guardrail to what it sends and streams."""

    def __init__(self, inner: Model, workload: Workload, circuit: GatewayCircuit) -> None:
        self._inner = inner
        self._workload = workload
        self._circuit = circuit

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def update_config(self, **model_config: Any) -> None:
        self._inner.update_config(**model_config)

    def get_config(self) -> Any:
        return self._inner.get_config()

    def _guarded_messages(self, messages: Any) -> Any:
        guarded = copy.deepcopy(messages)
        _guard_tree(guarded, "INPUT", self._workload)
        return guarded

    async def structured_output(
        self, output_model: Any, prompt: Any, system_prompt: str | None = None, **kwargs: Any
    ) -> AsyncIterator[dict[str, Any]]:
        self._circuit.admit(self._workload)
        async for event in self._inner.structured_output(
            output_model, self._guarded_messages(prompt), system_prompt, **kwargs
        ):
            yield event

    async def stream(
        self,
        messages: Any,
        tool_specs: Any = None,
        system_prompt: str | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[Any]:
        guarded_messages = self._guarded_messages(messages)
        self._circuit.admit(self._workload)
        events = self._inner.stream(guarded_messages, tool_specs, system_prompt, **kwargs)
        events_iterator = events.__aiter__()
        pending_text: list[str] = []
        last_text_delta: dict[str, Any] = {}
        while True:
            with self._circuit.observe(self._workload):
                event = await anext(events_iterator, _STREAM_END)
            if event is _STREAM_END:
                return
            delta = event.get("contentBlockDelta")
            if delta is not None and isinstance(delta.get("delta", {}).get("text"), str):
                pending_text.append(delta["delta"]["text"])
                last_text_delta = delta
                continue
            if "contentBlockStop" in event and pending_text:
                (released,) = guard_texts(["".join(pending_text)], "OUTPUT", self._workload)
                pending_text.clear()
                yield {"contentBlockDelta": {**last_text_delta, "delta": {"text": released}}}
            yield event
