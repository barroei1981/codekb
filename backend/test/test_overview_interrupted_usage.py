"""An overview run that fails or is killed keeps the token usage of its finished model calls."""

import copy
from contextlib import contextmanager
from unittest.mock import patch

import pytest
from strands.models import BedrockModel

from src.service.codekb_service import CodeKBService
from test.test_chat_failed_usage import MODEL_ID, breaking_off, lookup, tool_call


def answer(input_tokens: int, output_tokens: int) -> list[dict]:
    """A complete model call that answers in text."""
    usage = {
        "inputTokens": input_tokens,
        "outputTokens": output_tokens,
        "totalTokens": input_tokens + output_tokens,
    }
    return [
        {"messageStart": {"role": "assistant"}},
        {"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"text": "# Document"}}},
        {"contentBlockStop": {"contentBlockIndex": 0}},
        {"messageStop": {"stopReason": "end_turn"}},
        {"metadata": {"usage": usage, "metrics": {"latencyMs": 1}}},
    ]


@pytest.fixture()
def stored():
    """The space status and hyperspace config as they are on disk."""
    service = CodeKBService.instance()
    records = {"space": {"status": "READY"}, "hyperspace": {"space_ids": ["member"]}}

    def write(kind):
        return lambda *args, **kwargs: records.update({kind: copy.deepcopy(args[-1])})

    def read(kind):
        return lambda _id: copy.deepcopy(records[kind])

    with (
        patch.object(service, "_read_status", read("space")),
        patch.object(service, "_write_status", write("space")),
        patch.object(service, "_read_hyperspace", read("hyperspace")),
        patch.object(service, "_write_hyperspace", write("hyperspace")),
        patch.object(service.kb_manager, "_get_s3_bucket", return_value="bucket"),
        patch.object(service.kb_manager.s3_client, "put_object"),
    ):
        yield records


@contextmanager
def model_whose_calls_are(*calls):
    """The overview model answering each call in turn; a function is run for its stream."""
    remaining = list(calls)

    def converse_stream(_client, **_request):
        call = remaining.pop(0)
        return {"stream": call() if callable(call) else call}

    model = BedrockModel(model_id=MODEL_ID, region_name="us-east-1")
    model.client = type("Client", (), {"converse_stream": converse_stream})()
    with (
        patch("src.vector.overview_common.OverviewGeneratorBase._create_model", return_value=model),
        patch(
            "src.vector.space_overview_generator.SpaceOverviewGenerator._get_tools",
            return_value=[lookup],
        ),
    ):
        yield


def run_space_overview() -> None:
    CodeKBService.instance()._run_space_overview("space")


def run_hyperspace_overview() -> None:
    service = CodeKBService.instance()
    member = {"space_id": "member", "docs": {"business_overview": "# Business"}}
    with (
        patch.object(service.hyperspace_overviews, "_member_overview_needs_generation") as needed,
        patch.object(service.hyperspace_overviews, "_load_member_overview", return_value=member),
    ):
        needed.return_value = False
        service._run_hyperspace_overview("hyperspace")


def reported_tokens(run: dict) -> tuple[int, int]:
    """The tokens of a recorded run that the provider reported, without the estimate."""
    estimated = run.get("estimated", {"input": 0, "output": 0})
    return tuple(run["totals"][side] - estimated[side] for side in ("input", "output"))


def test_an_exploration_that_breaks_off_keeps_its_finished_calls(stored):
    with model_whose_calls_are(tool_call(100, 10), tool_call(200, 20), breaking_off()):
        run_space_overview()

    record = stored["space"]["token_usage"]["space_overview"]
    assert record["generation_count"] == 1
    assert reported_tokens(record["last_generation"]) == (300, 30)
    assert record["last_generation"]["estimated"]["output"] > 0
    assert record["cumulative"]["totals"] == record["last_generation"]["totals"]


def test_a_run_killed_while_exploring_has_already_stored_its_finished_calls(stored):
    on_disk = []

    def killed_here():
        on_disk.append(copy.deepcopy(stored["space"]))
        return answer(1, 1)

    with model_whose_calls_are(tool_call(100, 10), killed_here, *[answer(1, 1)] * 4):
        run_space_overview()

    assert on_disk[0]["overview_status"] == "in_progress"
    last = on_disk[0]["token_usage"]["space_overview"]["last_generation"]
    assert reported_tokens(last) == (100, 10)


def test_a_run_killed_between_documents_has_already_stored_them(stored):
    on_disk = []

    def killed_here():
        on_disk.append(copy.deepcopy(stored["space"]))
        return answer(1, 1)

    with model_whose_calls_are(answer(100, 10), answer(200, 20), killed_here, *[answer(1, 1)] * 2):
        run_space_overview()

    last = on_disk[0]["token_usage"]["space_overview"]["last_generation"]
    assert reported_tokens(last) == (300, 30)
    assert last["documents"] == 1


def test_a_finished_run_counts_once_beside_earlier_runs(stored):
    earlier = {"cumulative": {"by_model": {MODEL_ID: {"input": 7, "output": 7}}}}
    stored["space"]["token_usage"] = {"space_overview": {**earlier, "generation_count": 1}}

    with model_whose_calls_are(tool_call(100, 10), *[answer(1, 1)] * 5):
        run_space_overview()

    record = stored["space"]["token_usage"]["space_overview"]
    assert record["generation_count"] == 2
    assert len(record["recent"]) == 1
    assert record["last_generation"]["trigger"] == "manual"
    assert "estimated" not in record["last_generation"]
    assert record["cumulative"]["totals"]["input"] == 7 + 105


def test_a_run_whose_documents_cannot_be_saved_keeps_its_usage(stored):
    CodeKBService.instance().kb_manager.s3_client.put_object.side_effect = RuntimeError("no S3")

    with model_whose_calls_are(answer(100, 10), *[answer(1, 1)] * 4):
        run_space_overview()

    assert stored["space"]["overview_status"] == "failed"
    record = stored["space"]["token_usage"]["space_overview"]
    assert record["generation_count"] == 1
    assert record["cumulative"]["totals"]["input"] == 104


def test_a_hyperspace_run_killed_or_failing_keeps_its_usage(stored):
    on_disk = []

    def killed_here():
        on_disk.append(copy.deepcopy(stored["hyperspace"]))
        return breaking_off()

    CodeKBService.instance().kb_manager.s3_client.put_object.side_effect = RuntimeError("no S3")
    with model_whose_calls_are(answer(100, 10), killed_here):
        run_hyperspace_overview()

    before_kill = on_disk[0]["token_usage"]["hyperspace_overview"]["last_generation"]
    assert reported_tokens(before_kill) == (100, 10)
    assert stored["hyperspace"]["overview_status"] == "failed"
    record = stored["hyperspace"]["token_usage"]["hyperspace_overview"]
    assert record["generation_count"] == 1
    assert reported_tokens(record["last_generation"]) == (100, 10)
    assert record["last_generation"]["estimated"]["output"] > 0
