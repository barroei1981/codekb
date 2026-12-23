"""What a change can reach, over the stored call graph (FR-25, FR-30)."""

import asyncio
import json
import shutil
from pathlib import Path
from unittest.mock import patch

import pytest

from src.analysis.orchestrator import AnalysisOrchestrator
from src.mcp.tools import insight_tools
from src.persistence.knowledge_base_manager import KnowledgeBaseManager
from src.service.codekb_service import CodeKBService, SpaceNotFoundError
from src.service.insight_queries import ImpactRequest

FIXTURE = Path(__file__).parent / "fixtures" / "insight_repo"


def _indexed(root: Path, space_id: str, extra_files: dict[str, str] | None = None) -> str:
    shutil.copytree(FIXTURE, root, dirs_exist_ok=True)
    for relative, text in (extra_files or {}).items():
        (root / relative).write_text(text)
    AnalysisOrchestrator(KnowledgeBaseManager()).analyze_space(root, space_id)
    return space_id


@pytest.fixture
def space(tmp_path) -> str:
    return _indexed(tmp_path / "repo", "impact-space")


def _impact(space_id: str, **request) -> dict:
    return CodeKBService.instance().insight.impact(space_id, ImpactRequest(**request))


def _short(component_id: str) -> str:
    return component_id.split(">.", 1)[1]


def _affected(report: dict) -> dict[str, int]:
    return {_short(entry["component"]): entry["depth"] for entry in report["affected"]}


def _entry(report: dict, name: str) -> dict:
    (entry,) = [e for e in report["affected"] if _short(e["component"]) == name]
    return entry


def _diff(path: str, line: int) -> str:
    return f"--- a/{path}\n+++ b/{path}\n@@ -{line} +{line} @@\n-old\n+new\n"


def test_function_called_by_two_flows_lists_both_with_depth(space):
    report = _impact(space, components=["compute_total"])

    assert _affected(report) == {"price_order": 1, "refund": 1, "checkout": 2}
    assert [_short(r) for r in _entry(report, "checkout")["flows"]] == ["checkout"]
    assert [_short(r) for r in _entry(report, "price_order")["flows"]] == ["checkout"]
    assert [_short(r) for r in _entry(report, "refund")["flows"]] == ["refund"]


def test_path_shows_how_each_is_reached(space):
    report = _impact(space, components=["compute_total"])

    assert [_short(i) for i in _entry(report, "checkout")["path"]] == [
        "checkout",
        "price_order",
        "compute_total",
    ]


def test_diff_touching_two_files_returns_union(space):
    report = _impact(space, diff=_diff("shop/pricing.py", 6) + _diff("shop/flows.py", 9))

    assert {_short(t["component"]) for t in report["targets"]} == {"price_order", "refund"}
    assert _affected(report) == {"checkout": 1}
    assert report["not_examined"]["unmatched_files"] == []


def test_files_target_every_component_of_the_file(space):
    report = _impact(space, files=["shop/pricing.py", "shop/absent.py"])

    assert {_short(t["component"]) for t in report["targets"]} == {"compute_total", "price_order"}
    assert report["not_examined"]["unmatched_files"] == [
        {"path": "shop/absent.py", "reason": "not_in_knowledge_base"}
    ]


def test_report_says_links_are_inferred_and_what_was_not_examined(space):
    report = _impact(space, diff=_diff("shop/flows.py", 1) + _diff("docs/notes.txt", 1))

    assert report["link_basis"] == "inferred_from_source_names"
    assert any("does not prove" in sentence for sentence in report["limitations"])
    assert report["affected"] == []
    assert report["not_examined"]["unmatched_files"] == [
        {"path": "shop/flows.py", "reason": "no_component_at_changed_lines"},
        {"path": "docs/notes.txt", "reason": "not_in_knowledge_base"},
    ]


def test_a_partly_matched_file_names_the_lines_outside_components(space):
    diff = _diff("shop/flows.py", 5) + "@@ -1 +1 @@\n-old\n+new\n"

    report = _impact(space, diff=diff)

    assert report["not_examined"]["files_with_lines_outside_components"] == ["shop/flows.py"]


