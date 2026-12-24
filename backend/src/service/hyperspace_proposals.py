"""Proposes hyperspaces for spaces that a shared library or a service call connects.

A daily job reads each space's source. Both kinds of evidence are matches of text: a package
name in two manifests, or a URL path in one space that fits a route of another. Each entry says
which it is and whether other spaces fitted too.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from ..analysis.entry_point_rules import normalise_route, routes_of
from ..authz import hyperspace as hyperspace_authz
from ..authz import repo_access
from ..authz.errors import HyperspaceAccessDenied
from ..core.config import get_config, require_config
from ..core.models import ComponentType
from .errors import SpaceNotFoundError
from .hyperspaces import QUERYABLE_STATUSES
from .insight_shared import components_by_path
from .manifest_names import is_manifest, published_and_required

if TYPE_CHECKING:
    from ..authz.context import AuthContext
    from ..persistence.conditional_store import ConditionalObjectStore
    from .codekb_service import CodeKBService

logger = logging.getLogger(__name__)

PREFIX = "proposals/"
_ID = re.compile(r"[0-9a-f]{16}")
_URL = re.compile(r"""https?://[^\s'"`<>\\]+""")
_SKIPPED_DIRECTORIES = frozenset(
    {".git", "node_modules", "vendor", "dist", "build", "test", "tests", "__tests__"}
)
_SOURCE_SUFFIXES = frozenset(
    {".py", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".vue", ".java", ".kt", ".scala",
     ".groovy", ".go", ".rs", ".cs", ".php", ".rb", ".swift", ".m", ".dart", ".c", ".cpp", ".h"}
)
# A path made only of these says nothing about which service is meant.
_GENERIC_SEGMENTS = frozenset(
    {"{}", "api", "v1", "v2", "v3", "health", "healthz", "status", "ping", "metrics"}
)
_MAX_FILE_BYTES = 1_000_000
_MAX_EVIDENCE = 50


class ProposalNotFound(Exception):
    """No open proposal has that id."""


class ProposalAlreadyDecided(Exception):
    """Another caller decided the proposal first."""


@dataclass
class _Space:
    space_id: str
    published: set[str] = field(default_factory=set)
    required: set[str] = field(default_factory=set)
    requiring_file: dict[str, str] = field(default_factory=dict)
    routes: set[tuple[str, str]] = field(default_factory=set)
    urls: list[tuple[str, str]] = field(default_factory=list)  # (url, file)


def _source_files(root: Path, limit: int) -> Iterator[tuple[str, Path]]:
    """Manifests and source files under ``root``; links are not followed."""
    count = 0
    for directory, names, files in os.walk(root):
        names[:] = sorted(n for n in names if n not in _SKIPPED_DIRECTORIES)
        for name in sorted(files):
            path = Path(directory) / name
            relative = path.relative_to(root).as_posix()
            if not (is_manifest(relative) or path.suffix in _SOURCE_SUFFIXES):
                continue
            if path.is_symlink() or path.stat().st_size > _MAX_FILE_BYTES:
                continue
            yield relative, path
            count += 1
            if count >= limit:
                return


def _without_secrets(url: str) -> str:
    """Scheme, host and path: user info and the query can hold credentials."""
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc.rsplit('@', 1)[-1]}{parts.path}"


def _fits(url_path: str, route: str) -> bool:
    path_segments, route_segments = url_path.split("/"), route.split("/")
    return len(path_segments) == len(route_segments) and all(
        expected in ("{}", actual) for actual, expected in zip(path_segments, route_segments)
    )


def _specific(route: str) -> bool:
    return any(segment and segment not in _GENERIC_SEGMENTS for segment in route.split("/"))


def _edges(spaces: list[_Space]) -> list[dict[str, Any]]:
    edges: dict[tuple, dict[str, Any]] = {}
    for consumer in spaces:
        for name in sorted(consumer.required):
            publishers = [
                s for s in spaces if s is not consumer and name in s.published
            ]
            for publisher in publishers:
                edges[(consumer.space_id, publisher.space_id, name)] = {
                    "kind": "shared_library",
                    "from_space": consumer.space_id,
                    "to_space": publisher.space_id,
                    "detail": name,
                    "file_path": consumer.requiring_file[name],
                    "basis": "manifest_name",
                    "ambiguous": len(publishers) > 1,
                }
        for url, file_path in consumer.urls:
            path = normalise_route(urlsplit(url).path)
            # A route the space serves itself is most likely what its own URL means.
            if any(_fits(path, route) for _, route in consumer.routes):
                continue
            matches = [
                (space, method, route)
                for space in spaces
                if space is not consumer
                for method, route in sorted(space.routes)
                if _specific(route) and _fits(path, route)
            ]
            servers = {space.space_id for space, _, _ in matches}
            for space, method, route in matches:
                edges.setdefault(
                    (consumer.space_id, space.space_id, url),
                    {
                        "kind": "service_call",
                        "from_space": consumer.space_id,
                        "to_space": space.space_id,
                        "detail": f'{method} {route} matched by "{url}"',
                        "file_path": file_path,
                        "basis": "url_path_match_heuristic",
                        "ambiguous": len(servers) > 1,
                    },
                )
    return list(edges.values())


