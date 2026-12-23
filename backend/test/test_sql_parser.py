"""SQL scripts: definitions as components and what they read or write as edges."""

from pathlib import Path

from src.analysis.code_analyzer import CodeAnalyzer
from src.catalog.component_catalog import ComponentCatalog
from src.core.models import ComponentType
from src.flow.flow_analyzer import FlowAnalyzer

FIXTURE = Path(__file__).parent / "fixtures" / "parser_test_sql.sql"


def _analyze(root: Path):
    catalog = ComponentCatalog()
    knowledge_base = CodeAnalyzer(catalog, exclude_patterns=[]).analyze_directory(root, "space")
    edges = FlowAnalyzer(catalog).build_call_graph(knowledge_base.components)
    components = {c.id.split(">.", 1)[1]: c for c in knowledge_base.components}
    short_edges = {
        (caller.split(">.", 1)[1], callee.split(">.", 1)[1])
        for caller, callees in edges.items()
        for callee in callees
    }
    return components, short_edges, knowledge_base


def _fixture(tmp_path: Path):
    (tmp_path / FIXTURE.name).write_bytes(FIXTURE.read_bytes())
    return _analyze(tmp_path)


def _edges_from(edges, caller: str) -> set:
    return {callee for source, callee in edges if source == caller}


def test_tables_views_routines_are_components(tmp_path):
    components = _fixture(tmp_path)[0]
    assert components["sales.orders"].type == ComponentType.CLASS
    assert components["sales.orders"].attributes.signature == "TABLE sales.orders(3 columns)"
    assert components["customers"].type == ComponentType.CLASS
    for name in ("order_view", "totals", "format_money", "touch_orders", "log_change"):
        assert components[name].type == ComponentType.FUNCTION
        assert components[name].language == "sql"
    assert components["orders_touched"].attributes.decorators == ["trigger"]
    assert [p.name for p in components["touch_orders"].attributes.parameters] == ["order_id"]
    assert "idx_orders" not in components


def test_view_references_joined_tables(tmp_path):
    edges = _fixture(tmp_path)[1]
    assert _edges_from(edges, "order_view") == {"sales.orders", "customers", "format_money"}
    assert _edges_from(edges, "totals") == {"sales.orders"}
    assert _edges_from(edges, "format_money") == {"currencies"}


def test_procedure_update_references_table(tmp_path):
    edges = _fixture(tmp_path)[1]
    assert {"sales.orders", "carts"} <= _edges_from(edges, "touch_orders")


def test_trigger_references_its_table_and_function(tmp_path):
    edges = _fixture(tmp_path)[1]
    assert _edges_from(edges, "orders_touched") == {"sales.orders", "log_change"}


def test_schema_qualified_names_distinct(tmp_path):
    (tmp_path / "a.sql").write_text(
        "CREATE TABLE sales.orders (id INT);\nCREATE TABLE audit.orders (id INT);\n"
        "CREATE VIEW v AS SELECT id FROM audit.orders;\n"
        "CREATE VIEW w AS SELECT id FROM orders;\n"
        "CREATE VIEW x AS SELECT id FROM billing.orders;\n"
    )
    components, edges, _ = _analyze(tmp_path)
    assert {"sales.orders", "audit.orders"} <= set(components)
    assert _edges_from(edges, "v") == {"audit.orders"}
    assert _edges_from(edges, "w") == set()
    assert _edges_from(edges, "x") == set()


def test_a_sql_name_never_reaches_another_language(tmp_path):
    (tmp_path / "a.py").write_text("def orders():\n    return 1\n")
    (tmp_path / "a.sql").write_text("CREATE VIEW v AS SELECT id FROM orders;\n")
    assert _analyze(tmp_path)[1] == set()


def test_statement_outside_definition_has_no_component(tmp_path):
    (tmp_path / "a.sql").write_text("INSERT INTO loose SELECT * FROM orders;\n")
    assert _analyze(tmp_path)[0] == {}


def test_dialect_body_errors_reported_not_fatal(tmp_path):
    components, _, knowledge_base = _fixture(tmp_path)
    assert "touch_orders" in components
    assert "orders_touched" in components
    reports = knowledge_base.analysis_metadata["parse_failure_reports"]
    assert [report["file_path"] for report in reports] == [FIXTURE.name]
