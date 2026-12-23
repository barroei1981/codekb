"""Vue single-file components: the script is indexed with the .vue file's own line numbers."""

from pathlib import Path

import pytest

from src.analysis.code_analyzer import CodeAnalyzer
from src.catalog.component_catalog import ComponentCatalog
from src.flow.flow_analyzer import FlowAnalyzer
from src.parsers.vue_parser import blank_outside_script

FIXTURES = Path(__file__).parent / "fixtures"
TS_VUE = "parser_test_vue_ts.vue"
JS_VUE = "parser_test_vue_js.vue"
TEMPLATE_ONLY = "parser_test_vue_template_only.vue"
HELPER = "parser_test_vue_helper.ts"


def _analyze(tmp_path: Path, *names: str):
    for name in names:
        (tmp_path / name).write_bytes((FIXTURES / name).read_bytes())
    catalog = ComponentCatalog()
    knowledge_base = CodeAnalyzer(catalog, exclude_patterns=[]).analyze_directory(tmp_path, "space")
    edges = FlowAnalyzer(catalog).build_call_graph(knowledge_base.components)
    components = {c.id.split("::")[1]: c for c in knowledge_base.components}
    short_edges = {
        (caller.split(">.", 1)[1], callee.split(">.", 1)[1])
        for caller, callees in edges.items()
        for callee in callees
    }
    return components, short_edges, knowledge_base


def _named(components, file_stem: str) -> dict:
    return {
        key.split(">.", 1)[1]: component
        for key, component in components.items()
        if key.startswith(f"{file_stem}<")
    }


@pytest.mark.parametrize("name", [TS_VUE, JS_VUE, TEMPLATE_ONLY])
def test_blanking_preserves_length_and_lines(name):
    source = (FIXTURES / name).read_bytes()
    script = blank_outside_script(source)
    assert len(script.source) == len(source)
    assert [len(line) for line in script.source.split(b"\n")] == [
        len(line) for line in source.split(b"\n")
    ]
    assert b"<template>" not in script.source


def test_ts_script_functions_match_ts_file(tmp_path):
    source = (FIXTURES / TS_VUE).read_text()
    opening = '<script lang="ts">\n'
    start = source.index(opening) + len(opening)
    offset = source[:start].count("\n")
    (tmp_path / "plain.ts").write_text(source[start : source.index("</script>", start)])
    components, _, _ = _analyze(tmp_path, TS_VUE)

    vue = _named(components, "parser_test_vue_ts")
    plain = _named(components, "plain")
    assert plain
    for name, component in plain.items():
        assert vue[name].type == component.type
        assert vue[name].line_number == component.line_number + offset
        assert vue[name].language == "vue"


def test_script_setup_and_script_both_indexed(tmp_path):
    components = _named(_analyze(tmp_path, TS_VUE)[0], "parser_test_vue_ts")
    assert {"Basket", "Basket.total", "submitOrder", "formatTotal"} <= set(components)


def test_javascript_script_indexed(tmp_path):
    components, edges, _ = _analyze(tmp_path, JS_VUE)
    assert {"onClick", "increment"} <= set(_named(components, "parser_test_vue_js"))
    assert ("onClick", "increment") in edges


def test_template_only_listed_without_error(tmp_path):
    components, _, knowledge_base = _analyze(tmp_path, TEMPLATE_ONLY)
    assert components == {}
    metadata = knowledge_base.analysis_metadata
    assert metadata["files_analyzed"] == 1
    assert metadata["analysis_errors"] == []


def test_call_into_imported_ts_module_is_edge(tmp_path):
    edges = _analyze(tmp_path, TS_VUE, HELPER)[1]
    assert ("submitOrder", "sendOrder") in edges
    # The TypeScript rules type the parameter, so the method call resolves too.
    assert ("submitOrder", "Basket.total") in edges


def test_commented_script_ignored(tmp_path):
    (tmp_path / "a.vue").write_text(
        "<!--\n<script>function hidden() {}</script>\n-->\n<script>\nfunction shown() {}\n</script>\n"
    )
    components, _, _ = _analyze(tmp_path)
    assert list(_named(components, "a")) == ["shown"]


def test_tsx_script_uses_the_tsx_grammar(tmp_path):
    (tmp_path / "a.vue").write_text(
        '<script lang="tsx">\nfunction render() {\n  return <div>{label()}</div>;\n}\n'
        "function label() {\n  return 'x';\n}\n</script>\n"
    )
    _, edges, knowledge_base = _analyze(tmp_path)
    assert ("render", "label") in edges
    assert knowledge_base.analysis_metadata["analysis_errors"] == []


def test_unterminated_script_reported(tmp_path):
    (tmp_path / "a.vue").write_text("<script>\nfunction lost() {}\n")
    components, _, knowledge_base = _analyze(tmp_path)
    assert components == {}
    errors = [error["error"] for error in knowledge_base.analysis_metadata["analysis_errors"]]
    assert errors == ["unterminated script block"]
