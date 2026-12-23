"""Documents and API operations are described through the summarization model and indexed."""

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from src.analysis.orchestrator import AnalysisOrchestrator
from src.persistence.knowledge_base_manager import KnowledgeBaseManager
from src.service.codekb_service import CodeKBService
from src.vector.document_summarizer import described_components, summarize_documents
from src.vector.topdown_summarizer import TopDownSummarizer
from test.bedrock_fakes import CapturingBedrockClient, anthropic_body

ADR = "# Orders\n\nWe keep `orders` in one place.\n\n## Context\n\nMore.\n"


@pytest.fixture
def space(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "adr.md").write_text(ADR)
    context = AnalysisOrchestrator(KnowledgeBaseManager()).analyze_space(tmp_path, "doc-space")
    return context, tmp_path


def _summarizer(root: Path, client) -> TopDownSummarizer:
    summarizer = TopDownSummarizer(str(root), "doc-space", codekb_service=MagicMock())
    summarizer._bedrock_client = client
    return summarizer


def test_sections_are_described_with_the_guardrail_and_indexed(space):
    context, root = space
    client = CapturingBedrockClient(
        anthropic_body("About orders.", usage={"input_tokens": 3, "output_tokens": 2})
    )
    summarizer = _summarizer(root, client)
    index = MagicMock()
    seen = {}

    def invoke_model(**kwargs):
        seen.update(kwargs)
        return CapturingBedrockClient.invoke_model(client, **kwargs)

    client.invoke_model = invoke_model
    stats = {}
    with patch(
        "src.vector.topdown_summarizer.invoke_guard_kwargs",
        return_value={"guardrailIdentifier": "g1"},
    ):
        summarize_documents(summarizer, context.knowledge_base.components, root, index, stats)

    described = [call.args for call in index.call_args_list]
    assert [text for _, text in described] == ["About orders.", "About orders."]
    assert client.calls == 2
    assert seen["guardrailIdentifier"] == "g1"
    assert "More." in client.sent_message_content()
    assert stats["documents_described"] == 2 and stats["documents_failed"] == 0
    assert stats["token_usage"]["totals"]["total"] == 10
    assert set(summarizer._indexed_cache) == {component_id for component_id, _ in described}


def test_a_failed_description_is_counted_and_does_not_fail_the_run(space):
    context, root = space
    client = MagicMock()
    client.invoke_model.side_effect = OSError("down")
    stats = {}

    summarize_documents(
        _summarizer(root, client), context.knowledge_base.components, root, MagicMock(), stats
    )

    assert (stats["documents_described"], stats["documents_failed"]) == (0, 2)


def test_summarize_off_makes_no_model_call(space):
    context, root = space
    with patch("src.vector.document_summarizer.get_config", return_value=False):
        assert described_components(context.knowledge_base.components) == []


def test_creation_summarization_indexes_document_descriptions(space):
    context, root = space
    service = CodeKBService.instance()
    with (
        patch.object(service, "_update_pipeline_status"),
        patch.object(
            TopDownSummarizer, "_call_bedrock", return_value=("About orders.", "end_turn")
        ),
        patch("src.vector.s3_vectors_client.S3VectorsClient.insert_document") as insert,
    ):
        stats = service.analysis_pipeline._run_summarization("doc-space", root, context)

    assert stats["documents_described"] == 2
    assert {call.kwargs["metadata"]["type"] for call in insert.call_args_list} == {"document"}
