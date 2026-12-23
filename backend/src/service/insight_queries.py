"""Insight queries over a space's stored call graph: what a change can reach.

Every link in the graph was inferred from names in the source and none was observed running, so
a report states that, marks the links that rest on a shared name and lists what it did not examine.
"""

from __future__ import annotations

import threading
import time
from collections import Counter, deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field, model_validator

from ..analysis.orchestrator import AnalysisContext
from ..core.config import get_config, require_config
from ..core.logging_utils import get_logger
from ..core.models import SPACE_SEP, Component, ComponentType, derive_display_name
from ..flow.flow_language import split_by_language_family
from ..flow.member_references import RECORDS_KEY
from .errors import SpaceNotFoundError
from .unified_diff import ChangedBlock, ChangedFile, parse

if TYPE_CHECKING:
    from .codekb_service import CodeKBService

logger = get_logger(__name__)

SCHEMA_VERSION = 1
MAX_DIFF_BYTES = 2 * 1024 * 1024
LINK_BASIS = "inferred_from_source_names"
LIMITATIONS = (
    "Every link is inferred from names in the source; none was observed at run time.",
    "Calls made by reflection, dynamic dispatch, callbacks, events, configuration or over the "
    "network are not followed, so an empty result does not prove that nothing is affected.",
    "Only calls written in functions and methods are followed.",
    "Files the space excludes (test directories by default) and files of unsupported languages "
    "were not examined.",
    "Calls from one space into another are not followed.",
)
_CALLABLE_TYPES = (ComponentType.FUNCTION, ComponentType.METHOD)


class ImpactRequest(BaseModel):
    components: list[str] | None = Field(None, max_length=200)
    files: list[str] | None = Field(None, max_length=500)
    diff: str | None = None
    max_depth: int | None = Field(None, ge=1, le=50)

    @model_validator(mode="after")
    def _names_something(self) -> "ImpactRequest":
        if not (self.components or self.files or (self.diff and self.diff.strip())):
            raise ValueError("Give at least one of components, files or diff.")
        if any(len(component) > 512 for component in self.components or ()):
            raise ValueError("A component name is at most 512 characters.")
        return self


@dataclass
class _SpaceTargets:
    """What one space matched of a request."""

    matched_by: dict[str, set[str]] = field(default_factory=dict)
    found_components: set[str] = field(default_factory=set)
    found_files: set[str] = field(default_factory=set)
    indexed_paths: set[str] = field(default_factory=set)
    matched_blocks: set[tuple[str, int]] = field(default_factory=set)

    def add(self, component_id: str, how: str) -> None:
        self.matched_by.setdefault(component_id, set()).add(how)


