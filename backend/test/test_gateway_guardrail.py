"""Gateway guardrail: CodeKB applies the guardrail itself on calls sent to an AI gateway.

No network: ``ApplyGuardrail`` and the gateway are fakes, except for the retry
test, which drives a real botocore client through a ``before-send`` hook.
"""

import asyncio
import json
import logging
from types import SimpleNamespace

import boto3
import botocore.endpoint
import pytest
from botocore.awsrequest import AWSResponse
from botocore.config import Config
from strands.models import Model

import src.core.bedrock_guardrail as bedrock_guardrail_module
import src.core.gateway_guardrail as gateway_guardrail
from src.core.gateway_guardrail import (
    GatewayCircuit,
    GatewayUnavailable,
    GuardedRuntimeClient,
    GuardedStrandsModel,
    GuardrailBlocked,
    guard_texts,
)
from src.core.llm_settings import Workload

from .bedrock_fakes import (
    FakeGatewayClient,
    FakeGuardrailClient,
    blocking_rule,
    fake_apply_guardrail,
    masking_rule,
)

SECRET = "ada@example.com"
WORKLOAD = Workload.SUMMARIZATION


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture(autouse=True)
def _guardrail_enabled(monkeypatch):
    values = {
        "llm.providers.bedrock.guardrail.enabled": True,
        "llm.providers.bedrock.guardrail.id": "gr-abc",
        "llm.providers.bedrock.guardrail.version": "3",
    }
    monkeypatch.setattr(bedrock_guardrail_module, "require_config", lambda key: values[key])


@pytest.fixture
def guardrail(monkeypatch):
    """Install a recording ``ApplyGuardrail`` client; tests set ``guardrail.rule``."""
    client = FakeGuardrailClient()
    monkeypatch.setattr(gateway_guardrail, "_apply_guardrail_client", lambda: client)
    return client


@pytest.fixture
def circuit():
    return GatewayCircuit(threshold=3, clock=FakeClock())


def _body(content, **extra):
    return json.dumps({"messages": [{"role": "user", "content": content}], **extra})


def _sent_user_content(gateway):
    return json.loads(gateway.requests[-1]["body"])["messages"][0]["content"]


def test_none_action_passes_text_unchanged(guardrail):
    assert guard_texts(["a", "b"], "INPUT", WORKLOAD) == ["a", "b"]
    (call,) = guardrail.calls
    assert call["guardrailIdentifier"] == "gr-abc"
    assert call["guardrailVersion"] == "3"
    assert call["source"] == "INPUT"
    assert call["content"] == [{"text": {"text": "a"}}, {"text": {"text": "b"}}]


def test_guard_texts_with_no_text_makes_no_call(guardrail):
    assert guard_texts([], "INPUT", WORKLOAD) == []
    assert guardrail.calls == []


def test_input_masked_text_is_sent(guardrail, circuit):
    guardrail._rule = masking_rule(SECRET)
    gateway = FakeGatewayClient()
    client = GuardedRuntimeClient(gateway, WORKLOAD, circuit)

    client.invoke_model(modelId="m", body=_body(f"mail {SECRET} now"))

    assert _sent_user_content(gateway) == "mail {EMAIL} now"


def test_input_blocks_inside_content_blocks_and_tool_results(guardrail, circuit):
    guardrail._rule = masking_rule(SECRET)
    gateway = FakeGatewayClient()
    content = [
        {"type": "text", "text": f"see {SECRET}"},
        {"type": "tool_result", "tool_use_id": "t1", "content": f"found {SECRET}"},
    ]

    GuardedRuntimeClient(gateway, WORKLOAD, circuit).invoke_model(
        modelId="m", body=_body(content, max_tokens=5)
    )

    sent = json.loads(gateway.requests[0]["body"])
    assert sent["max_tokens"] == 5
    assert sent["messages"][0]["content"][0]["text"] == "see {EMAIL}"
    assert sent["messages"][0]["content"][1]["content"] == "found {EMAIL}"
    assert len(guardrail.calls) == 2  # one for the request, one for the response


