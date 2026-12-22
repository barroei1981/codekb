"""The name surface of ``RefreshOrchestrator`` that tests and other modules rely on.

``fixtures/characterization/refresh/surface.json`` records, for today's class, the constructor and
``run`` signatures, every ``_step_*`` method, the private methods and attributes that code outside
the class reaches into, the class-level constants, and the three ``git_ops`` functions a refresh
calls. Splitting the module by phase must keep all of them reachable on the class, so this file
and the end-to-end cases are the safety net for every split change.
"""

import inspect
import json
from typing import Any
from unittest.mock import MagicMock

import pytest

from src.analysis import git_ops, refresh_orchestrator
from src.analysis.refresh_orchestrator import RefreshOrchestrator
from test.characterization import GOLDEN_ROOT, assert_matches_golden

GOLDEN_MODULE = "refresh"
SURFACE_PATH = GOLDEN_ROOT / GOLDEN_MODULE / "surface.json"

MODULE_LEVEL_NAMES = ("RefreshOrchestrator",)

# Private methods that the existing refresh tests call or replace, and the two helpers that every
# phase of the pipeline shares.
PRIVATE_METHOD_NAMES = (
    "_add_undescribed_promoted",
    "_compute_current_language_set",
    "_ensure_prior_kb",
    "_finalize_failed_refresh",
    "_inject_merged_context",
    "_language_set_record_fields",
    "_prepare_dart_library_qualification",
    "_prompt_hops",
    "_reachable_within",
    "_run_steps",
    "_score_business_relevance",
    "_select_language_upgrade_files",
    "_space_scanner",
    "_vector_count",
    "_whole_tree_totals",
)

CLASS_CONSTANT_NAMES = ("LANGUAGE_SET_FIELD", "LANGUAGE_SET_RECORDED_AT_FIELD")

GIT_OPS_FUNCTION_NAMES = ("clone_shallow", "diff_name_status", "fetch_specific_sha")

CONSTRUCTOR_ARGUMENT_NAMES = frozenset(
    {
        "space_id",
        "prior_status",
        "kb_manager",
        "vectors_client",
        "codekb_service",
        "git_ops",
        "git_env",
    }
)

_STAR_MARKERS = {
    inspect.Parameter.VAR_POSITIONAL: "*",
    inspect.Parameter.VAR_KEYWORD: "**",
}


def render_signature(function: Any) -> str:
    """Signature text that does not depend on how the running Python quotes annotations."""
    signature = inspect.signature(function)
    rendered: list[str] = []
    keyword_only_marked = False
    for parameter in signature.parameters.values():
        if parameter.kind is inspect.Parameter.KEYWORD_ONLY and not keyword_only_marked:
            if not any(part.startswith("*") for part in rendered):
                rendered.append("*")
            keyword_only_marked = True
        text = _STAR_MARKERS.get(parameter.kind, "") + parameter.name
        if parameter.annotation is not parameter.empty:
            text += f": {parameter.annotation}"
        if parameter.default is not parameter.empty:
            text += f" = {parameter.default!r}"
        rendered.append(text)
    returns = ""
    if signature.return_annotation is not signature.empty:
        returns = f" -> {signature.return_annotation}"
    return f"({', '.join(rendered)}){returns}"


def new_orchestrator() -> RefreshOrchestrator:
    return RefreshOrchestrator(
        "surface-space",
        {"git_commit_hash": "0" * 40},
        kb_manager=MagicMock(),
        vectors_client=MagicMock(),
        codekb_service=MagicMock(),
        git_ops=MagicMock(),
    )


def describe_instance_attributes() -> list[str]:
    """``name: type`` for everything the constructor sets, as the pipeline steps first see it."""
    return sorted(
        f"{name}: "
        f"{'constructor argument' if name in CONSTRUCTOR_ARGUMENT_NAMES else type(value).__name__}"
        for name, value in vars(new_orchestrator()).items()
    )


def step_method_names() -> list[str]:
    return sorted(name for name in vars(RefreshOrchestrator) if name.startswith("_step_"))


def describe_private_method(name: str) -> str:
    member = inspect.getattr_static(RefreshOrchestrator, name, None)
    if isinstance(member, (staticmethod, classmethod)) or inspect.isfunction(member):
        return render_signature(getattr(RefreshOrchestrator, name))
    return "missing" if member is None else "attribute"


def constructor_and_run_surface() -> dict[str, Any]:
    return {
        "constructor": render_signature(RefreshOrchestrator.__init__),
        "run": render_signature(RefreshOrchestrator.run),
    }


def step_surface() -> dict[str, Any]:
    return {
        "step_methods": {
            name: render_signature(getattr(RefreshOrchestrator, name))
            for name in step_method_names()
        }
    }


def private_seam_surface() -> dict[str, Any]:
    return {
        "private_methods": {name: describe_private_method(name) for name in PRIVATE_METHOD_NAMES},
        "instance_attributes": describe_instance_attributes(),
        "class_constants": {
            name: getattr(RefreshOrchestrator, name, "missing") for name in CLASS_CONSTANT_NAMES
        },
    }


def module_surface() -> dict[str, Any]:
    return {
        "module_names": [
            name for name in MODULE_LEVEL_NAMES if hasattr(refresh_orchestrator, name)
        ],
        "git_ops_functions": {
            name: render_signature(getattr(git_ops, name)) for name in GIT_OPS_FUNCTION_NAMES
        },
    }


def current_surface() -> dict[str, Any]:
    return {
        "schema_version": 1,
        **constructor_and_run_surface(),
        **step_surface(),
        **private_seam_surface(),
        **module_surface(),
    }


@pytest.fixture(scope="module")
def recorded_surface() -> dict[str, Any]:
    if not SURFACE_PATH.exists():
        assert_matches_golden(GOLDEN_MODULE, "surface", current_surface())
    return json.loads(SURFACE_PATH.read_text(encoding="utf-8"))


def test_constructor_and_run_signatures_unchanged(recorded_surface):
    current = constructor_and_run_surface()

    assert current["constructor"] == recorded_surface["constructor"]
    assert current["run"] == recorded_surface["run"]


def test_step_methods_and_signatures_unchanged(recorded_surface):
    assert step_surface()["step_methods"] == recorded_surface["step_methods"]


def test_private_seams_present(recorded_surface):
    current = private_seam_surface()

    assert current["private_methods"] == recorded_surface["private_methods"]
    assert current["instance_attributes"] == recorded_surface["instance_attributes"]
    assert current["class_constants"] == recorded_surface["class_constants"]


def test_module_names_and_git_ops_functions_unchanged(recorded_surface):
    current = module_surface()

    assert current["module_names"] == recorded_surface["module_names"]
    assert current["git_ops_functions"] == recorded_surface["git_ops_functions"]


def test_every_step_runs_in_the_documented_order():
    steps_in_run_order = [
        "_step_clone",
        "_step_remediate_depth",
        "_step_refresh_diff",
        "_step_language_set",
        "_step_parse_changed",
        "_step_merge",
        "_step_rebuild_call_graph",
        "_step_summarize_changed",
        "_step_vector_deletes",
        "_step_stage_kb",
        "_step_commit_kb",
        "_step_invalidate_caches",
        "_step_mark_overviews_stale",
    ]
    orchestrator = new_orchestrator()
    orchestrator._new_commit_hash = "1" * 40
    calls: list[str] = []
    for name in steps_in_run_order:
        setattr(orchestrator, name, lambda step=name: calls.append(step))

    orchestrator._run_steps()

    assert calls == steps_in_run_order
    assert sorted(steps_in_run_order) == step_method_names()
