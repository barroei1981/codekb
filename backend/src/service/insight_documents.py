"""Which documents describe which code, computed on query from names and routes.

Both links are matches of text, so each says what it rests on and whether it had other
candidates.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ..analysis.entry_point_rules import normalise_route, routes_of
from ..analysis.orchestrator import AnalysisContext
from ..core.logging_utils import get_logger
from ..core.models import Component, ComponentType, derive_display_name
from .errors import SourceNotAvailableError
from .insight_shared import components_by_path, find_components

if TYPE_CHECKING:
    from .codekb_service import CodeKBService

logger = get_logger(__name__)

_BACKTICKED = re.compile(r"`([^`\n]+)`")
_QUALIFIED_NAME = re.compile(r"[\w-]+(?:[./][\w-]+)+")
_DOCUMENT_TYPES = (ComponentType.DOCUMENT, ComponentType.API_SPEC)


@dataclass(frozen=True)
class DocumentLinks:
    items: list[dict[str, Any]]
    source_unavailable: bool


@dataclass(frozen=True)
class _Link:
    document: str
    code: str
    basis: str
    ambiguous: bool


class DocumentQueries:
    """Mixed into InsightQueries, which holds the facade and the cache."""

    _facade: "CodeKBService"

    def document_links(self, space_id: str, component: str) -> DocumentLinks | None:
        """The documents about a code component, or the code a document is about.

        ``component`` is an id, a display name or a file path. None when it names nothing.

        Raises:
            SpaceNotFoundError: If the space has no knowledge base.
        """
        started = time.perf_counter()
        context = self._facade._load_context(space_id)
        components = context.catalog.get_all_components()
        wanted = set(find_components(space_id, context, component))
        if not wanted:
            return None
        cached = self._cached(context, ("document_links",))
        if cached is None:
            cached = self._link_documents(space_id, context)
            if not cached[1]:
                self._store(context, ("document_links",), cached)
        links, unavailable = cached
        by_id = {each.id: each for each in components}
        paths = {
            each.id: path
            for path, in_file in components_by_path(context, components).items()
            for each in in_file
        }
        items = []
        for link in links:
            if link.code in wanted:
                other, kind = by_id[link.document], "mentioned_by"
            elif link.document in wanted:
                other, kind = by_id[link.code], "mentions"
            else:
                continue
            document = by_id[link.document]
            items.append(
                {
                    "document": other.id,
                    "kind": "implements_operation" if link.basis == "route_template_match" else kind,
                    "section": document.attributes.signature,
                    "file_path": paths[other.id],
                    "line_number": other.line_number,
                    "basis": link.basis,
                    "ambiguous": link.ambiguous,
                }
            )
        logger.info(
            "document links computed",
            extra={
                "space_id": space_id,
                "links": len(items),
                "duration_ms": round((time.perf_counter() - started) * 1000),
            },
        )
        return DocumentLinks(items, unavailable)

    def _link_documents(
        self, space_id: str, context: AnalysisContext
    ) -> tuple[list[_Link], bool]:
        components = context.catalog.get_all_components()
        by_path = components_by_path(context, components)
        files: dict[str, list[str] | None] = {}

        def lines_of(path: str) -> list[str]:
            if path not in files:
                try:
                    files[path] = self._facade.read_source(space_id, path).splitlines()
                except (SourceNotAvailableError, OSError, ValueError):
                    files[path] = None
            return files[path] or []

        links = _operation_links(by_path, lines_of) + _mention_links(by_path, lines_of)
        unread = [path for path, lines in files.items() if lines is None]
        if unread:
            logger.warning(
                "source not read for document links",
                extra={"space_id": space_id, "files": len(unread)},
            )
        return links, bool(unread)


def _operation_links(
    by_path: dict[str, list[Component]], lines_of: Callable[[str], list[str]]
) -> list[_Link]:
    operations: dict[tuple[str, str], list[str]] = {}
    for in_file in by_path.values():
        for component in in_file:
            if component.type is ComponentType.API_SPEC and component.parent_component:
                method, _, route = component.attributes.signature.partition(" ")
                operations.setdefault((method, normalise_route(route)), []).append(component.id)
    if not operations:
        return []
    handlers: dict[tuple[str, str], list[str]] = {}
    for path, in_file in by_path.items():
        for component in in_file:
            if component.type in (ComponentType.FUNCTION, ComponentType.METHOD):
                for key in routes_of(
                    component.language,
                    lines_of(path),
                    component.line_number,
                    component.get_simple_name(),
                ) if lines_of(path) else ():
                    handlers.setdefault(key, []).append(component.id)
    return [
        _Link(operation, handler, "route_template_match", len(handlers[key]) > 1)
        for key, operation_ids in operations.items()
        for operation in operation_ids
        for handler in handlers.get(key, ())
    ]


def _code_names(
    by_path: dict[str, list[Component]],
) -> tuple[dict[str, list[str]], dict[str, dict[str, list[str]]]]:
    """What a document can call code: a component by id or qualified name, or a module by file.

    Returns the components by name, and by module name the outermost components of each file.
    """
    names: dict[str, list[str]] = {}
    modules: dict[str, dict[str, list[str]]] = {}
    for path, in_file in by_path.items():
        code = [c for c in in_file if c.type not in _DOCUMENT_TYPES]
        if not code:
            continue
        stem = path.rsplit(".", 1)[0]
        outer = [c.id for c in code if not c.parent_component]
        for name in dict.fromkeys((path, stem, stem.replace("/", "."))):
            modules.setdefault(name, {})[path] = outer
        for component in code:
            label = derive_display_name(
                component.id, component.language, parent_component=component.parent_component
            )
            for name in dict.fromkeys((component.id, label)):
                names.setdefault(name, []).append(component.id)
    return names, modules


def _mention_links(
    by_path: dict[str, list[Component]], lines_of: Callable[[str], list[str]]
) -> list[_Link]:
    names, modules = _code_names(by_path)
    links: list[_Link] = []
    for path, in_file in by_path.items():
        sections = [c for c in in_file if c.type is ComponentType.DOCUMENT]
        with_parts = {c.parent_component for c in sections}
        for section in sections:
            if section.id in with_parts:
                continue
            text = "\n".join(lines_of(path)[section.line_number - 1 : section.end_line_number])
            tokens = {token.strip().removesuffix("()") for token in _BACKTICKED.findall(text)}
            tokens.update(_QUALIFIED_NAME.findall(text))
            found: dict[str, tuple[str, bool]] = {}
            for token in sorted(tokens):
                named = names.get(token, [])
                for code_id in named:
                    found[code_id] = ("name_mention", len(named) > 1)
                files = modules.get(token, {})
                for code_id in (i for outer in files.values() for i in outer):
                    found.setdefault(code_id, ("module_mention", len(files) > 1))
            links.extend(
                _Link(section.id, code_id, basis, ambiguous)
                for code_id, (basis, ambiguous) in found.items()
            )
    return links
