"""Groovy classes and Gradle scripts: components, ids and call edges."""

from pathlib import Path

from src.analysis.code_analyzer import CodeAnalyzer
from src.catalog.component_catalog import ComponentCatalog
from src.core.models import ComponentType, Visibility
from src.flow.flow_analyzer import FlowAnalyzer

FIXTURES = Path(__file__).parent / "fixtures"


def _analyze(tmp_path: Path, fixture: str):
    (tmp_path / fixture).write_text((FIXTURES / fixture).read_text())
    catalog = ComponentCatalog()
    knowledge_base = CodeAnalyzer(catalog, exclude_patterns=[]).analyze_directory(tmp_path, "space")
    edges = FlowAnalyzer(catalog).build_call_graph(knowledge_base.components)
    components = {c.id.split(">.", 1)[1]: c for c in knowledge_base.components}
    short_edges = {
        (caller.split(">.", 1)[1], callee.split(">.", 1)[1])
        for caller, callees in edges.items()
        for callee in callees
    }
    return components, short_edges, knowledge_base


def test_classes_and_methods(tmp_path):
    components, edges, _ = _analyze(tmp_path, "parser_test_groovy.groovy")
    assert components["Greeter"].type == ComponentType.INTERFACE
    assert components["Color"].type == ComponentType.ENUM
    assert components["Service"].type == ComponentType.CLASS
    assert components["Service.Service"].type == ComponentType.CONSTRUCTOR
    greet = components["Service.greet"]
    assert greet.type == ComponentType.METHOD
    assert greet.language == "groovy"
    assert [(p.name, p.type_hint) for p in greet.attributes.parameters] == [("name", "String")]
    # An untyped parameter keeps its name although the grammar reports it as an error.
    assert [p.name for p in components["Service.format"].attributes.parameters] == ["name"]
    assert components["Service.format"].attributes.visibility == Visibility.PRIVATE
    assert components["Service.main"].attributes.is_static
    assert components["helper"].type == ComponentType.FUNCTION
    assert {
        ("Service.greet", "Printer"),
        ("Service.greet", "Printer.print"),
        ("Service.greet", "Service.format"),
        ("Service.greet", "Registry.lookup"),
        ("Service.main", "Service"),
        ("Service.main", "Service.greet"),
    } <= edges


def test_script_component_calls_only_its_own_statements(tmp_path):
    components, edges, _ = _analyze(tmp_path, "parser_test_groovy.groovy")
    assert components["<script>"].type == ComponentType.FUNCTION
    assert {callee for caller, callee in edges if caller == "<script>"} == {"helper"}


def test_gradle_script_component_and_calls(tmp_path):
    components, edges, knowledge_base = _analyze(tmp_path, "parser_test_gradle.gradle")
    script = components["<script>"]
    assert (script.line_number, script.end_line_number) == (
        1,
        (FIXTURES / "parser_test_gradle.gradle").read_text().count("\n") + 1,
    )
    assert ("<script>", "configureTask") in edges
    assert knowledge_base.analysis_metadata["languages_detected"] == ["groovy"]


def test_parse_error_reported(tmp_path):
    (tmp_path / "broken.groovy").write_text("class Broken {\n  def f( = \n")
    (tmp_path / "valid.py").write_text("def g():\n    return 1\n")
    knowledge_base = CodeAnalyzer(ComponentCatalog(), exclude_patterns=[]).analyze_directory(
        tmp_path, "space"
    )
    assert any(c.name.endswith(".g") for c in knowledge_base.components)
    reported = knowledge_base.analysis_metadata["parse_failure_reports"]
    assert [report["file_path"] for report in reported] == ["broken.groovy"]
