"""JCL steps to programs and procedures, COBOL CALL edges and the dependencies view (FR-41)."""

import asyncio
import json
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

import src.api.auth as auth_mod
from src.analysis.orchestrator import AnalysisOrchestrator
from src.api.gates import gate_read
from src.api.routes import query
from src.mcp.tools import flow_tools
from src.persistence.knowledge_base_manager import KnowledgeBaseManager
from src.service.codekb_service import CodeKBService
from test.cobol_support import require_cobol_grammar

JCL_FIXTURES = Path(__file__).parent / "fixtures" / "jcl"


@pytest.fixture(autouse=True)
def cobol_grammar():
    require_cobol_grammar()


def _program(name: str, *statements: str) -> str:
    lines = ["IDENTIFICATION DIVISION.", f"PROGRAM-ID. {name}.", "PROCEDURE DIVISION."]
    lines += ["MAIN-PARA.", *(f"    {statement}" for statement in statements), "    GOBACK."]
    return "".join(f"       {line}\n" for line in lines)


@pytest.fixture
def estate(tmp_path) -> Path:
    root = tmp_path / "estate"
    files = {
        "jcl/PAYJOB.jcl": (JCL_FIXTURES / "PAYJOB.jcl").read_text(),
        "proc/SORTPROC.proc": (JCL_FIXTURES / "SORTPROC.proc").read_text(),
        "jcl/INCLGRP.jcl": (JCL_FIXTURES / "INCLGRP.jcl").read_text(),
        "jcl/INSTREAM.jcl": (JCL_FIXTURES / "INSTREAM.jcl").read_text(),
        "proc/COMMDDS.jcl": "//SYSOUT   DD SYSOUT=*\n",
        "proc/LOADP.proc": "//LOADP    PROC\n//OTHER    EXEC PGM=PAYCALC\n",
        "cbl/PAYCALC.cbl": _program("PAYCALC", "CALL 'PAYTAX' USING WS-PAY.", "CALL WS-NAME."),
        "cbl/PAYTAX.cbl": _program("PAYTAX", "CALL 'ABSENT'.", "CALL 'TWICE'."),
        "cbl/SORT.cbl": _program("SORT"),
        "a/TWICE.cbl": _program("TWICE"),
        "b/TWICE.cbl": _program("TWICE"),
    }
    for relative, text in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def _analyze(root: Path, space_id: str):
    return AnalysisOrchestrator(KnowledgeBaseManager()).analyze_space(root, space_id)


def _name(component_id: str) -> str:
    return component_id.split(">.", 1)[1]


def _ids(context) -> dict[str, str]:
    return {_name(c.id): c.id for c in context.knowledge_base.components}


def _edges(context, source: str) -> list[str]:
    graph = context.knowledge_base.call_graph
    return [_name(edge[0]) for edge in graph.get(_ids(context)[source], [])]


def _records(context, source: str) -> list[tuple]:
    return [
        (record["kind"], record["target_name"], record["status"])
        for record in context.knowledge_base.analysis_metadata["member_references"]
        if _name(record["source_id"]) == source
    ]


def test_step_links_to_paycalc_and_program_shows_step(estate):
    context = _analyze(estate, "link-space")
    ids = _ids(context)

    assert _edges(context, "PAYJOB.CALC") == ["PAYCALC"]
    assert ids["PAYJOB.CALC"] in context.flow_analyzer._reverse_call_graph[ids["PAYCALC"]]


def test_iebgener_unresolved_counted_no_error(estate):
    context = _analyze(estate, "utility-space")

    assert _records(context, "PAYJOB.STEP#3") == [("exec_pgm", "IEBGENER", "unresolved")]
    assert context.statistics["member_references"]["exec_pgm"]["unresolved"] >= 1
    assert context.knowledge_base.analysis_metadata["analysis_errors"] == []


def test_job_step_proc_procstep_program_chain(estate):
    context = _analyze(estate, "chain-space")
    components = {_name(c.id): c for c in context.knowledge_base.components}

    assert components["PAYJOB.SORT"].parent_component == components["PAYJOB"].id
    assert _edges(context, "PAYJOB.SORT") == ["SORTPROC"]
    assert components["SORTPROC.SORTSTEP"].parent_component == components["SORTPROC"].id
    assert _edges(context, "SORTPROC.SORTSTEP") == ["SORT"]


def test_instream_procedure_preferred_over_cataloged(estate):
    context = _analyze(estate, "instream-space")

    assert _edges(context, "NIGHTLY.RUNLOAD") == ["NIGHTLY.LOADP"]


