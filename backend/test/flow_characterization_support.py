"""Shared parts of the flow analyzer characterization: fixtures per language and the golden shape.

Not named ``test_*``, so pytest does not collect it. A language is parsed from the existing
``parser_test_*`` fixtures through ``CodeAnalyzer`` (which parses with the registered parsers), then
``FlowAnalyzer`` builds the call graph over the resulting catalog, the way the indexing pipeline does.
Nothing in ``src.flow.flow_analyzer`` is patched, so the golden survives the planned split of that module.

Everything that comes from a set or from a dict whose order depends on the process is sorted here.
Component ids embed a hash of the repository-relative path, never an absolute path, so the goldens do
not depend on where the fixtures are copied to.
"""

import inspect
from pathlib import Path
from typing import Any

from src.analysis.code_analyzer import CodeAnalyzer
from src.catalog.component_catalog import ComponentCatalog
from src.flow import flow_analyzer as flow_analyzer_module
from src.flow.flow_analyzer import FlowAnalyzer
from test.characterization import build_fixture_repo
from test.cobol_support import require_cobol_grammar

SPACE_ID = "flow-characterization"
TRACED_ENTRY_POINTS = 3

LANGUAGE_FIXTURES: dict[str, tuple[str, ...]] = {
    "c": ("parser_test_c.c",),
    "cloudformation": ("parser_test_cloudformation.yaml", "parser_test_cloudformation.json"),
    "cobol": ("parser_test_cobol_fixed.cbl", "parser_test_cobol_calls.cob"),
    "cpp": ("parser_test_cpp.cpp",),
    "csharp": ("parser_test_csharp.cs",),
    "dart": (
        "parser_test_dart.dart",
        "parser_test_dart_declaring_constructors.dart",
        "parser_test_dart_directives.dart",
        "parser_test_dart_grammar_upgrade.dart",
        "parser_test_dart_unparseable.dart",
    ),
    "go": ("parser_test_go.go",),
    "groovy": ("parser_test_groovy.groovy", "parser_test_gradle.gradle"),
    "java": ("parser_test_java.java", "parser_test_java_comprehensive.java"),
    "javascript": ("parser_test_javascript.js",),
    "kotlin": ("parser_test_kotlin.kt",),
    "objective-c": ("parser_test_objc.m",),
    "php": ("parser_test_php.php",),
    "python": ("parser_test_python.py",),
    "ruby": ("parser_test_ruby.rb",),
    "rust": ("parser_test_rust.rs",),
    "scala": ("parser_test_scala.scala",),
    "swift": ("parser_test_swift.swift",),
    "terraform": ("parser_test_terraform.tf",),
    "sql": ("parser_test_sql.sql",),
    "typescript": ("parser_test_typescript.ts",),
    "vue": (
        "parser_test_vue_ts.vue",
        "parser_test_vue_js.vue",
        "parser_test_vue_template_only.vue",
        "parser_test_vue_helper.ts",
    ),
}

PUBLIC_METHODS = (
    "build_call_graph",
    "trace_execution_flow",
    "analyze_dependencies",
    "find_dependency_path",
    "detect_circular_dependencies",
    "get_call_depths",
    "get_components_by_depth",
    "get_max_depth",
    "count_components_at_depth",
    "build_call_graph_with_source",
)
PRIVATE_METHODS_USED_OUTSIDE_THE_CLASS = (
    "_build_component_lookup",
    "_resolve_call_with_types",
    "_get_parameter_names",
    "_get_node_text_simple",
    "_extract_dart_argument_types",
    "_store_dart_named_param_types",
    "_dart_arguments_node",
)


def build_flow_analyzer(
    root: Path, language: str, *, use_tree_cache: bool = False
) -> tuple[FlowAnalyzer, int]:
    """Parse the language's fixtures under ``root`` and build the call graph over them.

    Returns the analyzer and the number of parsed trees handed over (0 unless ``use_tree_cache``).
    """
    if language == "cobol":
        require_cobol_grammar()
    repository_root = build_fixture_repo(root, LANGUAGE_FIXTURES[language], git=False)
    catalog = ComponentCatalog()
    code_analyzer = CodeAnalyzer(catalog)
    knowledge_base = code_analyzer.analyze_directory(repository_root, SPACE_ID)
    tree_cache = code_analyzer.take_parsed_trees() if use_tree_cache else None
    analyzer = FlowAnalyzer(catalog)
    analyzer.build_call_graph(knowledge_base.components, tree_cache=tree_cache)
    return analyzer, len(tree_cache or {})


