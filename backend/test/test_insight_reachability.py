"""Components nothing reaches, and the tests that reach each component (FR-26, FR-27)."""

from unittest.mock import patch

import pytest

from src.analysis.orchestrator import AnalysisOrchestrator
from src.persistence.knowledge_base_manager import KnowledgeBaseManager
from src.service.codekb_service import CodeKBService, SourceNotAvailableError

SOURCES = {
    "shop/api.py": (
        "from .service import Orders\n\n\n"
        '@app.get("/orders")\n'
        "def _list_orders():\n"
        "    return _load()\n\n\n"
        "def _load():\n"
        "    return []\n\n\n"
        "def exported():\n"
        "    return []\n\n\n"
        "def _forgotten():\n"
        "    return _forgotten_helper()\n\n\n"
        "def _forgotten_helper():\n"
        "    return 1\n"
    ),
    "shop/service.py": (
        "class Orders:\n    def total(self):\n        return 0\n\n    def unused(self):\n"
        "        return 0\n"
    ),
}
TEST_SOURCE = (
    "from shop.service import Orders\n\n\n"
    "def test_total():\n"
    "    orders = Orders()\n"
    "    orders.total()\n"
)


@pytest.fixture
def index(tmp_path):
    """Analyse the given files into a space whose source the service can read."""
    service = CodeKBService.instance()
    root = tmp_path / "repo"

    def read_source(space_id: str, relative: str) -> str:
        return (root / relative).read_text()

    def run(space_id: str, files: dict[str, str]) -> str:
        for relative, text in files.items():
            (root / relative).parent.mkdir(parents=True, exist_ok=True)
            (root / relative).write_text(text)
        AnalysisOrchestrator(KnowledgeBaseManager()).analyze_space(root, space_id)
        return space_id

    with patch.object(service, "read_source", side_effect=read_source):
        yield run


def _short(component_id: str) -> str:
    return component_id.split(">.", 1)[1]


def _unreachable(space_id: str) -> dict[str, dict]:
    items = CodeKBService.instance().insight.unreachable(space_id).items
    return {_short(item["component"]): item for item in items}


def _coverage(space_id: str) -> dict:
    return CodeKBService.instance().insight.test_coverage(space_id)


def test_uncalled_private_function_listed(index):
    found = _unreachable(index("unreachable-space", SOURCES))

    assert found["_forgotten"]["reason"] == "no_callers"
    assert found["_forgotten_helper"]["reason"] == "only_unreachable_callers"
    assert [_short(i) for i in found["_forgotten_helper"]["callers"]] == ["_forgotten"]
    assert found["_forgotten"]["file_path"] == "shop/api.py"
    assert found["_forgotten"]["link_basis"] == "inferred_from_source_names"


def test_framework_route_handler_not_listed(index):
    found = _unreachable(index("handler-space", SOURCES))

    assert "_list_orders" not in found and "_load" not in found


def test_public_export_not_listed_and_public_method_says_why_to_doubt_it(index):
    found = _unreachable(index("export-space", SOURCES))

    assert "exported" not in found
    assert "public_method" in found["Orders.unused"]["caveats"]


def test_a_missing_source_archive_is_said(index):
    space = index("no-source-space", SOURCES)
    service = CodeKBService.instance()

    with patch.object(service, "read_source", side_effect=SourceNotAvailableError("gone")):
        result = service.insight.unreachable(space)

    assert result.source_unavailable is True
    assert all("source_not_read" in item["caveats"] for item in result.items)


def test_languages_that_are_not_evaluated_are_named(index):
    space = index("sql-space", {"q.sql": "CREATE VIEW totals AS SELECT 1;\n"})

    result = CodeKBService.instance().insight.unreachable(space)

    assert (result.items, result.not_evaluated) == ([], ["sql"])


def test_limit_truncates(index):
    result = CodeKBService.instance().insight.unreachable(index("limit-space", SOURCES), limit=1)

    assert (len(result.items), result.truncated) == (1, True)


def test_test_calling_service_method_covers_it(index):
    report = _coverage(index("covered-space", {**SOURCES, "checks/test_service.py": TEST_SOURCE}))

    covered = {_short(k): [_short(t) for t in v] for k, v in report["covered"].items()}
    assert covered["Orders.total"] == ["test_total"]
    assert report["tests_indexed"] is True and report["reason"] is None
    assert "test_total" not in {_short(i) for i in report["uncovered"]}


def test_unreached_component_uncovered(index):
    report = _coverage(index("uncovered-space", {**SOURCES, "checks/test_service.py": TEST_SOURCE}))

    assert "Orders.unused" in {_short(i) for i in report["uncovered"]}


def test_default_space_reports_tests_not_indexed(index):
    report = _coverage(index("default-space", {**SOURCES, "tests/test_service.py": TEST_SOURCE}))

    assert report["tests_indexed"] is False
    assert "tests/" in report["reason"]
    assert report["excluded_test_patterns"] == ["test/", "tests/", "__tests__/"]
    assert report["covered"] == {}


def test_codekbignore_negation_indexes_tests(index):
    files = {**SOURCES, "tests/test_service.py": TEST_SOURCE, ".codekbignore": "!**/tests/**\n"}
    space = index("negation-space", files)
    service = CodeKBService.instance()

    with patch.object(
        service, "read_status", return_value={"repository_ignore_patterns": ["!**/tests/**"]}
    ):
        report = _coverage(space)

    assert report["tests_indexed"] is True
    assert report["excluded_test_patterns"] == ["test/", "__tests__/"]