def test_step_named_like_its_instream_procedure(estate):
    (estate / "jcl" / "SAME.jcl").write_text(
        "//SAME     JOB\n//LOADP    PROC\n//LOAD     EXEC PGM=PAYCALC\n//         PEND\n"
        "//LOADP    EXEC LOADP\n"
    )

    context = _analyze(estate, "same-name-space")
    components = context.knowledge_base.components
    (step,) = [
        c for c in components
        if c.file_path.stem == "SAME" and "jcl_step" in c.attributes.decorators
        and c.get_simple_name() == "LOADP"
    ]
    (procedure,) = [
        c for c in components
        if c.file_path.stem == "SAME" and "jcl_proc" in c.attributes.decorators
    ]
    (inner,) = [c for c in components if c.parent_component == procedure.id]

    assert procedure.get_simple_name() == "LOADP"
    assert inner.get_simple_name() == "LOAD"
    assert [edge[0] for edge in context.knowledge_base.call_graph[step.id]] == [procedure.id]


_CFN_TEMPLATE = (
    "AWSTemplateFormatVersion: '2010-09-09'\n"
    "Resources:\n"
    "  Bucket:\n"
    "    Type: AWS::S3::Bucket\n"
)


@pytest.mark.parametrize(
    "called, member, text",
    [
        ("PAYJOB", "PAYJOB.jcl", "//PAYJOB   JOB\n"),
        ("CALC", "PAYJOB.jcl", "//PAYJOB   JOB\n//CALC     EXEC PGM=X\n"),
        ("totals", "totals.sql", "CREATE VIEW totals AS SELECT 1;\n"),
        ("PAYTAX", "PAYTAX.cbl", _program("PAYTAX")),
        ("Bucket", "stack.yaml", _CFN_TEMPLATE),
    ],
    ids=["jcl_job", "jcl_step", "sql", "cobol", "cloudformation"],
)
def test_a_call_in_another_language_never_binds_by_name(tmp_path, called, member, text):
    (tmp_path / member).write_text(text)
    (tmp_path / "caller.py").write_text(f"def main():\n    {called}()\n")

    context = _analyze(tmp_path, f"foreign-{called}-space")

    assert called in [c.get_simple_name() for c in context.knowledge_base.components]
    assert _edges(context, "main") == []


def test_two_paycalc_ambiguous_both_candidates(estate):
    (estate / "old").mkdir()
    (estate / "old" / "PAYCALC.cbl").write_text(_program("PAYCALC"))

    context = _analyze(estate, "twice-space")
    (record,) = [
        record
        for record in context.knowledge_base.analysis_metadata["member_references"]
        if record["source_id"] == _ids(context)["PAYJOB.CALC"]
    ]

    assert record["status"] == "ambiguous"
    assert len(record["target_ids"]) == 2
    assert _edges(context, "PAYJOB.CALC") == []


def test_include_relation(estate):
    context = _analyze(estate, "include-space")

    assert _edges(context, "INCLGRP") == ["COMMDDS"]


def test_cobol_call_edge_single_candidate(estate):
    context = _analyze(estate, "call-space")

    assert _edges(context, "PAYCALC.MAIN-PARA") == ["PAYTAX"]


def test_cobol_call_ambiguous_or_absent_no_edge_and_no_record(estate):
    context = _analyze(estate, "ambiguous-call-space")

    assert _edges(context, "PAYTAX.MAIN-PARA") == []
    assert _records(context, "PAYTAX.MAIN-PARA") == []


@pytest.fixture
def served(estate):
    """The estate analysed and served by the service, with its space id."""
    service = CodeKBService.instance()
    context = _analyze(estate, "served-space")
    with patch.object(service, "_load_context", return_value=context):
        yield service, context


def test_deps_includes_member_references_and_display_names(served):
    _, context = served
    ids = _ids(context)
    app = FastAPI()
    app.include_router(query.router, prefix="/api/spaces")
    app.dependency_overrides[gate_read] = lambda: None

    with patch.object(auth_mod, "_REQUIRE_AUTH", False), TestClient(app) as client:
        body = client.get(f"/api/spaces/served-space/components/{ids['PAYJOB.CALC']}/deps").json()

    (record,) = body["member_references"]
    assert (record["kind"], record["status"], record["target_ids"]) == (
        "exec_pgm",
        "resolved",
        [ids["PAYCALC"]],
    )
    assert ids["PAYCALC"] in body["display_names"]
    assert ids["PAYCALC"] in body["direct_dependencies"]


def test_deps_of_a_component_without_references_has_an_empty_list(served):
    service, context = served

    deps = service.show_dependencies("served-space", _ids(context)["SORT"])

    assert deps["member_references"] == []


def test_show_dependencies_prints_member_references_wrapped(served):
    _, context = served
    component = _ids(context)["PAYJOB.STEP#3"]

    with patch.object(flow_tools, "gate_space_read"):
        text = asyncio.run(flow_tools.show_dependencies(component))
        raw = json.loads(asyncio.run(flow_tools.show_dependencies(component, raw_output=True)))

    block = text.split("Member references:")[1]
    assert "UNTRUSTED" in block.split("IEBGENER")[0]
    assert "IEBGENER" in raw["member_references"][0]["target_name"]
    assert "UNTRUSTED" in raw["member_references"][0]["target_name"]