def describe_flows(analyzer: FlowAnalyzer, language: str) -> dict[str, Any]:
    """Everything the golden pins for one language, built only from sorted or ordered data."""
    call_graph = analyzer._call_graph
    call_depths = analyzer.get_call_depths()
    entry_points = _deepest_callers(call_graph, call_depths)
    connected_ids = sorted(
        {caller for caller, calls in call_graph.items() if calls}
        | set(analyzer._reverse_call_graph)
    )
    return {
        "schema_version": 1,
        "language": language,
        "fixtures": list(LANGUAGE_FIXTURES[language]),
        "callable_components": len(call_graph),
        "edges": sum(len(calls) for calls in call_graph.values()),
        "call_graph_built": analyzer._call_graph_built,
        "parsed_trees_kept_after_build": len(analyzer._file_cache),
        "call_graph": {
            caller: [list(call) for call in calls] for caller, calls in call_graph.items()
        },
        "reverse_call_graph": {
            callee: list(callers) for callee, callers in analyzer._reverse_call_graph.items()
        },
        "call_depths": [{"id": name, "depth": depth} for name, depth in call_depths.items()],
        "max_depth": analyzer.get_max_depth(),
        "components_by_depth": [
            {
                "depth": depth,
                "count": analyzer.count_components_at_depth(depth),
                "ids": sorted(analyzer.get_components_by_depth(depth)),
            }
            for depth in range(analyzer.get_max_depth() + 1)
        ],
        "circular": analyzer.detect_circular_dependencies(),
        "entry_points": entry_points,
        "flows": {entry: analyzer.trace_execution_flow(entry).to_dict() for entry in entry_points},
        "flow_cut_at_depth_one": _flow_cut_at_depth_one(analyzer, entry_points),
        "dependencies": {
            component: _describe_dependencies(analyzer, component) for component in connected_ids
        },
        "inferred_param_types": {
            callee: {str(position): name for position, name in types.items()}
            for callee, types in analyzer._inferred_param_types.items()
        },
        "dart_inferred_named_param_types": sorted(
            (
                {"callee": callee, "parameter": parameter, "type": type_name}
                for callee, types in analyzer._dart_inferred_named_param_types.items()
                for parameter, type_name in types.items()
            ),
            key=lambda record: (record["callee"], record["parameter"]),
        ),
    }


def _deepest_callers(
    call_graph: dict[str, list[tuple[str, int]]], depths: dict[str, int]
) -> list[str]:
    callers = [caller for caller, calls in call_graph.items() if calls]
    callers.sort(key=lambda caller: (-depths[caller], caller))
    return callers[:TRACED_ENTRY_POINTS]


def _flow_cut_at_depth_one(analyzer: FlowAnalyzer, entry_points: list[str]) -> dict[str, Any]:
    if not entry_points:
        return {}
    return {entry_points[0]: analyzer.trace_execution_flow(entry_points[0], depth=1).to_dict()}


def _describe_dependencies(analyzer: FlowAnalyzer, component: str) -> dict[str, Any]:
    analysis = analyzer.analyze_dependencies(component).to_dict()
    for key in ("transitive_dependencies", "circular_dependencies"):
        analysis[key] = sorted(analysis[key])
    return analysis


def describe_surface() -> dict[str, Any]:
    """Signatures, attributes and imports other code reaches into on ``FlowAnalyzer``."""
    return {
        "schema_version": 1,
        "implements": [base.__name__ for base in FlowAnalyzer.__mro__[1:-1]],
        "public_methods": {name: _describe_callable(name) for name in PUBLIC_METHODS},
        "private_methods_used_outside_the_class": {
            name: _describe_callable(name) for name in PRIVATE_METHODS_USED_OUTSIDE_THE_CLASS
        },
        "instance_attributes": {
            name: type(value).__name__
            for name, value in vars(FlowAnalyzer(ComponentCatalog())).items()
        },
        "flow_support_imports": _flow_support_imports(),
    }


def _describe_callable(name: str) -> dict[str, Any]:
    static = isinstance(inspect.getattr_static(FlowAnalyzer, name), staticmethod)
    return {"static": static, "parameters": _describe_parameters(getattr(FlowAnalyzer, name))}


_PARAMETER_PREFIX = {
    inspect.Parameter.VAR_POSITIONAL: "*",
    inspect.Parameter.VAR_KEYWORD: "**",
}


def _describe_parameters(function: Any) -> str:
    """The parameter list with defaults and no annotations, so typing reprs cannot drift."""
    rendered = []
    for parameter in inspect.signature(function).parameters.values():
        text = _PARAMETER_PREFIX.get(parameter.kind, "") + parameter.name
        if parameter.default is not inspect.Parameter.empty:
            text += f"={parameter.default!r}"
        rendered.append(text)
    return ", ".join(rendered)


def _flow_support_imports() -> dict[str, dict[str, str]]:
    imports: dict[str, dict[str, str]] = {}
    for name, value in vars(flow_analyzer_module).items():
        defined_in = getattr(value, "__module__", "")
        if not (defined_in.startswith("src.flow.") and defined_in.endswith("_flow_support")):
            continue
        description = "class" if inspect.isclass(value) else f"({_describe_parameters(value)})"
        imports.setdefault(defined_in, {})[name] = description
    return imports
