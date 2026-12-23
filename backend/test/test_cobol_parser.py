"""COBOL programs, sections and paragraphs as components, and PERFORM as edges."""

from pathlib import Path

import pytest

from src.analysis.code_analyzer import CodeAnalyzer
from src.catalog.component_catalog import ComponentCatalog
from src.core.models import ComponentType
from src.flow.flow_analyzer import FlowAnalyzer
from test.cobol_support import require_cobol_grammar

FIXTURES = Path(__file__).parent / "fixtures"
PROGRAM = "       IDENTIFICATION DIVISION.\n       PROGRAM-ID. {name}.\n"


@pytest.fixture(autouse=True)
def cobol_language() -> None:
    require_cobol_grammar()


def _short(component_id: str) -> str:
    return component_id.split(">.", 1)[1]


def _analyze(root: Path):
    catalog = ComponentCatalog()
    knowledge_base = CodeAnalyzer(catalog, exclude_patterns=[]).analyze_directory(root, "space")
    graph = FlowAnalyzer(catalog).build_call_graph(knowledge_base.components)
    components = {_short(c.id): c for c in knowledge_base.components}
    edges = {
        (_short(caller), _short(callee)) for caller, callees in graph.items() for callee in callees
    }
    return components, edges, knowledge_base


def _fixture(tmp_path: Path, name: str):
    (tmp_path / name).write_bytes((FIXTURES / name).read_bytes())
    return _analyze(tmp_path)


def _source(tmp_path: Path, text: str, name: str = "a.cbl"):
    (tmp_path / name).write_text(text)
    return _analyze(tmp_path)


def _parse_failures(knowledge_base) -> list[str]:
    reports = knowledge_base.analysis_metadata["parse_failure_reports"]
    return [report["file_path"] for report in reports]


def test_program_and_paragraphs_are_components(tmp_path):
    components = _fixture(tmp_path, "parser_test_cobol_fixed.cbl")[0]

    assert set(components) == {
        "PAYROLL",
        "PAYROLL.MAIN-SECTION",
        "PAYROLL.MAIN-PARA",
        "PAYROLL.INIT-PARA",
        "PAYROLL.INIT-EXIT",
        "PAYROLL.CALC-PARA",
    }
    assert {c.type for c in components.values()} == {ComponentType.FUNCTION}
    assert {c.language for c in components.values()} == {"cobol"}
    program = components["PAYROLL"]
    assert program.attributes.decorators == ["program"]
    assert (program.line_number, program.end_line_number) == (1, 7)
    paragraph = components["PAYROLL.INIT-PARA"]
    assert (paragraph.line_number, paragraph.end_line_number) == (16, 17)
    assert components["PAYROLL.CALC-PARA"].end_line_number == 21


def test_section_parents_paragraph(tmp_path):
    components = _fixture(tmp_path, "parser_test_cobol_fixed.cbl")[0]

    section = components["PAYROLL.MAIN-SECTION"]
    assert section.attributes.decorators == ["section"]
    assert section.parent_component == components["PAYROLL"].id
    assert components["PAYROLL.MAIN-PARA"].parent_component == section.id


def test_perform_thru_edges(tmp_path):
    edges = _fixture(tmp_path, "parser_test_cobol_fixed.cbl")[1]

    assert edges == {
        ("PAYROLL", "PAYROLL.INIT-PARA"),
        ("PAYROLL.MAIN-PARA", "PAYROLL.INIT-PARA"),
        ("PAYROLL.MAIN-PARA", "PAYROLL.INIT-EXIT"),
        ("PAYROLL.MAIN-PARA", "PAYROLL.CALC-PARA"),
    }


def test_a_nested_program_has_its_own_paragraphs_and_a_call_has_no_edge(tmp_path):
    components, edges, _ = _fixture(tmp_path, "parser_test_cobol_calls.cob")

    assert components["INNER"].parent_component == components["OUTER"].id
    assert components["OUTER"].parent_component is None
    assert edges == {
        ("OUTER.MAIN-PARA", "OUTER.STEP-PARA"),
        ("INNER.MAIN-PARA", "INNER.STEP-PARA"),
    }


def test_programs_in_sequence_are_not_nested(tmp_path):
    body = "       PROCEDURE DIVISION.\n       P1.\n           GOBACK.\n"
    text = "".join(
        PROGRAM.format(name=name) + body + f"       END PROGRAM {name}.\n"
        for name in ("ONE", "TWO")
    )

    components = _source(tmp_path, text)[0]

    assert components["TWO"].parent_component is None


def test_perform_never_leaves_its_program(tmp_path):
    first = (
        PROGRAM.format(name="ONE")
        + "       PROCEDURE DIVISION.\n       P1.\n           PERFORM ELSEWHERE.\n"
        + "       END PROGRAM ONE.\n"
    )
    second = (
        PROGRAM.format(name="TWO")
        + "       PROCEDURE DIVISION.\n       ELSEWHERE.\n           GOBACK.\n"
        + "       END PROGRAM TWO.\n"
    )

    assert _source(tmp_path, first + second)[1] == set()


def test_parse_error_reported_and_run_continues(tmp_path):
    (tmp_path / "good.cbl").write_bytes((FIXTURES / "parser_test_cobol_fixed.cbl").read_bytes())
    (tmp_path / "free.cbl").write_text(
        "IDENTIFICATION DIVISION.\nPROGRAM-ID. FREE.\nPROCEDURE DIVISION.\nA.\n    GOBACK.\n"
    )

    components, _, knowledge_base = _analyze(tmp_path)

    assert "PAYROLL" in components and "FREE" not in components
    assert _parse_failures(knowledge_base) == ["free.cbl"]


def test_a_program_without_a_procedure_division_is_reported(tmp_path):
    components, _, knowledge_base = _source(tmp_path, PROGRAM.format(name="NOPROC"))

    assert set(components) == {"NOPROC"}
    assert _parse_failures(knowledge_base) == ["a.cbl"]


def test_cpy_with_program_header_is_a_program(tmp_path):
    text = PROGRAM.format(name="SHARED") + "       PROCEDURE DIVISION.\n           GOBACK.\n"

    assert set(_source(tmp_path, text, "shared.cpy")[0]) == {"SHARED"}
