"""Swift sources: types, protocols, methods, extensions and call edges."""

from pathlib import Path

from src.analysis.code_analyzer import CodeAnalyzer
from src.catalog.component_catalog import ComponentCatalog
from src.core.models import ComponentType, Visibility
from src.flow.flow_analyzer import FlowAnalyzer

FIXTURE = Path(__file__).parent / "fixtures" / "parser_test_swift.swift"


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


def test_types_protocols_methods(tmp_path):
    components = _analyze(tmp_path)[0]
    assert components["Greeter"].type == ComponentType.INTERFACE
    assert components["Greeter.greet"].attributes.is_abstract
    assert components["Point"].attributes.decorators == ["struct"]
    assert components["Color"].type == ComponentType.ENUM
    assert components["Service"].type == ComponentType.CLASS
    assert components["Service.greet"].type == ComponentType.METHOD
    assert components["Service.greet"].language == "swift"
    assert components["Service.format"].attributes.visibility == Visibility.PRIVATE
    assert components["Service.make"].attributes.is_static
    assert components["topLevel"].type == ComponentType.FUNCTION
    parameters = components["topLevel"].attributes.parameters
    assert [(p.name, p.type_hint, p.required) for p in parameters] == [("value", "Int", False)]


def test_extension_members_join_type(tmp_path):
    components, edges = _analyze(tmp_path)
    # The extension of a type declared in the same file adds members, not a second class.
    assert components["Service"].line_number < components["Service.farewell"].line_number
    assert components["Service"].attributes.decorators == []
    assert components["Service.farewell"].parent_component.endswith(".Service")
    assert ("Service.farewell", "Service.greet") in edges


def test_extension_of_an_outside_type_is_listed(tmp_path):
    (tmp_path / "a.swift").write_text("extension String {\n    func shout() {\n    }\n}\n")
    knowledge_base = CodeAnalyzer(ComponentCatalog(), exclude_patterns=[]).analyze_directory(
        tmp_path, "space"
    )
    components = {c.id.split(">.", 1)[1]: c for c in knowledge_base.components}
    assert components["String"].attributes.decorators == ["extension"]
    assert "String.shout" in components


def test_call_edges_between_methods(tmp_path):
    edges = _analyze(tmp_path)[1]
    assert {
        ("Service.greet", "Printer.output"),
        ("Service.greet", "Service.format"),
        ("Service.greet", "Registry.lookup"),
        ("Service.greet", "Printer"),
    } <= edges


def test_init_is_constructor(tmp_path):
    components = _analyze(tmp_path)[0]
    assert components["Service.init"].type == ComponentType.CONSTRUCTOR
