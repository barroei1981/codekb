"""Linking what a member names (a program, a copybook) to the component of that name.

A reference is resolved only when exactly one component answers to the name: no candidate
and several candidates are recorded, never guessed.
"""

from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, replace
from typing import Any, Literal

from ..core.logging_utils import get_logger
from ..core.models import Component, ParseResult
from ..parsers.base_parser import MEMBER_REFERENCE_KINDS
from .cobol_flow_support import COPYBOOK_PROVIDER, PROGRAM_PROVIDER
from .jcl_flow_support import (
    CATALOGED_PROCEDURE_PROVIDER,
    INCLUDE_PROVIDER,
    INSTREAM_PROCEDURE_PROVIDER,
)
from .namespace_provider import NamespaceProvider

logger = get_logger(__name__)

# Also the ParseResult.metadata key under which a tree parser leaves its references.
RECORDS_KEY = "member_references"
COUNTS_KEY = "member_reference_counts"

_NAMESPACES = {
    "exec_pgm": "program",
    "exec_proc": "procedure",
    "include": "include",
    "copy": "copybook",
}

PROVIDERS: list[NamespaceProvider] = [
    PROGRAM_PROVIDER,
    INSTREAM_PROCEDURE_PROVIDER,
    CATALOGED_PROCEDURE_PROVIDER,
    INCLUDE_PROVIDER,
    COPYBOOK_PROVIDER,
]


@dataclass(frozen=True)
class MemberReference:
    """One reference to a member; ``scope`` is the file it is written in."""

    source_id: str
    kind: str
    target_name: str
    line: int
    scope: str
    detail: dict[str, Any] | None


@dataclass(frozen=True)
class MemberResolution:
    status: Literal["resolved", "unresolved", "ambiguous"]
    target_ids: tuple[str, ...]
    reason: str | None


class MemberIndex:
    """The components of a space by namespace and name."""

    def __init__(
        self, components: Iterable[Component], providers: Sequence[NamespaceProvider]
    ) -> None:
        self._names: dict[tuple[str, str], set[str]] = {}
        self._scoped_names: dict[tuple[str, str, str], set[str]] = {}
        self._folders: dict[str, str] = {}
        for component in components:
            for provider in providers:
                if provider.decorator not in component.attributes.decorators:
                    continue
                self._folders[component.id] = component.file_path.parent.name.upper()
                for key in provider.keys(component):
                    if provider.scoped:
                        scoped_key = (provider.namespace, key, str(component.file_path))
                        self._scoped_names.setdefault(scoped_key, set()).add(component.id)
                    else:
                        self._names.setdefault((provider.namespace, key), set()).add(component.id)

    def candidates(self, namespace: str, name: str, scope: str | None = None) -> list[str]:
        """The components of the scope that answer to ``name``, else those of the space."""
        found = self._scoped_names.get((namespace, name, scope or ""))
        return sorted(found or self._names.get((namespace, name), ()))

    def in_folder(self, component_ids: list[str], folder: str) -> list[str]:
        return [
            component_id
            for component_id in component_ids
            if self._folders[component_id] == folder.upper()
        ]


def resolve(reference: MemberReference, index: MemberIndex) -> MemberResolution:
    detail = reference.detail or {}
    if reason := detail.get("unresolved_reason"):
        return MemberResolution("unresolved", (), reason)
    candidates = index.candidates(
        _NAMESPACES[reference.kind], reference.target_name, reference.scope
    )
    if library := detail.get("library"):
        candidates = index.in_folder(candidates, library) or candidates
    if not candidates:
        return MemberResolution("unresolved", (), "not_in_space")
    status = "resolved" if len(candidates) == 1 else "ambiguous"
    return MemberResolution(status, tuple(candidates), None)


def apply_member_references(
    components: Sequence[Component],
    call_graph: dict[str, list[Any]],
    references: Sequence[MemberReference],
    providers: Sequence[NamespaceProvider],
) -> tuple[list[dict[str, Any]], dict[str, dict[str, int]]]:
    """Resolve every reference, adding an edge to ``call_graph`` for each resolved one.

    Returns the records and, per kind with problems, the unresolved and ambiguous counts.
    """
    index = MemberIndex(components, providers)
    records: list[dict[str, Any]] = []
    counts: dict[str, dict[str, int]] = {}
    for reference in sorted(references, key=lambda item: (item.scope, item.line, item.kind)):
        resolution = resolve(reference, index)
        records.append(
            {
                "source_id": reference.source_id,
                "kind": reference.kind,
                "target_name": reference.target_name,
                "line": reference.line,
                "status": resolution.status,
                "target_ids": list(resolution.target_ids),
                "reason": resolution.reason,
                "detail": reference.detail,
            }
        )
        if resolution.status == "resolved":
            edges = call_graph.setdefault(reference.source_id, [])
            target_id = resolution.target_ids[0]
            if all(edge[0] != target_id for edge in edges):
                edges.append((target_id, reference.line))
        else:
            per_kind = counts.setdefault(reference.kind, {"unresolved": 0, "ambiguous": 0})
            per_kind[resolution.status] += 1
    return records, counts


def link_member_references(
    metadata: dict[str, Any],
    components: Sequence[Component],
    call_graph: dict[str, list[Any]],
    references: Sequence[MemberReference],
) -> None:
    """Add the references' edges and replace the records an earlier run left in ``metadata``."""
    metadata.pop(RECORDS_KEY, None)
    metadata.pop(COUNTS_KEY, None)
    if not references:
        return
    records, counts = apply_member_references(components, call_graph, references, PROVIDERS)
    metadata[RECORDS_KEY] = records
    metadata[COUNTS_KEY] = counts
    logger.info(f"member references: {len(records)} linked, problems by kind: {counts}")


def member_reference_statistics(metadata: dict[str, Any]) -> dict[str, Any]:
    """The space statistics of its member references; empty for a space with none."""
    if RECORDS_KEY not in metadata:
        return {}
    counts = metadata[COUNTS_KEY]
    return {
        "member_references": counts,
        "member_reference_problem_count": sum(sum(kind.values()) for kind in counts.values()),
    }


def member_references_of(results: Iterable[ParseResult]) -> list[MemberReference]:
    """The member references the parsers of these files found, in file order.

    Call it once the component ids are final, as a reference takes its source's id.
    """
    return [
        MemberReference(
            source_id=found.source.id,
            kind=found.kind,
            target_name=found.target,
            line=found.line,
            scope=str(found.source.file_path),
            detail=found.detail,
        )
        for result in results
        for found in (
            *result.metadata.get("references", []),
            *result.metadata.get(RECORDS_KEY, []),
        )
        if found.kind in MEMBER_REFERENCE_KINDS
    ]


def recorded_member_references(
    metadata: dict[str, Any], source_ids: Collection[str]
) -> list[MemberReference]:
    """The recorded references of components that were not parsed again, not yet scoped."""
    return [
        MemberReference(
            source_id=record["source_id"],
            kind=record["kind"],
            target_name=record["target_name"],
            line=record["line"],
            scope="",
            detail=record["detail"],
        )
        for record in metadata.get(RECORDS_KEY, [])
        if record["source_id"] in source_ids
    ]


def scoped_to(
    references: Iterable[MemberReference], components: Iterable[Component]
) -> list[MemberReference]:
    """The references whose source is among ``components``, scoped to the file it is now in."""
    files = {component.id: str(component.file_path) for component in components}
    return [
        replace(reference, scope=files[reference.source_id])
        for reference in references
        if reference.source_id in files
    ]
