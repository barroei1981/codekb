"""Scala sources: components, ids, call edges and per-file failure isolation."""

from pathlib import Path

from src.analysis.code_analyzer import CodeAnalyzer
from src.catalog.component_catalog import ComponentCatalog
from src.core.models import ComponentType, Visibility
from src.flow.flow_analyzer import FlowAnalyzer

FIXTURE = Path(__file__).parent / "fixtures" / "parser_test_scala.scala"


def _analyze(root: Path):
    catalog = ComponentCatalog()
    knowledge_base = CodeAnalyzer(catalog, exclude_patterns=[]).analyze_directory(root, "space")
    edges = FlowAnalyzer(catalog).build_call_graph(knowledge_base.components)
    return knowledge_base, edges


def _by_name(components) -> dict:
    """Components keyed by their id without the space and file prefixes."""
    return {component.id.split(">.", 1)[1]: component for component in components}


def _short_edges(edges) -> set:
    return {
        (caller.split(">.", 1)[1], callee.split(">.", 1)[1])
        for caller, callees in edges.items()
        for callee in callees
    }


def _fixture_tree(tmp_path: Path) -> Path:
    (tmp_path / FIXTURE.name).write_text(FIXTURE.read_text())
    return tmp_path


def test_class_trait_and_call(tmp_path):
    (tmp_path / "a.scala").write_text(
        "trait T {\n  def t(): Unit\n}\n\nclass A {\n  def f(): Unit = {\n    g()\n  }\n\n"
        "  def g(): Unit = ()\n}\n"
    )
    knowledge_base, edges = _analyze(tmp_path)
    components = _by_name(knowledge_base.components)
    assert components["A"].type == ComponentType.CLASS
    assert components["T"].type == ComponentType.INTERFACE
    assert components["T.t"].attributes.is_abstract
    assert _short_edges(edges) == {("A.f", "A.g")}


def test_object_methods(tmp_path):
    components = _by_name(_analyze(_fixture_tree(tmp_path))[0].components)
    assert components["Registry"].attributes.decorators == ["object"]
    lookup = components["Registry.lookup"]
    assert lookup.type == ComponentType.METHOD
    assert [(p.name, p.type_hint, p.required) for p in lookup.attributes.parameters] == [
        ("key", "String", True),
        ("fallback", "Int", False),
    ]
    assert components["Registry.helper"].attributes.visibility == Visibility.PRIVATE
    assert components["Service.format"].attributes.visibility == Visibility.PROTECTED
    assert components["Color"].type == ComponentType.ENUM
    assert components["topLevel"].type == ComponentType.FUNCTION
    assert components["topLevel"].language == "scala"


def test_calls_resolve_through_objects_values_and_this(tmp_path):
    edges = _short_edges(_analyze(_fixture_tree(tmp_path))[1])
    assert {
        ("Registry.lookup", "Registry.helper"),
        ("Service.greet", "Printer"),
        ("Service.greet", "Printer.print"),
        ("Service.greet", "Registry.lookup"),
        ("Service.greet", "Service.format"),
    } <= edges


def test_parse_error_reported_other_files_analysed(tmp_path):
    (tmp_path / "broken.scala").write_text("class Broken {\n  def f( = \n")
    (tmp_path / "valid.py").write_text("def g():\n    return 1\n")
    knowledge_base, _ = _analyze(tmp_path)
    assert "g" in _by_name(knowledge_base.components)
    reported = knowledge_base.analysis_metadata["parse_failure_reports"]
    assert [report["file_path"] for report in reported] == ["broken.scala"]