def test_output_is_guarded_before_use(guardrail, circuit):
    guardrail._rule = masking_rule("hunter2", "{KEY}")
    gateway = FakeGatewayClient(answer="the password is hunter2")

    response = GuardedRuntimeClient(gateway, WORKLOAD, circuit).invoke_model(
        modelId="m", body=_body("what is the password")
    )

    payload = json.loads(response["body"].read())
    assert payload["content"] == [{"type": "text", "text": "the password is {KEY}"}]
    assert [call["source"] for call in guardrail.calls] == ["INPUT", "OUTPUT"]


def test_thinking_blocks_are_not_sent_to_the_guardrail(guardrail, circuit):
    gateway = FakeGatewayClient()
    gateway.invoke_model = lambda **kwargs: {
        "body": SimpleNamespace(
            read=lambda: json.dumps(
                {
                    "content": [
                        {"type": "thinking", "thinking": "private", "signature": "sig"},
                        {"type": "text", "text": "answer"},
                    ]
                }
            ).encode()
        )
    }

    GuardedRuntimeClient(gateway, WORKLOAD, circuit).invoke_model(modelId="m", body=_body("q"))

    output_call = guardrail.calls[-1]
    assert output_call["content"] == [{"text": {"text": "answer"}}]


def test_blocked_assessment_refuses_input_without_calling_gateway(guardrail, circuit, caplog):
    guardrail._rule = blocking_rule("forbidden")
    gateway = FakeGatewayClient()

    with caplog.at_level(logging.WARNING):
        with pytest.raises(GuardrailBlocked) as blocked:
            GuardedRuntimeClient(gateway, WORKLOAD, circuit).invoke_model(
                modelId="m", body=_body("forbidden text")
            )

    assert blocked.value.source == "INPUT"
    assert blocked.value.workload is WORKLOAD
    assert gateway.requests == []
    assert "Guardrail blocked a gateway input for the summarization workload" in caplog.text
    assert "forbidden text" not in caplog.text


def test_blocked_assessment_refuses_output(guardrail, circuit):
    guardrail._rule = blocking_rule("forbidden", only_source="OUTPUT")
    gateway = FakeGatewayClient(answer="a forbidden answer")

    with pytest.raises(GuardrailBlocked) as blocked:
        GuardedRuntimeClient(gateway, WORKLOAD, circuit).invoke_model(
            modelId="m", body=_body("question")
        )

    assert blocked.value.source == "OUTPUT"
    assert str(blocked.value) == "The answer was blocked by the content guardrail."


@pytest.mark.parametrize(
    "response",
    [
        fake_apply_guardrail("GUARDRAIL_INTERVENED", ["x"], []),
        fake_apply_guardrail("SOMETHING_NEW"),
        fake_apply_guardrail(
            "GUARDRAIL_INTERVENED",
            [],
            [{"sensitiveInformationPolicy": {"piiEntities": [{"action": "ANONYMIZED"}]}}],
        ),
        fake_apply_guardrail(
            "GUARDRAIL_INTERVENED",
            ["x"],
            [
                {"sensitiveInformationPolicy": {"piiEntities": [{"action": "ANONYMIZED"}]}},
                {"topicPolicy": {"topics": [{"action": "BLOCKED"}]}},
            ],
        ),
    ],
    ids=["no-assessment", "unknown-action", "outputs-missing", "mixed-with-block"],
)
def test_unclear_or_mixed_answers_fail_closed(guardrail, response):
    guardrail._rule = lambda texts, source: response

    with pytest.raises(GuardrailBlocked):
        guard_texts(["one text"], "INPUT", WORKLOAD)


def test_guardrail_kwargs_not_sent_to_gateway(guardrail, circuit):
    gateway = FakeGatewayClient()

    GuardedRuntimeClient(gateway, WORKLOAD, circuit).invoke_model(
        modelId="model-1",
        body=_body("q"),
        guardrailIdentifier="gr-abc",
        guardrailVersion="3",
        accept="application/json",
    )

    (request,) = gateway.requests
    assert set(request) == {"modelId", "body", "accept"}


@pytest.fixture
def real_gateway_client(monkeypatch):
    """A real botocore client whose every request is answered 503 by a before-send hook."""
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    # Retry back-off is the only use of the endpoint module's clock.
    monkeypatch.setattr(botocore.endpoint, "time", SimpleNamespace(sleep=lambda seconds: None))
    attempts = []

    def answer_503(request, **kwargs):
        attempts.append(request.url)
        return AWSResponse(request.url, 503, {}, SimpleNamespace(stream=lambda: iter([b"{}"])))

    def build(max_attempts):
        # The suite replaces boto3.client with a shared fake; a session builds a real client.
        client = boto3.session.Session().client(
            "bedrock-runtime",
            region_name="us-east-1",
            endpoint_url="https://gateway.example.com",
            config=Config(retries={"max_attempts": max_attempts, "mode": "standard"}),
        )
        client.meta.events.register("before-send.bedrock-runtime.*", answer_503)
        return client

    build.attempts = attempts
    return build


