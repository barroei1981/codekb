"""The components and references of the COBOL fixtures, pinned to a golden file."""

from pathlib import Path

from src.analysis.code_analyzer import CodeAnalyzer
from src.catalog.component_catalog import ComponentCatalog
from src.flow.flow_analyzer import FlowAnalyzer
from test.characterization import assert_matches_golden
from test.cobol_support import require_cobol_grammar

FIXTURES = Path(__file__).parent / "fixtures"
COBOL_FIXTURES = ("parser_test_cobol_fixed.cbl", "parser_test_cobol_calls.cob")


def test_cobol_components_and_references_match_their_golden(tmp_path):
    require_cobol_grammar()
    for name in COBOL_FIXTURES:
        (tmp_path / name).write_bytes((FIXTURES / name).read_bytes())
    catalog = ComponentCatalog()
    knowledge_base = CodeAnalyzer(catalog, exclude_patterns=[]).analyze_directory(tmp_path, "space")
    graph = FlowAnalyzer(catalog).build_call_graph(knowledge_base.components)

    def short(component_id):
        return component_id.split(">.", 1)[1] if component_id else None

    components = [
        {
            "id": short(component.id),
            "file": component.file_path.name,
            "type": component.type.value,
            "lines": [component.line_number, component.end_line_number],
            "parent": short(component.parent_component),
            "signature": component.attributes.signature,
            "decorators": component.attributes.decorators,
        }
        for component in knowledge_base.components
    ]
    references = {
        short(caller): sorted(short(callee) for callee in callees)
        for caller, callees in graph.items()
        if callees
    }

    assert_matches_golden(
        ".", "cobol_components", {"components": components, "references": references}
    )


def test_copybook_components_match_their_golden(tmp_path):
    require_cobol_grammar()
    for fixture in (FIXTURES / "cobol").iterdir():
        if fixture.is_file():
            (tmp_path / fixture.name).write_bytes(fixture.read_bytes())
    knowledge_base = CodeAnalyzer(ComponentCatalog(), exclude_patterns=[]).analyze_directory(
        tmp_path, "space"
    )

    components = [
        {
            "id": component.id.split(">.", 1)[1],
            "file": component.file_path.name,
            "type": component.type.value,
            "lines": [component.line_number, component.end_line_number],
            "decorators": component.attributes.decorators,
            "signature": component.attributes.signature,
        }
        for component in knowledge_base.components
    ]
    components.sort(key=lambda entry: (entry["file"], entry["lines"][0], entry["id"]))
    assert_matches_golden(".", "cobol_copybook_components", {"components": components})
