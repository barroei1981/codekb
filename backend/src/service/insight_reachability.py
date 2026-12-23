"""Which components nothing reaches, and which tests reach which, over the stored call graph.

Both are claims of absence over inferred links, so each answer says where it may be wrong.
"""

from __future__ import annotations

import re
import time
from collections import Counter, deque
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ..analysis.entry_point_rules import FRAMEWORK_RULE_LANGUAGES, TEST, classify_entry_points
from ..analysis.orchestrator import AnalysisContext
from ..core.config import get_config
from ..core.logging_utils import get_logger
from ..core.models import Component, ComponentType, Visibility
from ..core.path_patterns import IgnorePatternSet
from ..flow.flow_language import flow_language
from .errors import SourceNotAvailableError
from .insight_shared import LINK_BASIS, components_by_path, components_with_shared_names

if TYPE_CHECKING:
    from .codekb_service import CodeKBService

logger = get_logger(__name__)

DEFAULT_LIMIT = 2000
_CALLABLE_TYPES = (ComponentType.FUNCTION, ComponentType.METHOD, ComponentType.CONSTRUCTOR)
# Being called by nothing is normal in these: definitions, job steps and fall-through paragraphs.
_NOT_EVALUATED = frozenset({"sql", "terraform", "cloudformation", "jcl", "cobol"})
_TEST_DIRECTORY_PATTERNS = ("test/", "tests/", "__tests__/")
_IDENTIFIER = re.compile(r"[A-Za-z_]\w*")


@dataclass(frozen=True)
class Unreachable:
    items: list[dict[str, Any]]
    truncated: bool
    source_unavailable: bool
    not_evaluated: list[str]


@dataclass
class _EntryPoints:
    kinds: dict[str, str]
    relative_paths: dict[str, str]
    unread: set[str]
    mentions: Counter