def test_gateway_down_raises_clear_error_after_configured_retries(
    guardrail, circuit, real_gateway_client, caplog
):
    client = GuardedRuntimeClient(real_gateway_client(max_attempts=4), WORKLOAD, circuit)

    with caplog.at_level(logging.ERROR):
        with pytest.raises(GatewayUnavailable) as unavailable:
            client.invoke_model(modelId="m", body=_body("q"))

    # botocore's max_attempts counts the retries after the first request.
    assert len(real_gateway_client.attempts) == 4 + 1
    assert str(unavailable.value) == "The AI gateway could not be reached."
    assert unavailable.value.status == 503
    assert "summarization workload (HTTP status 503)" in caplog.text


def test_client_errors_from_the_gateway_pass_through(guardrail, circuit):
    from botocore.exceptions import ClientError

    class Rejecting:
        def invoke_model(self, **kwargs):
            raise ClientError(
                {
                    "Error": {"Code": "ValidationException"},
                    "ResponseMetadata": {"HTTPStatusCode": 400},
                },
                "InvokeModel",
            )

    with pytest.raises(ClientError):
        GuardedRuntimeClient(Rejecting(), WORKLOAD, circuit).invoke_model(
            modelId="m", body=_body("q")
        )


def _down_gateway():
    from botocore.exceptions import EndpointConnectionError

    class Down:
        calls = 0

        def invoke_model(self, **kwargs):
            Down.calls += 1
            raise EndpointConnectionError(endpoint_url="https://gateway.example.com")

    return Down()


def test_circuit_opens_after_threshold(guardrail):
    clock = FakeClock()
    circuit = GatewayCircuit(threshold=3, clock=clock)
    gateway = _down_gateway()
    client = GuardedRuntimeClient(gateway, WORKLOAD, circuit)

    for _ in range(3):
        with pytest.raises(GatewayUnavailable):
            client.invoke_model(modelId="m", body=_body("q"))
    assert type(gateway).calls == 3

    with pytest.raises(GatewayUnavailable) as open_circuit:
        client.invoke_model(modelId="m", body=_body("q"))
    assert type(gateway).calls == 3
    assert open_circuit.value.status is None


def test_circuit_lets_one_probe_through_per_minute_and_closes_on_success(guardrail):
    clock = FakeClock()
    circuit = GatewayCircuit(threshold=2, clock=clock)
    down = GuardedRuntimeClient(_down_gateway(), WORKLOAD, circuit)
    for _ in range(2):
        with pytest.raises(GatewayUnavailable):
            down.invoke_model(modelId="m", body=_body("q"))

    clock.now += 59
    with pytest.raises(GatewayUnavailable):
        circuit.admit(WORKLOAD)

    clock.now += 2
    circuit.admit(WORKLOAD)  # the probe is admitted
    with pytest.raises(GatewayUnavailable):
        circuit.admit(WORKLOAD)  # only one per interval

    healthy = GuardedRuntimeClient(FakeGatewayClient(), WORKLOAD, circuit)
    clock.now += 61
    healthy.invoke_model(modelId="m", body=_body("q"))  # the probe succeeds
    healthy.invoke_model(modelId="m", body=_body("q"))  # closed again


def test_failed_probe_keeps_circuit_open(guardrail):
    clock = FakeClock()
    circuit = GatewayCircuit(threshold=1, clock=clock)
    client = GuardedRuntimeClient(_down_gateway(), WORKLOAD, circuit)
    with pytest.raises(GatewayUnavailable):
        client.invoke_model(modelId="m", body=_body("q"))

    clock.now += 61
    with pytest.raises(GatewayUnavailable):
        client.invoke_model(modelId="m", body=_body("q"))  # the probe fails

    with pytest.raises(GatewayUnavailable):
        circuit.admit(WORKLOAD)