def _groups(edges: list[dict[str, Any]], max_members: int) -> list[list[str]]:
    """Connected spaces, joining the best supported pairs first and never past the limit."""
    weights: dict[tuple[str, str], int] = {}
    for edge in edges:
        pair = tuple(sorted((edge["from_space"], edge["to_space"])))
        weights[pair] = weights.get(pair, 0) + 1
    group_of: dict[str, set[str]] = {}
    for first, second in sorted(weights, key=lambda pair: (-weights[pair], pair)):
        joined = group_of.get(first, {first}) | group_of.get(second, {second})
        if len(joined) <= max_members:
            for space_id in joined:
                group_of[space_id] = joined
    return sorted({tuple(sorted(group)) for group in group_of.values()})


class HyperspaceProposals:
    """Finds, lists and decides hyperspace proposals."""

    def __init__(self, facade: "CodeKBService") -> None:
        self._facade = facade

    @property
    def _store(self) -> "ConditionalObjectStore":
        return self._facade.space_lock.store

    def run_daily(self, deadline: float) -> int:
        """Read the spaces until ``deadline`` (monotonic) and write what connects them.

        Returns the number of proposals written. A run cut short removes nothing, since what it
        did not read may still support an earlier proposal.
        """
        started = time.monotonic()
        space_ids = sorted(
            space["space_id"]
            for space in self._facade.list_spaces()
            if space.get("status", "READY") in QUERYABLE_STATUSES
        )
        spaces, complete = [], True
        for space_id in space_ids:
            if time.monotonic() >= deadline:
                complete = False
                break
            try:
                spaces.append(self._read_space(space_id))
            except Exception:
                complete = False
                logger.warning("proposals: space not read", extra={"space_id": space_id})
        edges = _edges(spaces)
        existing = {
            tuple(sorted(h.get("space_ids") or [])) for h in self._facade.list_hyperspaces()
        }
        kept: set[str] = set()
        written = 0
        for members in _groups(edges, int(require_config("proposals.max_members"))):
            if members in existing:
                continue
            proposal_id = hashlib.sha256(",".join(members).encode()).hexdigest()[:16]
            kept.add(proposal_id)
            evidence = [
                e for e in edges if e["from_space"] in members and e["to_space"] in members
            ][:_MAX_EVIDENCE]
            written += self._write(proposal_id, list(members), evidence)
        self._remove_unsupported(kept, set(space_ids), complete)
        logger.info(
            "proposals computed",
            extra={
                "spaces": len(spaces),
                "edges": len(edges),
                "written": written,
                "complete": complete,
                "duration_ms": round((time.monotonic() - started) * 1000),
            },
        )
        return written

    def _read_space(self, space_id: str) -> _Space:
        space = _Space(space_id)
        root = Path(self._facade.ensure_source_local(space_id))
        context = self._facade._load_context(space_id)
        handlers = components_by_path(context, context.catalog.get_all_components())
        limit = int(require_config("proposals.max_files_per_space"))
        manifests: dict[str, str] = {}
        for relative, path in _source_files(root, limit):
            text = path.read_text(errors="replace")
            if is_manifest(relative):
                manifests[relative] = text
                continue
            space.urls.extend(
                (_without_secrets(url), relative) for url in _URL.findall(text)
            )
            lines = text.splitlines()
            for component in handlers.get(relative, ()):
                if component.type in (ComponentType.FUNCTION, ComponentType.METHOD):
                    space.routes.update(
                        routes_of(
                            component.language,
                            lines,
                            component.line_number,
                            component.get_simple_name(),
                        )
                    )
        space.published, space.required = published_and_required(manifests)
        for relative, text in manifests.items():
            for name in published_and_required({relative: text})[1]:
                space.requiring_file.setdefault(name, relative)
        return space

    def _write(self, proposal_id: str, members: list[str], evidence: list[dict]) -> int:
        key = f"{PREFIX}{proposal_id}.json"
        now = datetime.now(timezone.utc).isoformat()
        body = {
            "schema_version": 1,
            "proposal_id": proposal_id,
            "space_ids": members,
            "evidence": evidence,
            "state": "open",
            "computed_at": now,
            "updated_at": now,
            "accepted_hyperspace_id": None,
            "decided_by_sub": None,
        }
        if self._store.create_json(key, body) is not None:
            return 1
        stored = self._store.read_json(key)
        if stored is None or stored[0]["state"] != "open":
            return 0
        body["computed_at"] = stored[0].get("computed_at", now)
        return int(self._store.replace_json(key, body, stored[1]) is not None)

    def _stored(self) -> Iterator[tuple[str, dict[str, Any], str]]:
        for key in self._store.list_keys(PREFIX):
            if stored := self._store.read_json(key):
                yield key, stored[0], stored[1]

    def _remove_unsupported(self, kept: set[str], space_ids: set[str], complete: bool) -> None:
        for key, body, etag in self._stored():
            if body["state"] != "open":
                continue
            member_gone = not set(body["space_ids"]) <= space_ids
            if member_gone or (complete and body["proposal_id"] not in kept):
                self._store.delete_if_match(key, etag)

    def _may_read(self, context: "AuthContext | None", space_id: str) -> bool:
        record = self._facade.read_status(space_id)
        return record is not None and (
            context is None or repo_access.can_read_bool(context, record)
        )

    def list_visible(self, context: "AuthContext | None") -> list[dict[str, Any]]:
        """Open proposals whose every member exists and, with authz on, the caller may read."""
        return [
            {
                "proposal_id": body["proposal_id"],
                "spaces": body["space_ids"],
                "evidence": body["evidence"],
            }
            for _, body, _ in self._stored()
            if body["state"] == "open"
            and all(self._may_read(context, s) for s in body["space_ids"])
        ]

    def _decidable(
        self, proposal_id: str, context: "AuthContext | None"
    ) -> tuple[str, dict[str, Any], str]:
        """The open proposal, once the caller may read every member today."""
        key = f"{PREFIX}{proposal_id}.json"
        stored = self._store.read_json(key) if _ID.fullmatch(proposal_id) else None
        if stored is None or stored[0]["state"] != "open":
            raise ProposalNotFound(proposal_id)
        body, etag = stored
        if context is None:
            return key, body, etag
        records = [self._facade.read_status(space_id) for space_id in body["space_ids"]]
        if None in records:
            raise SpaceNotFoundError("a member of the proposal")
        try:
            hyperspace_authz.check_read(
                context,
                [{**record, "space_id": s} for record, s in zip(records, body["space_ids"])],
            )
        except HyperspaceAccessDenied as error:
            # The proposal was not shown to this caller, so its members are not named either.
            raise HyperspaceAccessDenied(str(error)) from None
        return key, body, etag

    def _claim(self, key: str, body: dict, etag: str, state: str, subject: str | None) -> str:
        decided = {
            **body,
            "state": state,
            "decided_by_sub": subject,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        claimed = self._store.replace_json(key, decided, etag)
        if claimed is None:
            raise ProposalAlreadyDecided(key)
        return claimed

    def accept(
        self,
        proposal_id: str,
        name: str | None,
        user: Any,
        context: "AuthContext | None",
    ) -> dict[str, Any]:
        """Create the proposed hyperspace with the caller as owner.

        The proposal is claimed before anything is created, so a second accept creates nothing,
        and it is opened again when creation fails.
        """
        key, body, etag = self._decidable(proposal_id, context)
        members = body["space_ids"]
        claimed = self._claim(key, body, etag, "accepted", user.sub)
        try:
            created = self._facade.create_hyperspace(
                name or f"{members[0]} + {len(members) - 1} more",
                members,
                created_by=user.email,
                created_by_sub=user.sub,
            )
        except Exception:
            self._store.replace_json(key, body, claimed)
            raise
        self._store.replace_json(
            key,
            {
                **body,
                "state": "accepted",
                "decided_by_sub": user.sub,
                "accepted_hyperspace_id": created["hyperspace_id"],
                "updated_at": datetime.now(timezone.utc).isoformat(),
            },
            claimed,
        )
        return created

    def dismiss(
        self, proposal_id: str, user: Any, context: "AuthContext | None" = None
    ) -> None:
        key, body, etag = self._decidable(proposal_id, context)
        self._claim(key, body, etag, "dismissed", getattr(user, "sub", None))


@dataclass(frozen=True)
class _JobOutcome:
    proposals: int

    def to_json(self) -> dict[str, int]:
        return {"proposals": self.proposals}


def run_scheduled(service: "CodeKBService") -> _JobOutcome:
    """One daily run, bounded by proposals.max_run_seconds."""
    deadline = time.monotonic() + float(get_config("proposals.max_run_seconds"))
    return _JobOutcome(service.proposals.run_daily(deadline))
