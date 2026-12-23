"""Every view of the call graph says its links are inferred and marks the ones on a shared name."""

import asyncio
import json
from pathlib import Path

import pytest

from src.agent import codekb_agent
from src.agent.prompts import CHAT_PROMPT, IMPACT_ANALYSIS_PROMPT
from src.analysis.orchestrator import AnalysisOrchestrator
from src.mcp import server
from src.mcp.tools import flow_tools
from src.persistence.knowledge_base_manager import KnowledgeBaseManager
from src.service.codekb_service import CodeKBService
from src.service.source_provider import SourceCodeProvider

SPACE = "labelled-space"
NOTE = "inferred from names in the source"
FILES = {
    "pricing.py": (
        "def compute_total(order):\n    return order\n\n\n"
        "def price_order(order):\n    return compute_total(order)\n\n\n"
        "def checkout(order):\n    return price_order(order)\n"
    ),
    # A second `compute_total`, so a link to either rests on a shared name.
    "refunds.py": "def compute_total(order):\n    return -order\n",
}


@pytest.fixture
def service(tmp_path: Path, monkeypatch) -> CodeKBService:
    monkeypatch.setattr(flow_tools, "gate_space_read", lambda ctx, space_id: None)
    monkeypatch.setattr(SourceCodeProvider, "source_root", lambda self, space_id: tmp_path)
    for name, text in FILES.items():
        (tmp_path / name).write_text(text)
    AnalysisOrchestrator(KnowledgeBaseManager()).analyze_space(tmp_path, SPACE)
    return CodeKBService.instance()


def _id(service: CodeKBService, label: str) -> str:
    (component,) = [
        c["id"] for c in service.list_components(SPACE) if c["id"].endswith(f">.{label}")
        and "pricing" in c["id"]
    ]
    return component


def _short(component_id: str) -> str:
    return component_id.split(">.", 1)[1]


def test_a_flow_is_labelled_and_marks_the_step_on_a_shared_name(service):
    flow = service.trace_flow(SPACE, _id(service, "checkout"))

    assert flow["link_basis"] == "inferred_from_source_names"
    marks = {_short(step["component"]): step["name_ambiguous"] for step in flow["flow_steps"]}
    assert marks == {"price_order": False, "compute_total": True}


def test_dependencies_are_labelled_along_the_way_to_each_shared_name(service):
    deps = service.show_dependencies(SPACE, _id(service, "checkout"))

    assert deps["link_basis"] == "inferred_from_source_names"
    assert deps["name_ambiguous"] is False
    assert [_short(i) for i in deps["ambiguous_dependencies"]] == ["compute_total"]
    assert service.show_dependencies(SPACE, _id(service, "compute_total"))["name_ambiguous"]


def test_a_call_graph_with_source_is_labelled(service):
    graph = service.get_call_graph_with_source(SPACE, _id(service, "price_order"), 3)

    assert graph["link_basis"] == "inferred_from_source_names"
    assert graph["name_ambiguous"] is False
    assert [child["name_ambiguous"] for child in graph["calls"]] == [True]


@pytest.mark.parametrize("raw_output", [False, True], ids=["text", "raw"])
def test_mcp_flow_tools_say_the_links_are_inferred(service, raw_output):
    caller = f"{SPACE}::{_id(service, 'price_order').split('::', 1)[1]}"
    outputs = [
        asyncio.run(tool(caller, raw_output=raw_output))
        for tool in (flow_tools.trace_flow, flow_tools.show_dependencies)
    ]
    outputs.append(
        asyncio.run(flow_tools.get_call_graph_with_source(caller, raw_output=raw_output))
    )

    for output in outputs[:2] if raw_output else []:
        assert json.loads(output)["link_basis"]
    for output in outputs if not raw_output else outputs[2:]:
        assert NOTE in output
        assert "shared name" in output


def test_a_callers_view_warns_that_a_shared_name_may_hide_callers(service):
    component = f"{SPACE}::{_id(service, 'compute_total').split('::', 1)[1]}"

    text = asyncio.run(flow_tools.show_dependencies(component))

    assert "[shared name: callers may be missing or wrong]" in text


def test_agent_tools_carry_the_labels_and_both_prompts_explain_them(service, monkeypatch):
    monkeypatch.setattr(codekb_agent, "_sids", lambda: [SPACE])
    monkeypatch.setattr(codekb_agent, "_codekb_service", service)

    output = codekb_agent.show_dependencies(component=_id(service, "checkout"))

    assert "link_basis" in output and "ambiguous_dependencies" in output
    for prompt in (CHAT_PROMPT, IMPACT_ANALYSIS_PROMPT):
        assert NOTE in prompt and "name_ambiguous" in prompt


def test_server_instructions_send_impact_questions_to_the_impact_tool():
    instructions = server.SERVER_INSTRUCTIONS

    assert "For impact analysis, call `impact_of_change`" in instructions
    assert NOTE in instructions