class ScriptedModel(Model):
    """A Strands model that streams scripted events and records what it was sent."""

    def __init__(self, events):
        self._events = events
        self.received = []
        self.config = {"model_id": "m"}

    def update_config(self, **model_config):
        self.config.update(model_config)

    def get_config(self):
        return self.config

    def structured_output(self, output_model, prompt, system_prompt=None, **kwargs):
        raise AssertionError("not used")

    async def stream(self, messages, tool_specs=None, system_prompt=None, **kwargs):
        self.received.append(messages)
        for event in self._events:
            yield event


def _text_events(*pieces):
    return [
        {"messageStart": {"role": "assistant"}},
        *[
            {"contentBlockDelta": {"delta": {"text": piece}, "contentBlockIndex": 0}}
            for piece in pieces
        ],
        {"contentBlockStop": {"contentBlockIndex": 0}},
        {"messageStop": {"stopReason": "end_turn"}},
    ]


def _collect(model, messages):
    async def run():
        return [event async for event in model.stream(messages)]

    return asyncio.run(run())


def test_strands_stream_buffers_until_output_guarded(guardrail, circuit):
    guardrail._rule = masking_rule("hunter2", "{KEY}")
    inner = ScriptedModel(_text_events("the pass", "word is hun", "ter2."))
    messages = [
        {"role": "user", "content": [{"text": f"mail {SECRET}"}]},
        {
            "role": "user",
            "content": [{"toolResult": {"toolUseId": "t", "content": [{"text": f"hit {SECRET}"}]}}],
        },
    ]

    events = _collect(GuardedStrandsModel(inner, WORKLOAD, circuit), messages)

    assert events == [
        {"messageStart": {"role": "assistant"}},
        {
            "contentBlockDelta": {
                "delta": {"text": "the password is {KEY}."},
                "contentBlockIndex": 0,
            }
        },
        {"contentBlockStop": {"contentBlockIndex": 0}},
        {"messageStop": {"stopReason": "end_turn"}},
    ]
    sent_to_guardrail = [(call["source"], call["content"]) for call in guardrail.calls]
    assert sent_to_guardrail == [
        ("INPUT", [{"text": {"text": f"mail {SECRET}"}}, {"text": {"text": f"hit {SECRET}"}}]),
        ("OUTPUT", [{"text": {"text": "the password is hunter2."}}]),
    ]


def test_strands_input_is_masked_and_caller_messages_untouched(guardrail, circuit):
    guardrail._rule = masking_rule(SECRET)
    inner = ScriptedModel(_text_events("fine"))
    messages = [{"role": "user", "content": [{"text": f"mail {SECRET}"}]}]

    _collect(GuardedStrandsModel(inner, WORKLOAD, circuit), messages)

    assert inner.received[0][0]["content"][0]["text"] == "mail {EMAIL}"
    assert messages[0]["content"][0]["text"] == f"mail {SECRET}"


def test_strands_blocked_output_is_never_released(guardrail, circuit):
    guardrail._rule = blocking_rule("forbidden", only_source="OUTPUT")
    inner = ScriptedModel(_text_events("a forbidden ", "answer"))
    released = []

    async def run():
        model = GuardedStrandsModel(inner, WORKLOAD, circuit)
        async for event in model.stream([{"role": "user", "content": [{"text": "q"}]}]):
            released.append(event)

    with pytest.raises(GuardrailBlocked):
        asyncio.run(run())

    assert [next(iter(event)) for event in released] == ["messageStart"]


def test_strands_delegates_config_and_attributes(circuit):
    inner = ScriptedModel([])
    inner.client = "inner-client"
    model = GuardedStrandsModel(inner, WORKLOAD, circuit)

    model.update_config(model_id="other")

    assert model.get_config()["model_id"] == "other"
    assert model.client == "inner-client"


def test_strands_gateway_down_raises_unavailable(guardrail, circuit):
    from botocore.exceptions import EndpointConnectionError

    class Down(ScriptedModel):
        async def stream(self, messages, tool_specs=None, system_prompt=None, **kwargs):
            raise EndpointConnectionError(endpoint_url="https://gateway.example.com")
            yield  # pragma: no cover

    with pytest.raises(GatewayUnavailable):
        _collect(
            GuardedStrandsModel(Down([]), WORKLOAD, circuit),
            [{"role": "user", "content": [{"text": "q"}]}],
        )