class InsightQueries:
    """Read-only questions about the call graph, cached with the space's context."""

    def __init__(self, facade: "CodeKBService") -> None:
        self._facade = facade
        self._cache_lock = threading.Lock()

    def impact(self, space_id: str, request: ImpactRequest) -> dict[str, Any]:
        """What depends on the components, files or diff of one space.

        Raises:
            SpaceNotFoundError: If the space has no knowledge base.
            DiffError: If the diff cannot be read completely.
        """
        self._facade._load_context(space_id)
        return self.impact_across([space_id], request, omitted=0)

    def impact_across(
        self, space_ids: list[str], request: ImpactRequest, omitted: int
    ) -> dict[str, Any]:
        """The same over several spaces the caller may read; ``omitted`` were not examined."""
        started = time.perf_counter()
        changes = parse(request.diff) if request.diff else []
        max_depth = request.max_depth or int(require_config("analysis.call_graph_depth"))

        targets: list[dict[str, Any]] = []
        affected: list[dict[str, Any]] = []
        matches: list[_SpaceTargets] = []
        unavailable: list[str] = []
        without_graph: list[str] = []
        unresolved_references = parse_error_files = skipped_files = 0
        depth_limit_reached = cache_hit = False

        for space_id in space_ids:
            try:
                context = self._facade._load_context(space_id)
            except SpaceNotFoundError:
                unavailable.append(space_id)
                continue
            metadata = context.knowledge_base.analysis_metadata
            unresolved_references += sum(
                record.get("status") != "resolved" for record in metadata.get(RECORDS_KEY, [])
            )
            parse_error_files += len({e["file"] for e in metadata.get("analysis_errors", [])})
            skipped_files += metadata.get("skipped_file_count", 0)
            if not any(context.knowledge_base.call_graph.values()):
                without_graph.append(space_id)

            match = self._match_targets(space_id, context, request, changes)
            matches.append(match)
            if not match.matched_by:
                continue
            shared_names = _components_with_shared_names(context)
            targets.extend(
                {
                    "space_id": space_id,
                    "component": component_id,
                    "matched_by": sorted(match.matched_by[component_id]),
                    "name_ambiguous": component_id in shared_names,
                }
                for component_id in sorted(match.matched_by)
            )
            walk, hit = self._cached_walk(context, sorted(match.matched_by), max_depth)
            cache_hit = cache_hit or hit
            depth_limit_reached = depth_limit_reached or walk["depth_limit_reached"]
            affected.extend(
                {
                    "space_id": space_id,
                    **entry,
                    "name_ambiguous": any(hop in shared_names for hop in entry["path"][1:]),
                }
                for entry in walk["affected"]
            )

        targets.extend(_missing_components(request, matches))
        affected.sort(key=lambda entry: (entry["depth"], entry["component"]))
        max_results = int(get_config("insight.max_results"))
        report = {
            "schema_version": SCHEMA_VERSION,
            "link_basis": LINK_BASIS,
            "targets": targets,
            "affected": affected[:max_results],
            "omitted_spaces": omitted,
            "truncated": len(affected) > max_results,
            "not_examined": {
                **_unmatched_input(request, changes, matches),
                "unavailable_spaces": unavailable,
                "spaces_without_call_graph": without_graph,
                "unresolved_references": unresolved_references,
                "files_with_parse_errors": parse_error_files,
                "files_of_unsupported_languages": skipped_files,
                "depth_limit_reached": depth_limit_reached,
            },
            "limitations": list(LIMITATIONS),
        }
        logger.info(
            "impact computed",
            extra={
                "space_id": ",".join(space_ids),
                "targets": len(targets),
                "affected": len(affected),
                "duration_ms": round((time.perf_counter() - started) * 1000),
                "cache_hit": cache_hit,
            },
        )
        return report

    def targets_from_diff(self, space_id: str, diff_text: str) -> list[str]:
        context = self._facade._load_context(space_id)
        request = ImpactRequest(diff=diff_text)
        return sorted(
            self._match_targets(space_id, context, request, parse(diff_text)).matched_by
        )

    def _match_targets(
        self,
        space_id: str,
        context: AnalysisContext,
        request: ImpactRequest,
        changes: list[ChangedFile],
    ) -> _SpaceTargets:
        match = _SpaceTargets()
        components = context.catalog.get_all_components()
        by_path = _components_by_path(context, components)
        match.indexed_paths = set(by_path)

        for path in request.files or ():
            for component in by_path.get(path, ()):
                match.found_files.add(path)
                match.add(component.id, "file")
        if request.components:
            by_id = {component.id: component for component in components}
            by_display_name: dict[str, list[str]] = {}
            for component in components:
                by_display_name.setdefault(_display_name(component), []).append(component.id)
            for name in request.components:
                found = [i for i in (name, f"{space_id}{SPACE_SEP}{name}") if i in by_id]
                found = found or by_display_name.get(name.removeprefix(f"{space_id}{SPACE_SEP}"), [])
                how = "component"
                if not found:
                    path = name.removeprefix(f"{space_id}{SPACE_SEP}")
                    found = [component.id for component in by_path.get(path, ())]
                    how = "file"
                for component_id in found:
                    match.found_components.add(name)
                    match.add(component_id, how)

        for changed in changes:
            _match_change(match, changed, by_path)
        return match

    def _cached_walk(
        self, context: AnalysisContext, target_ids: list[str], max_depth: int
    ) -> tuple[dict[str, Any], bool]:
        key = ("impact", tuple(target_ids), max_depth)
        with self._cache_lock:
            cached = context.insight_cache.get(key)
        if cached is not None:
            return cached, True
        walk = _walk_callers(context, target_ids, max_depth)
        with self._cache_lock:
            while len(context.insight_cache) >= int(get_config("insight.cache_entries_per_space")):
                context.insight_cache.pop(next(iter(context.insight_cache)))
            context.insight_cache[key] = walk
        return walk, False


def _display_name(component: Component) -> str:
    return derive_display_name(
        component.id,
        component.language,
        parent_component=component.parent_component,
        accessor_kind=component.attributes.accessor_kind,
    )


def _components_by_path(
    context: AnalysisContext, components: Iterable[Component]
) -> dict[str, list[Component]]:
    root = Path(context.knowledge_base.source_directory)
    by_path: dict[str, list[Component]] = {}
    for component in components:
        path = Path(component.file_path)
        relative = path.relative_to(root) if path.is_relative_to(root) else path
        by_path.setdefault(relative.as_posix(), []).append(component)
    return by_path


def _components_with_shared_names(context: AnalysisContext) -> set[str]:
    """Components whose name another one of a reachable language also has.

    A call names its target, so a link to (or missing from) any of them may belong to another.
    """
    shared: set[str] = set()
    for family in split_by_language_family(context.catalog.get_all_components()):
        keys = {
            component.id: (component.type in _CALLABLE_TYPES, component.get_simple_name())
            for component in family
        }
        counts = Counter(keys.values())
        shared.update(component_id for component_id, key in keys.items() if counts[key] > 1)
    return shared


def _overlaps(component: Component, lines: tuple[int, int]) -> bool:
    return component.line_number <= lines[1] and component.end_line_number >= lines[0]


