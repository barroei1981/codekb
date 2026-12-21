"""The RefreshContext protocol must stay in step with RefreshOrchestrator."""

from __future__ import annotations

import ast
import inspect
import textwrap
from typing import Protocol

from src.analysis.refresh.context import RefreshContext
from src.analysis.refresh_orchestrator import RefreshOrchestrator

PROTOCOL_METHODS = (
    "_ensure_prior_kb",
    "_space_scanner",
    "_compute_current_language_set",
    "_read_recorded_language_set",
    "_prior_kb_languages",
    "_select_language_upgrade_files",
    "_partition_generated_files",
    "_changed_dart_paths",
    "_prepare_dart_library_qualification",
    "_rebase_merged_paths",
    "_reachable_within",
    "_prompt_hops",
    "_widen_stale_callers",
    "_score_business_relevance",
    "_source_cache_root",
    "_analysis_work_dir",
    "_is_git_dir_member",
    "_whole_tree_totals",
    "_vector_count",
    "_demoted_vectors",
    "_drop_read_caches",
    "_result",
    "_space_statistics",
    "_language_set_record_fields",
    "_inject_merged_context",
    "_add_undescribed_promoted",
    "_build_reverse_call_graph",
)
PROTOCOL_CLASS_CONSTANTS = ("LANGUAGE_SET_FIELD", "LANGUAGE_SET_RECORDED_AT_FIELD")


def _annotation_text(annotation: ast.expr | None) -> str | None:
    return None if annotation is None else ast.unparse(annotation).strip("'\"")


def _init_assignments() -> dict[str, str | None]:
    """Each attribute assigned on self in __init__, with its annotation text if it has one.

    A plain ``self.x = parameter`` takes the annotation of that parameter.
    """
    init = ast.parse(textwrap.dedent(inspect.getsource(RefreshOrchestrator.__init__))).body[0]
    assert isinstance(init, ast.FunctionDef)
    parameter_annotations = {
        argument.arg: _annotation_text(argument.annotation)
        for argument in init.args.args + init.args.kwonlyargs
    }
    assignments: dict[str, str | None] = {}
    for node in ast.walk(init):
        annotation: str | None = None
        if isinstance(node, ast.AnnAssign):
            targets = [node.target]
            annotation = _annotation_text(node.annotation)
        elif isinstance(node, ast.Assign):
            targets = node.targets
            if isinstance(node.value, ast.Name):
                annotation = parameter_annotations.get(node.value.id)
        else:
            continue
        for target in targets:
            if (
                isinstance(target, ast.Attribute)
                and isinstance(target.value, ast.Name)
                and target.value.id == "self"
            ):
                assignments[target.attr] = assignments.get(target.attr) or annotation
    return assignments


def test_protocol_is_a_typing_protocol() -> None:
    assert Protocol in RefreshContext.__mro__


def test_protocol_declares_exactly_the_attributes_assigned_in_init() -> None:
    instance_attributes = set(RefreshContext.__annotations__) - set(PROTOCOL_CLASS_CONSTANTS)
    assert instance_attributes == set(_init_assignments())


def test_protocol_class_constants_exist_on_the_orchestrator() -> None:
    assert set(PROTOCOL_CLASS_CONSTANTS) <= set(RefreshContext.__annotations__)
    for name in PROTOCOL_CLASS_CONSTANTS:
        assert isinstance(getattr(RefreshOrchestrator, name), str), name


def test_protocol_attribute_types_match_the_orchestrator_annotations() -> None:
    declared = RefreshContext.__annotations__
    mismatches = {
        name: (annotation, declared[name])
        for name, annotation in _init_assignments().items()
        if annotation is not None
        and declared[name] != "Any"
        and declared[name].strip("'\"") != annotation
    }
    assert mismatches == {}


def test_protocol_methods_exist_with_the_same_signature() -> None:
    for name in PROTOCOL_METHODS:
        assert inspect.signature(getattr(RefreshContext, name)) == inspect.signature(
            getattr(RefreshOrchestrator, name)
        ), name


def test_protocol_has_no_methods_beyond_the_listed_ones() -> None:
    declared_methods = {
        name
        for name, value in vars(RefreshContext).items()
        if (inspect.isfunction(value) or isinstance(value, staticmethod))
        and name not in ("__init__", "__subclasshook__")
    }
    assert declared_methods == set(PROTOCOL_METHODS)
