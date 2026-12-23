"""Links between documents and the code they describe (FR-28)."""

from unittest.mock import patch

import pytest

from src.analysis.entry_point_rules import normalise_route, routes_of
from src.analysis.orchestrator import AnalysisOrchestrator
from src.persistence.knowledge_base_manager import KnowledgeBaseManager
from src.service.codekb_service import CodeKBService, SourceNotAvailableError

SOURCES = {
    "shop/api.py": (
        '@app.get("/orders/{order_id}")\n'
        "def one_order(order_id):\n"
        "    return order_id\n\n\n"
        '@app.delete("/orders/{order_id}")\n'
        "def remove_order(order_id):\n"
        "    return order_id\n"
    ),
    "shop/pricing.py": "def compute_total(items):\n    return sum(items)\n",
    "openapi.yaml": (
        "openapi: 3.0.0\npaths:\n  /orders/{id}:\n    get:\n      summary: One order\n"
    ),
    "docs/adr.md": "# Pricing\n\nAll totals come from `shop.pricing`, see compute_total.\n",
}


@pytest.fixture
def space(tmp_path):
    for relative, text in SOURCES.items():
        (tmp_path / relative).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / relative).write_text(text)
    AnalysisOrchestrator(KnowledgeBaseManager()).analyze_space(tmp_path, "link-docs")
    service = CodeKBService.instance()
    with patch.object(
        service, "read_source", side_effect=lambda _, path: (tmp_path / path).read_text()
    ):
        yield "link-docs"


def _links(space_id: str, name: str) -> list[tuple[str, str]]:
    found = CodeKBService.instance().insight.document_links(space_id, name)
    return [(link["kind"], link["document"].split(">.", 1)[1]) for link in found.items]


def test_openapi_operation_links_to_handler(space):
    assert _links(space, "one_order") == [("implements_operation", "GET |orders|{id}")]
    assert _links(space, "GET |orders|{id}") == [("implements_operation", "one_order")]
    assert _links(space, "remove_order") == []


def test_module_links_to_adr_naming_it(space):
    assert _links(space, "shop/pricing.py") == [("mentioned_by", "pricing")]
    assert _links(space, "pricing") == [("mentions", "compute_total")]
    (link,) = CodeKBService.instance().insight.document_links(space, "compute_total").items
    # The module is named, not the function: the link says which of the two it rests on.
    assert link["basis"] == "module_mention"


def test_links_say_what_they_rest_on(space):
    (link,) = CodeKBService.instance().insight.document_links(space, "one_order").items

    assert (link["basis"], link["ambiguous"]) == ("route_template_match", False)


def test_unknown_component_is_none(space):
    assert CodeKBService.instance().insight.document_links(space, "nothing") is None


def test_a_missing_source_archive_is_said(space):
    service = CodeKBService.instance()

    with patch.object(service, "read_source", side_effect=SourceNotAvailableError("gone")):
        found = service.insight.document_links(space, "one_order")

    assert (found.items, found.source_unavailable) == ([], True)


@pytest.mark.parametrize(
    "language, source, line, expected",
    [
        ("python", '@app.route("/a/<int:id>", methods=["POST"])\ndef f():', 2, [("POST", "/a/{}")]),
        (
            "python",
            'r = APIRouter(prefix="/v1")\n\n@r.get("/a/")\ndef f():',
            4,
            [("GET", "/v1/a")],
        ),
        (
            "java",
            '@RequestMapping("/v1")\nclass C {\n  @GetMapping("/a/{id}")\n  String f() {',
            4,
            [("GET", "/v1/a/{}")],
        ),
        ("typescript", "@Controller('v1')\nclass C {\n  @Get(':id')\n  f() {", 4, [("GET", "/v1/{}")]),
        ("javascript", "function f() {}\napp.put('/a/:id', f)", 1, [("PUT", "/a/{}")]),
        ("python", "def f():", 1, []),
    ],
)
def test_routes_of(language, source, line, expected):
    assert routes_of(language, source.split("\n"), line, "f") == expected


def test_normalise_route():
    assert normalise_route("orders/:id/") == "/orders/{}"