def _match_change(
    match: _SpaceTargets, changed: ChangedFile, by_path: dict[str, list[Component]]
) -> None:
    """Target what a changed file holds.

    The knowledge base may describe the files before the change or after it, and which one is
    not recorded, so both numberings are matched and each target says which one found it.
    """
    old_path = changed.old_path or changed.path
    whole_file = changed.deleted or (changed.old_path is not None and not changed.blocks)
    if whole_file:
        how = "deleted_file" if changed.deleted else "renamed_file"
        for component in by_path.get(old_path, []) + by_path.get(changed.path, []):
            match.found_files.add(changed.path)
            match.add(component.id, how)
        return
    for index, block in enumerate(changed.blocks):
        for path, lines, how in _sides(changed, block, old_path):
            for component in by_path.get(path, ()):
                if _overlaps(component, lines):
                    match.found_files.add(changed.path)
                    match.matched_blocks.add((changed.path, index))
                    match.add(component.id, how)


def _sides(
    changed: ChangedFile, block: ChangedBlock, old_path: str
) -> list[tuple[str, tuple[int, int], str]]:
    sides = [(changed.path, block.new_lines, "diff_new_lines")]
    if block.old_lines:
        sides.append((old_path, block.old_lines, "diff_old_lines"))
    return sides


def _missing_components(
    request: ImpactRequest, matches: list[_SpaceTargets]
) -> list[dict[str, Any]]:
    found = set().union(*(match.found_components for match in matches)) if matches else set()
    return [
        {"space_id": None, "component": name, "not_found": True}
        for name in request.components or ()
        if name not in found
    ]


def _unmatched_input(
    request: ImpactRequest, changes: list[ChangedFile], matches: list[_SpaceTargets]
) -> dict[str, Any]:
    """Files and changed lines of the request that no examined space could account for."""
    found = set().union(*(match.found_files for match in matches)) if matches else set()
    indexed = set().union(*(match.indexed_paths for match in matches)) if matches else set()
    matched_blocks = (
        set().union(*(match.matched_blocks for match in matches)) if matches else set()
    )
    unmatched = [
        {"path": path, "reason": "not_in_knowledge_base"}
        for path in request.files or ()
        if path not in found
    ]
    outside: list[str] = []
    for changed in changes:
        if changed.path not in found:
            known = {changed.path, changed.old_path} & indexed
            if changed.binary:
                reason = "binary_file"
            else:
                reason = "no_component_at_changed_lines" if known else "not_in_knowledge_base"
            unmatched.append({"path": changed.path, "reason": reason})
        elif any((changed.path, index) not in matched_blocks for index in range(len(changed.blocks))):
            outside.append(changed.path)
    return {"unmatched_files": unmatched, "files_with_lines_outside_components": outside}


def _walk_callers(
    context: AnalysisContext, target_ids: list[str], max_depth: int
) -> dict[str, Any]:
    """Breadth first from the targets to their callers, keeping the way back to a target."""
    callers_of = context.flow_analyzer.callers_of
    towards_target: dict[str, str | None] = dict.fromkeys(target_ids)
    depths = dict.fromkeys(target_ids, 0)
    queue = deque(target_ids)
    depth_limit_reached = False
    while queue:
        component_id = queue.popleft()
        for caller in callers_of(component_id):
            if caller in depths:
                continue
            if depths[component_id] == max_depth:
                depth_limit_reached = True
                continue
            depths[caller] = depths[component_id] + 1
            towards_target[caller] = component_id
            queue.append(caller)

    flows = _entry_roots(context, target_ids)
    affected = []
    for component_id, depth in depths.items():
        if depth == 0:
            continue
        path = [component_id]
        while (next_hop := towards_target[path[-1]]) is not None:
            path.append(next_hop)
        affected.append(
            {
                "component": component_id,
                "depth": depth,
                "path": path,
                "flows": flows.get(component_id, []),
            }
        )
    return {"affected": affected, "depth_limit_reached": depth_limit_reached}


def _entry_roots(context: AnalysisContext, target_ids: list[str]) -> dict[str, list[str]]:
    """For every direct or indirect caller of the targets, the callerless ones that reach it."""
    analyzer = context.flow_analyzer
    ancestors = set(target_ids)
    queue = deque(target_ids)
    while queue:
        for caller in analyzer.callers_of(queue.popleft()):
            if caller not in ancestors:
                ancestors.add(caller)
                queue.append(caller)

    reached_from: dict[str, set[str]] = {
        component_id: {component_id}
        for component_id in ancestors
        if not analyzer.callers_of(component_id)
    }
    queue = deque(reached_from)
    while queue:
        component_id = queue.popleft()
        for callee in analyzer.callees_of(component_id):
            if callee not in ancestors:
                continue
            roots = reached_from.setdefault(callee, set())
            if not reached_from[component_id] <= roots:
                roots |= reached_from[component_id]
                queue.append(callee)
    return {component_id: sorted(roots) for component_id, roots in reached_from.items()}
