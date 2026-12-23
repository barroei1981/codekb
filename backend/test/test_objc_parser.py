"""Objective-C sources: classes, selector methods, protocols and message edges."""

from pathlib import Path

from src.analysis.code_analyzer import CodeAnalyzer
from src.catalog.component_catalog import ComponentCatalog
from src.core.file_utils import FileScanner
from src.core.models import ComponentType
from src.flow.flow_analyzer import FlowAnalyzer

FIXTURE = Path(__file__).parent / "fixtures" / "parser_test_objc.m"


def _analyze(tmp_path: Path):
    (tmp_path / FIXTURE.name).write_bytes(FIXTURE.read_bytes())
    catalog = ComponentCatalog()
    knowledge_base = CodeAnalyzer(catalog, exclude_patterns=[]).analyze_directory(tmp_path, "space")
    edges = FlowAnalyzer(catalog).build_call_graph(knowledge_base.components)
    components = {c.id.split(">.", 1)[1]: c for c in knowledge_base.components}
    short_edges = {
        (caller.split(">.", 1)[1], callee.split(">.", 1)[1])
        for caller, callees in edges.items()
        for callee in callees
    }
    return components, short_edges


def test_class_and_selector_methods(tmp_path):
    components = _analyze(tmp_path)[0]
    assert components["A"].type == ComponentType.CLASS
    assert components["Greeter"].type == ComponentType.INTERFACE
    assert components["Greeter.greet:"].attributes.is_abstract
    for selector in ("f", "g:", "initWithName:age:", "make", "greet:"):
        assert components[f"A.{selector}"].type == ComponentType.METHOD
        assert not components[f"A.{selector}"].attributes.is_abstract
    assert components["A.declaredOnly"].attributes.is_abstract
    assert components["A.make"].attributes.is_static
    assert [p.name for p in components["A.initWithName:age:"].attributes.parameters] == [
        "name",
        "age",
    ]
    assert components["helper"].type == ComponentType.FUNCTION
    # The implementation, not the interface, is the class's source.
    assert components["A"].line_number < components["A.f"].line_number


def test_message_send_edge(tmp_path):
    edges = _analyze(tmp_path)[1]
    assert {
        ("A.f", "A.g:"),
        ("A.f", "Printer.output:times:"),
        ("A.make", "A.initWithName:age:"),
    } <= edges


def test_c_function_call_edge(tmp_path):
    assert ("A.f", "helper") in _analyze(tmp_path)[1]


def test_mm_file_reported_skipped(tmp_path):
    (tmp_path / "a.mm").write_text("@implementation B\n@end\n")
    scanner = FileScanner(exclude_patterns=[])
    assert scanner.scan_directory(tmp_path) == []
    assert scanner.skipped_files == {"objective-cpp": 1}
