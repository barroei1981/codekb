"""Hyperspaces: a named group of spaces, stored as a config object in S3."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from ..core.logging_utils import get_logger
from ..persistence.knowledge_base_manager import KnowledgeBaseManager
from .errors import HyperspaceNotFoundError, ServiceError, SpaceNotFoundError
from .source_provider import SourceCodeProvider
from .space_ids import _slugify_to_space_id

if TYPE_CHECKING:
    from .codekb_service import CodeKBService

logger = get_logger(__name__)

# Chat, all-spaces scope and hyperspaces use these; a failed refresh keeps the last indexed snapshot.
QUERYABLE_STATUSES = frozenset({"READY", "REFRESH_FAILED", "STOPPED"})


class Hyperspaces:
    """Lists, reads, creates, updates and deletes hyperspaces and enriches them with member status."""

    def __init__(
        self,
        facade: "CodeKBService",
        kb_manager: KnowledgeBaseManager,
        source_provider: SourceCodeProvider,
    ) -> None:
        self._facade = facade
        self.kb_manager = kb_manager
        self.source_provider = source_provider

    def hyperspace_s3_key(self, hyperspace_id: str) -> str:
        return f"hyperspaces/{hyperspace_id}/config.json"

    def list_hyperspaces(
        self, *, status_sink: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        """List all hyperspaces from S3, enriched with member-space status.

        ``status_sink`` (optional): receives the member ``space_id ->
        status.json`` map fetched here in parallel, so the authz layer can
        annotate inaccessible members without re-reading each status from S3.

        The naive implementation did one ``GetObject`` per hyperspace and
        one more per member space inside ``_enrich_hyperspace``, all
        sequential — O(hyperspaces × members). We flatten that:

        1. Read every hyperspace config in parallel.
        2. Collect the union of member ``space_id`` values across all
           hyperspaces and fetch their statuses in parallel (deduped).
        3. Stitch the cached statuses into each hyperspace.
        """
        import concurrent.futures
        import time

        bucket = self.kb_manager._get_s3_bucket()
        logger.debug(f"s3.list_objects_v2: s3://{bucket}/hyperspaces/ (delimiter=/)")

        paginator = self.kb_manager.s3_client.get_paginator("list_objects_v2")
        hs_ids: list[str] = []
        for page in paginator.paginate(Bucket=bucket, Prefix="hyperspaces/", Delimiter="/"):
            for prefix in page.get("CommonPrefixes", []) or []:
                hs_ids.append(prefix["Prefix"].split("/")[1])
        logger.debug(f"s3.list_objects_v2 returned {len(hs_ids)} hyperspace prefix(es)")

        if not hs_ids:
            return []

        t0 = time.perf_counter()

        # 1. Parallel fetch of hyperspace configs.
        hs_workers = min(32, max(4, len(hs_ids)))
        with concurrent.futures.ThreadPoolExecutor(max_workers=hs_workers) as ex:
            configs = list(ex.map(self.read_hyperspace, hs_ids))

        # 2. Unique member space_ids referenced across all configs.
        unique_space_ids: list[str] = []
        seen: set[str] = set()
        for cfg in configs:
            if not cfg:
                continue
            for sid in cfg.get("space_ids", []) or []:
                if sid not in seen:
                    seen.add(sid)
                    unique_space_ids.append(sid)

        # Parallel fetch of member statuses (deduped).
        status_by_id: dict[str, dict[str, Any] | None] = {}
        if unique_space_ids:
            status_workers = min(32, max(4, len(unique_space_ids)))
            with concurrent.futures.ThreadPoolExecutor(max_workers=status_workers) as ex:
                statuses = list(ex.map(self._facade._read_status, unique_space_ids))
            status_by_id = dict(zip(unique_space_ids, statuses))

        # 3. Enrich each hyperspace from the in-memory status cache.
        results: list[dict[str, Any]] = []
        for cfg in configs:
            if cfg:
                results.append(self._enrich_hyperspace_with_cache(cfg, status_by_id))

        if status_sink is not None:
            status_sink.update(status_by_id)

        logger.debug(
            f"list_hyperspaces: {len(results)} hyperspace(s), "
            f"{len(unique_space_ids)} unique member space(s) in "
            f"{(time.perf_counter() - t0) * 1000:.0f}ms"
        )
        return results

    def read_hyperspace(self, hyperspace_id: str) -> dict[str, Any] | None:
        cfg, _etag = self._facade._read_hyperspace_with_etag(hyperspace_id)
        return cfg

    def read_hyperspace_with_etag(
        self, hyperspace_id: str
    ) -> tuple[dict[str, Any] | None, str | None]:
        """Read a hyperspace config.json plus its S3 ETag, for a conditional claim."""
        bucket = self.kb_manager._get_s3_bucket()
        key = self._facade._hyperspace_s3_key(hyperspace_id)
        logger.debug(f"s3.get_object hyperspace: s3://{bucket}/{key}")
        try:
            resp = self.kb_manager.s3_client.get_object(Bucket=bucket, Key=key)
            return json.loads(resp["Body"].read().decode("utf-8")), resp.get("ETag")
        except Exception as e:
            logger.debug(f"s3.get_object hyperspace miss or failure s3://{bucket}/{key}: {e}")
            return None, None

    def _enrich_hyperspace(
        self, cfg: dict[str, Any], *, status_sink: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Attach member-space status and derived invalid/missing flags.

        Single-hyperspace path. Fetches each member's status.json
        individually in parallel — fine for ``get_hyperspace`` /
        ``update_hyperspace`` which only work on one hyperspace at a time.
        For the bulk ``list_hyperspaces`` path, we pre-fetch statuses once
        across all hyperspaces and use ``_enrich_hyperspace_with_cache``
        to avoid redundant reads. ``status_sink`` lets the authz layer reuse
        the fetched statuses instead of re-reading them per member.
        """
        import concurrent.futures

        space_ids = list(cfg.get("space_ids", []) or [])
        status_by_id: dict[str, dict[str, Any] | None] = {}
        if space_ids:
            max_workers = min(32, max(4, len(space_ids)))
            with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as ex:
                statuses = list(ex.map(self._facade._read_status, space_ids))
            status_by_id = dict(zip(space_ids, statuses))
        if status_sink is not None:
            status_sink.update(status_by_id)
        return self._enrich_hyperspace_with_cache(cfg, status_by_id)

    def _enrich_hyperspace_with_cache(
        self,
        cfg: dict[str, Any],
        status_by_id: dict[str, dict[str, Any] | None],
    ) -> dict[str, Any]:
        """Enrich a hyperspace from a pre-fetched status cache.

        ``status_by_id`` maps ``space_id -> status.json contents`` (or
        ``None`` if missing). Any member ``space_id`` not in the cache is
        treated as missing.
        """
        spaces_info: list[dict[str, Any]] = []
        missing: list[str] = []
        for sid in cfg.get("space_ids", []) or []:
            status = status_by_id.get(sid)
            if status is None:
                missing.append(sid)
            spaces_info.append(
                {
                    "space_id": sid,
                    "status": status.get("status", "UNKNOWN") if status else "MISSING",
                    "space_name": status.get("space_name") if status else None,
                    "component_count": status.get("component_count") if status else None,
                }
            )
        cfg["spaces"] = spaces_info
        # Union of persisted and freshly-detected missing ids — covers
        # hyperspaces created before the invalidation logic was in place.
        persisted_missing = cfg.get("missing_space_ids", []) or []
        cfg["missing_space_ids"] = list(dict.fromkeys([*persisted_missing, *missing]))
        cfg["invalid"] = bool(cfg.get("invalid")) or bool(cfg["missing_space_ids"])
        cfg["overview_staleness"] = self._compute_overview_staleness(cfg, status_by_id)
        return cfg

    def _compute_overview_staleness(
        self,
        cfg: dict[str, Any],
        status_by_id: dict[str, dict[str, Any] | None],
    ) -> dict[str, Any]:
        """Per-member staleness of the hyperspace overview, computed on read.

        Compares the provenance snapshot captured at synthesis against the
        current member statuses (already fetched for enrichment, so this is
        cheap). Git members drift when their indexed commit changes; zip members
        have no commit (immutable source) and can only change via a membership
        swap, surfaced as member_added / member_removed. Returns
        ``{"stale": bool, "reasons": [{space_id, space_name, reason, ...}]}``.
        """
        docs = cfg.get("hyperspace_overview_docs") or []
        snapshot = cfg.get("overview_member_snapshot")
        # No overview yet, or generated without a snapshot: nothing to compare.
        if not docs or snapshot is None:
            return {"stale": False, "reasons": []}

        snap_by_id = {e.get("space_id"): e for e in snapshot}
        current_ids = list(cfg.get("space_ids") or [])
        current_set = set(current_ids)
        reasons: list[dict[str, Any]] = []

        for sid in current_ids:
            st = status_by_id.get(sid)
            snap = snap_by_id.get(sid)
            name = (st.get("space_name") if st else None) or (
                snap.get("space_name") if snap else None
            )
            if snap is None:
                reasons.append({"space_id": sid, "space_name": name, "reason": "member_added"})
                continue
            if st is None:
                reasons.append({"space_id": sid, "space_name": name, "reason": "space_missing"})
                continue
            if st.get("status") != "READY":
                reasons.append({"space_id": sid, "space_name": name, "reason": "not_ready"})
                continue
            cur_commit = st.get("git_commit_hash")
            snap_commit = snap.get("git_commit_hash")
            # Zip members have no commit on either side → never code-stale.
            if (cur_commit or snap_commit) and cur_commit != snap_commit:
                reasons.append(
                    {
                        "space_id": sid,
                        "space_name": name,
                        "reason": "code_changed",
                        "from_commit": snap_commit,
                        "to_commit": cur_commit,
                    }
                )

        for sid, snap in snap_by_id.items():
            if sid not in current_set:
                reasons.append(
                    {
                        "space_id": sid,
                        "space_name": snap.get("space_name"),
                        "reason": "member_removed",
                    }
                )

        return {"stale": len(reasons) > 0, "reasons": reasons}

    def _validate_hyperspace_members(self, space_ids: list[str]) -> None:
        """Members must number 1..MEMBER_CAP and each exist and be READY."""
        from ..authz.hyperspace import MEMBER_CAP

        if len(space_ids) < 1:
            raise ServiceError("A hyperspace requires at least 1 space.")
        if len(space_ids) > MEMBER_CAP:
            raise ServiceError(f"A hyperspace can have at most {MEMBER_CAP} spaces.")
        for sid in space_ids:
            status = self._facade._read_status(sid)
            if not status:
                raise SpaceNotFoundError(sid)
            if status.get("status") not in QUERYABLE_STATUSES:
                raise ServiceError(f"Space '{sid}' is not READY (status: {status.get('status')}).")

    def create_hyperspace(
        self,
        name: str,
        space_ids: list[str],
        created_by: str | None = None,
        created_by_sub: str | None = None,
    ) -> dict[str, Any]:
        """Create a hyperspace (named group of 1 or more spaces).

        ``created_by_sub`` is the caller's immutable subject, stored so later
        owner checks (update / delete) don't depend on a mutable email.
        """
        self._validate_hyperspace_members(space_ids)

        hyperspace_id = _slugify_to_space_id(name)
        config: dict[str, Any] = {
            "hyperspace_id": hyperspace_id,
            "name": name,
            "space_ids": space_ids,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        if created_by:
            config["created_by"] = created_by
        if created_by_sub:
            config["created_by_sub"] = created_by_sub
        bucket = self.kb_manager._get_s3_bucket()
        self.kb_manager.s3_client.put_object(
            Bucket=bucket,
            Key=self._facade._hyperspace_s3_key(hyperspace_id),
            Body=json.dumps(config).encode("utf-8"),
            ContentType="application/json",
        )
        return config

    def read_hyperspace_config(self, hyperspace_id: str) -> dict[str, Any] | None:
        """Public seam: raw hyperspace config, or None. No member enrichment —
        for the owner gate, which only needs created_by and must not pay an
        N-member S3 fan-out."""
        return self.read_hyperspace(hyperspace_id)

    def get_hyperspace(
        self, hyperspace_id: str, *, status_sink: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Get a hyperspace config, enriched with space summaries.

        ``status_sink`` (optional): seeded with the member ``space_id ->
        status.json`` map so the authz layer can annotate inaccessible members
        without re-reading each status from S3.
        """
        cfg = self.read_hyperspace(hyperspace_id)
        if not cfg:
            raise HyperspaceNotFoundError(hyperspace_id)
        enriched = self._enrich_hyperspace(cfg, status_sink=status_sink)
        # Surface the Bedrock pricing link next to token usage, matching the
        # space status response. Cost is never computed — the UI links out.
        if enriched.get("token_usage"):
            from ..core.token_usage import pricing_url

            enriched.setdefault("pricing_url", pricing_url())
        return enriched

    def update_hyperspace(
        self,
        hyperspace_id: str,
        space_ids: list[str] | None = None,
        updated_by: str | None = None,
    ) -> dict[str, Any]:
        """Update a hyperspace's member spaces.

        The hyperspace_id, name, created_at, and created_by are preserved. The
        name cannot be edited (parity with spaces, which have no rename). When
        space_ids is provided, it fully replaces the existing membership and
        every space in the new list must exist and be READY (same rules as
        create). A successful swap to fully valid spaces clears the
        invalid/missing flags so teams can keep pointing at a stable
        hyperspace id while rotating the underlying spaces.
        """
        cfg = self.read_hyperspace(hyperspace_id)
        if not cfg:
            raise HyperspaceNotFoundError(hyperspace_id)

        if space_ids is None:
            raise ServiceError("No changes provided: specify space_ids.")

        if space_ids is not None:
            self._validate_hyperspace_members(space_ids)
            cfg["space_ids"] = space_ids
            # Swapped to a fully valid membership — clear any stale invalid
            # markers left over from a previously deleted member.
            cfg["missing_space_ids"] = []
            cfg["invalid"] = False
            cfg.pop("invalidated_at", None)

        cfg["updated_at"] = datetime.now(timezone.utc).isoformat()
        if updated_by:
            cfg["updated_by"] = updated_by

        # Don't persist derived fields
        cfg.pop("spaces", None)

        bucket = self.kb_manager._get_s3_bucket()
        self.kb_manager.s3_client.put_object(
            Bucket=bucket,
            Key=self._facade._hyperspace_s3_key(hyperspace_id),
            Body=json.dumps(cfg).encode("utf-8"),
            ContentType="application/json",
        )
        return self._enrich_hyperspace(cfg)

    def delete_hyperspace(self, hyperspace_id: str) -> dict[str, Any]:
        """Delete a hyperspace config from S3."""
        cfg = self.read_hyperspace(hyperspace_id)
        if not cfg:
            raise HyperspaceNotFoundError(hyperspace_id)
        bucket = self.kb_manager._get_s3_bucket()
        self.kb_manager.s3_client.delete_object(
            Bucket=bucket, Key=self._facade._hyperspace_s3_key(hyperspace_id)
        )
        return {"hyperspace_id": hyperspace_id, "deleted": True}

    def write_hyperspace(self, cfg: dict[str, Any], *, if_match: str | None = None) -> None:
        """Persist a hyperspace config.json to S3.

        ``spaces`` is a derived field (added by ``_enrich_hyperspace``) and is
        never persisted; callers should drop it before calling, but we defend
        here too.

        When ``if_match`` is set, the write is conditional on the object still
        having that ETag (S3 ``IfMatch``), so a read-modify-write can claim the
        config atomically; a concurrent writer makes it fail with
        ``PreconditionFailed``.
        """
        cfg.pop("spaces", None)
        bucket = self.kb_manager._get_s3_bucket()
        extra = {"IfMatch": if_match} if if_match else {}
        self.kb_manager.s3_client.put_object(
            Bucket=bucket,
            Key=self._facade._hyperspace_s3_key(cfg["hyperspace_id"]),
            Body=json.dumps(cfg).encode("utf-8"),
            ContentType="application/json",
            **extra,
        )