def test_a_removed_line_targets_the_component_it_was_in(space):
    diff = "--- a/shop/pricing.py\n+++ b/shop/pricing.py\n@@ -5,2 +5 @@\n def x\n-    return 1\n"

    report = _impact(space, diff=diff)

    (target,) = report["targets"]
    assert _short(target["component"]) == "price_order"
    assert target["matched_by"] == ["diff_new_lines", "diff_old_lines"]


def test_a_shared_name_marks_the_link_as_ambiguous(tmp_path):
    space = _indexed(
        tmp_path / "repo",
        "shared-name-space",
        {"shop/other.py": "def compute_total(items):\n    return 0\n"},
    )

    report = _impact(space, files=["shop/pricing.py"])

    assert {_short(t["component"]): t["name_ambiguous"] for t in report["targets"]} == {
        "compute_total": True,
        "price_order": False,
    }
    assert _entry(report, "checkout")["name_ambiguous"] is False


def test_unknown_component_is_reported_not_found(space):
    report = _impact(space, components=["nothing"])

    assert report["targets"] == [{"space_id": None, "component": "nothing", "not_found": True}]
    assert report["affected"] == []


def test_max_depth_limits_walk(space):
    report = _impact(space, components=["compute_total"], max_depth=1)

    assert _affected(report) == {"price_order": 1, "refund": 1}
    assert report["not_examined"]["depth_limit_reached"] is True


def test_truncated_flag(space):
    with patch(
        "src.service.insight_queries.get_config",
        side_effect=lambda key: {"insight.max_results": 1}.get(key, 64),
    ):
        report = _impact(space, components=["compute_total"])

    assert (len(report["affected"]), report["truncated"]) == (1, True)


def test_cache_dropped_when_kb_etag_changes(space):
    service = CodeKBService.instance()
    with patch.object(service, "_refresh_check_ttl_s", 1e-9):
        _impact(space, components=["compute_total"])
        first = service._load_context(space)
        assert first.insight_cache
        with patch.object(service.context, "_read_kb_etag", return_value='"changed"'):
            assert service._load_context(space) is not first
            assert service._load_context(space).insight_cache == {}


def test_missing_space_is_not_found():
    with pytest.raises(SpaceNotFoundError):
        _impact("no-such-space", components=["x"])


def test_a_request_must_name_something():
    with pytest.raises(ValueError):
        ImpactRequest()


def test_several_spaces_count_the_omitted_and_name_the_unavailable(space, tmp_path):
    other = _indexed(tmp_path / "other", "impact-other-space")

    report = CodeKBService.instance().insight.impact_across(
        [space, other, "not-indexed"], ImpactRequest(files=["shop/pricing.py"]), omitted=2
    )

    assert report["omitted_spaces"] == 2
    assert {entry["space_id"] for entry in report["affected"]} == {space, other}
    assert report["not_examined"]["unavailable_spaces"] == ["not-indexed"]
    assert report["not_examined"]["unmatched_files"] == []
    assert "Calls from one space into another are not followed." in report["limitations"]


@pytest.fixture
def authorization_off():
    with patch("src.mcp.tools.common.require_authorization", return_value=False):
        yield


@pytest.mark.usefixtures("authorization_off")
@pytest.mark.parametrize("raw_output", [True, False], ids=["json", "text"])
def test_the_tool_reports_the_callers_and_what_it_could_not_examine(space, raw_output):
    out = asyncio.run(
        insight_tools.impact_of_change(
            f"{space}::compute_total", diff=_diff("docs/notes.txt", 1), raw_output=raw_output
        )
    )

    assert "checkout" in out and "docs/notes.txt" in out
    assert "inferred" in out
    if raw_output:
        assert json.loads(out)["affected"][-1]["depth"] == 2


@pytest.mark.usefixtures("authorization_off")
def test_the_tool_takes_a_space_alone_for_a_diff(space):
    out = asyncio.run(
        insight_tools.impact_of_change(space, diff=_diff("shop/pricing.py", 6), raw_output=True)
    )

    assert [_short(e["component"]) for e in json.loads(out)["affected"]] == ["checkout"]