class ReachabilityQueries:
    """Mixed into InsightQueries, which holds the facade and the cache lock."""

    _facade: "CodeKBService"

    def unreachable(self, space_id: str, limit: int = DEFAULT_LIMIT) -> Unreachable:
        """Callables no entry point leads to.

        Raises:
            SpaceNotFoundError: If the space has no knowledge base.
        """
        started = time.perf_counter()
        context = self._facade._load_context(space_id)
        result = self._cached(context, ("unreachable",))
        hit = result is not None
        if result is None:
            result = self._find_unreachable(space_id, context)
            if not result.source_unavailable:
                self._store(context, ("unreachable",), result)
        logger.info(
            "unreachable computed",
            extra={
                "space_id": space_id,
                "unreachable": len(result.items),
                "duration_ms": round((time.perf_counter() - started) * 1000),
                "cache_hit": hit,
            },
        )
        return Unreachable(
            result.items[:limit],
            len(result.items) > limit,
            result.source_unavailable,
            result.not_evaluated,
        )

    def test_coverage(self, space_id: str) -> dict[str, Any]:
        """The tests that lead to each callable, and the callables none leads to.

        Raises:
            SpaceNotFoundError: If the space has no knowledge base.
        """
        started = time.perf_counter()
        context = self._facade._load_context(space_id)
        max_depth = int(get_config("insight.coverage_max_depth"))
        report = self._cached(context, ("coverage", max_depth))
        hit = report is not None
        if report is None:
            report = self._map_tests(space_id, context, max_depth)
            if not report["source_unavailable"]:
                self._store(context, ("coverage", max_depth), report)
        excluded = self._excluded_test_patterns(space_id)
        reason = None
        if not report["tests_indexed"]:
            reason = (
                "test files are excluded by the space's patterns "
                f"({', '.join(excluded)}); add '!**/tests/**' to .codekbignore to index them"
                if excluded
                else "no test was found in the indexed files"
            )
        logger.info(
            "coverage computed",
            extra={
                "space_id": space_id,
                "covered": len(report["covered"]),
                "uncovered": len(report["uncovered"]),
                "duration_ms": round((time.perf_counter() - started) * 1000),
                "cache_hit": hit,
            },
        )
        return {**report, "reason": reason, "excluded_test_patterns": excluded}

    def _excluded_test_patterns(self, space_id: str) -> list[str]:
        """The test directory patterns that still keep files out of this space's index."""
        status = self._facade.read_status(space_id) or {}
        rules = IgnorePatternSet(
            deployment=status.get("exclude_patterns", get_config("analysis.exclude_patterns", [])),
            repository=status.get("repository_ignore_patterns", []),
            space=status.get("space_ignore_patterns", []),
        )
        return [
            pattern
            for pattern in _TEST_DIRECTORY_PATTERNS
            if rules.decide(f"any/{pattern}probe.py", is_dir=False)
        ]

    def _entry_points(
        self, space_id: str, context: AnalysisContext, components: list[Component]
    ) -> _EntryPoints:
        found = _EntryPoints({}, {}, set(), Counter())
        for path, in_file in components_by_path(context, components).items():
            found.relative_paths.update({component.id: path for component in in_file})
            try:
                lines = self._facade.read_source(space_id, path).splitlines()
            except (SourceNotAvailableError, OSError, ValueError):
                lines = []
                found.unread.update(component.id for component in in_file)
            found.mentions.update(_IDENTIFIER.findall("\n".join(lines)))
            found.kinds.update(classify_entry_points(in_file[0].language, lines, in_file))
        if found.unread:
            logger.warning(
                "source not read for insight",
                extra={"space_id": space_id, "components": len(found.unread)},
            )
        return found

    def _find_unreachable(self, space_id: str, context: AnalysisContext) -> Unreachable:
        components = context.catalog.get_all_components()
        entries = self._entry_points(space_id, context, components)
        analyzer = context.flow_analyzer
        children = _constructors_by_class(components)
        reached = _walk(entries.kinds, lambda i: [*analyzer.callees_of(i), *children.get(i, ())])

        shared = components_with_shared_names(context)
        definitions = Counter(component.get_simple_name() for component in components)
        items = []
        for component in components:
            if component.type not in _CALLABLE_TYPES or component.id in reached:
                continue
            if component.language in _NOT_EVALUATED:
                continue
            callers = analyzer.callers_of(component.id)
            item = {
                "component": component.id,
                "file_path": entries.relative_paths[component.id],
                "line_number": component.line_number,
                "reason": "only_unreachable_callers" if callers else "no_callers",
                "link_basis": LINK_BASIS,
                "caveats": _caveats(component, entries, shared, definitions),
            }
            if callers:
                item["callers"] = callers
            items.append(item)
        items.sort(key=lambda item: (item["file_path"], item["line_number"]))
        return Unreachable(
            items,
            False,
            bool(entries.unread),
            sorted({c.language for c in components} & _NOT_EVALUATED),
        )

    def _map_tests(
        self, space_id: str, context: AnalysisContext, max_depth: int
    ) -> dict[str, Any]:
        components = context.catalog.get_all_components()
        entries = self._entry_points(space_id, context, components)
        analyzer = context.flow_analyzer
        callables = {
            c.id
            for c in components
            if c.type in _CALLABLE_TYPES and c.language not in _NOT_EVALUATED
        }
        tests = sorted(i for i, kind in entries.kinds.items() if kind == TEST and i in callables)
        children = _constructors_by_class(components)
        covered: dict[str, list[str]] = {}
        for test_id in tests:
            reached = _walk(
                [test_id],
                lambda i: [*analyzer.callees_of(i), *children.get(i, ())],
                max_depth,
            )
            for component_id in reached & callables - set(tests):
                covered.setdefault(component_id, []).append(test_id)
        return {
            "covered": dict(sorted(covered.items())),
            "uncovered": sorted(callables - set(tests) - set(covered)),
            "tests_indexed": bool(tests),
            "link_basis": LINK_BASIS,
            "source_unavailable": bool(entries.unread),
            "not_evaluated_languages": sorted({c.language for c in components} & _NOT_EVALUATED),
            "limitations": [
                "Covered means a test leads there in the inferred call graph; no test was run.",
                "Uncovered does not prove untested: calls the graph does not follow are missing.",
                f"Each test is followed {max_depth} calls deep.",
            ],
        }


def _constructors_by_class(components: Iterable[Component]) -> dict[str, list[str]]:
    """What creating a class runs; a call to a class names the class, not its constructor."""
    constructors: dict[str, list[str]] = {}
    for component in components:
        if component.parent_component and (
            component.type is ComponentType.CONSTRUCTOR
            or component.get_simple_name() in ("__init__", "initialize", "constructor")
        ):
            constructors.setdefault(component.parent_component, []).append(component.id)
    return constructors


def _walk(starts: Iterable[str], next_of, max_depth: int | None = None) -> set[str]:
    depths = dict.fromkeys(starts, 0)
    queue = deque(depths)
    while queue:
        component_id = queue.popleft()
        if depths[component_id] == max_depth:
            continue
        for following in next_of(component_id):
            if following not in depths:
                depths[following] = depths[component_id] + 1
                queue.append(following)
    return set(depths)


def _caveats(
    component: Component, entries: _EntryPoints, shared: set[str], definitions: Counter
) -> list[str]:
    """Why this item in particular may be in use after all."""
    language = flow_language(component.language)
    name = component.get_simple_name()
    applies = {
        "source_not_read": component.id in entries.unread,
        "shared_name": component.id in shared,
        "public_method": component.type is ComponentType.METHOD
        and component.attributes.visibility is Visibility.PUBLIC,
        "no_framework_rules": language not in FRAMEWORK_RULE_LANGUAGES,
        # The name is written more often than it is defined: it may be passed or called unseen.
        "name_mentioned_elsewhere": entries.mentions[name] > definitions[name],
    }
    return [caveat for caveat, holds in applies.items() if holds]
