"""Space catalog: listing, reading and deleting spaces, and the per-space output-language settings."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, NamedTuple

from ..analysis.git_ops import redact_git_url
from ..authz.classify import effective_visibility
from ..authz.repo_key import repo_key
from ..core.file_utils import LEGACY_DEFAULT_EXCLUDE_PATTERNS, discard_directory
from ..core.language_directive import LanguageDirective, resolve_language_directive
from ..core.logging_utils import get_logger
from ..gitcreds.providers import get_provider
from .errors import ServiceError, SpaceNotFoundError
from .source_provider import WORK_DIR_REFRESH

if TYPE_CHECKING:
    from .codekb_service import CodeKBService

logger = get_logger(__name__)


class SpaceLanguageSettingsView(NamedTuple):
    """Raw per-space output languages as stored (None when unset)."""

    overview_language: str | None
    analysis_language: str | None


class SpaceCatalog:
    """Lists, reads and deletes spaces and resolves their output languages."""

    def __init__(self, facade: "CodeKBService") -> None:
        self._facade = facade

    def list_spaces(self) -> list[dict[str, Any]]:
        """List all spaces by reading lightweight status.json files from S3.

        Fan-out is parallelized across threads (botocore clients are
        thread-safe) so latency is bounded by the connection pool rather
        than by space count.
        """
        import concurrent.futures
        import time

        bucket_name = self._facade.kb_manager._get_s3_bucket()
        logger.debug(f"s3.list_objects_v2: s3://{bucket_name}/spaces/ (delimiter=/)")

        # Paginate — list_objects_v2 caps CommonPrefixes at 1000 per page.
        paginator = self._facade.kb_manager.s3_client.get_paginator("list_objects_v2")
        space_ids: list[str] = []
        for page in paginator.paginate(Bucket=bucket_name, Prefix="spaces/", Delimiter="/"):
            for prefix in page.get("CommonPrefixes", []) or []:
                space_ids.append(prefix["Prefix"].split("/")[1])
        logger.debug(f"s3.list_objects_v2 returned {len(space_ids)} space prefix(es)")

        if not space_ids:
            return []

        # Fan out status.json reads. Cap workers to fit inside the S3
        # client's connection pool (see KnowledgeBaseManager.s3_client).
        max_workers = min(32, max(4, len(space_ids)))
        t0 = time.perf_counter()
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as ex:
            statuses = list(ex.map(self._facade._read_status, space_ids))
        logger.debug(
            f"list_spaces: fetched {len(space_ids)} status.json in "
            f"{(time.perf_counter() - t0) * 1000:.0f}ms (workers={max_workers})"
        )

        spaces: list[dict[str, Any]] = []
        for space_id, status in zip(space_ids, statuses):
            if status:
                stats = status.get("statistics", {})
                spaces.append(
                    {
                        "space_id": space_id,
                        "status": status.get("status", "UNKNOWN"),
                        "component_count": status.get("component_count"),
                        "source_directory": status.get("source_directory"),
                        "git_url": redact_git_url(status.get("git_url")),
                        "git_commit_hash": status.get("git_commit_hash"),
                        "source_type": status.get("source_type", "git"),
                        "space_name": status.get("space_name"),
                        # Empty on legacy spaces → resolves to the V1 stem scheme.
                        "id_scheme": status.get("id_scheme", ""),
                        "languages": status.get("languages"),
                        "language_count": len(status.get("languages", [])),
                        "total_lines": stats.get("total_lines"),
                        "vector_count": status.get("vector_count"),
                        "created_by": status.get("created_by"),
                        # authz fields for list filtering. visibility is computed
                        # from the FULL status (its git_url still has any userinfo)
                        # — the summary's git_url above is redacted, so deriving
                        # from it would misread a legacy private space as public.
                        "visibility": effective_visibility(status),
                        "provider": status.get("provider")
                        or get_provider(status.get("git_url") or ""),
                        "repo_key": status.get("repo_key") or repo_key(status.get("git_url")),
                        "created_by_sub": status.get("created_by_sub"),
                        # Prefer created_at (set on final READY write); fall
                        # back to started_at so spaces still in progress and
                        # legacy spaces without created_at still show a date.
                        "created_at": status.get("created_at") or status.get("started_at"),
                        "omit_low_business_relevance": status.get("omit_low_business_relevance"),
                        "error": status.get("error"),
                    }
                )
            else:
                if not self._has_knowledge_base(space_id):
                    logger.debug("list_spaces: skipping coordination-only prefix %s", space_id)
                    continue
                # Legacy space without status.json — fall back to KB import. Its
                # provenance is unknown, so flag it so authz fails closed instead
                # of the no-git_url heuristic reading it as a public zip.
                space_info: dict[str, Any] = {
                    "space_id": space_id,
                    "status": "UNKNOWN",
                    "authz_unresolved": True,
                }
                try:
                    kb = self._facade.kb_manager.import_knowledge_base(space_id)
                    space_info["component_count"] = kb.get_component_count()
                    space_info["source_directory"] = str(kb.source_directory)
                    space_info["language_count"] = len({c.language for c in kb.components})
                    space_info["languages"] = sorted({c.language for c in kb.components})
                    space_info["status"] = "READY"
                except Exception as e:
                    logger.warning(f"Failed to load space {space_id}: {e}")
                    space_info["error"] = str(e)
                spaces.append(space_info)

        return spaces

    def _has_knowledge_base(self, space_id: str) -> bool:
        """False only when the bucket confirms there is no knowledge base for the space."""
        try:
            return self._facade.kb_manager._exists(space_id)
        except Exception as e:
            logger.warning(f"Knowledge base check failed for '{space_id}': {e}")
            return True

    def get_space(self, space_id: str) -> dict[str, Any]:
        """Get space details from status.json (fast path, no KB import).

        REFRESHING, REFRESH_FAILED and STOPPED read here too: these fields only change when a
        refresh completes, so they still describe the last completed snapshot.
        """
        status = self._facade._read_status(space_id)
        if status and status.get("status") in ("READY", "REFRESHING", "REFRESH_FAILED", "STOPPED"):
            return {
                "space_id": space_id,
                "space_name": status.get("space_name"),
                "source_directory": status.get("source_directory", ""),
                "component_count": status.get("component_count", 0),
                "created_at": status.get("created_at") or status.get("started_at"),
                "created_by": status.get("created_by"),
                "overview_language": status.get("overview_language"),
                "analysis_language": status.get("analysis_language"),
                "version": status.get("version", "1.0"),
                # Empty on legacy spaces → resolves to the V1 stem scheme.
                "id_scheme": status.get("id_scheme", ""),
                "statistics": status.get("statistics", {}),
                "vector_count": status.get("vector_count", 0),
                "git_url": redact_git_url(status.get("git_url", "")),
                "git_commit_hash": status.get("git_commit_hash"),
                # Backward compatibility: spaces created before patterns were
                # recorded use the legacy default list.
                "exclude_patterns": status.get("exclude_patterns", LEGACY_DEFAULT_EXCLUDE_PATTERNS),
                # Derived from the FULL status (git_url still carries any
                # userinfo). Zip/URL-less spaces resolve to "public".
                "visibility": effective_visibility(status),
            }

        # Fallback for legacy spaces without enriched status.json
        ctx = self._facade._load_context(space_id)
        kb = ctx.knowledge_base
        return {
            "space_id": space_id,
            "space_name": None,
            "source_directory": str(kb.source_directory),
            "component_count": kb.get_component_count(),
            "created_at": kb.created_at,
            "created_by": None,
            "overview_language": None,
            "analysis_language": None,
            "version": kb.version,
            "id_scheme": kb.id_scheme,
            "statistics": ctx.statistics,
            "vector_count": 0,
            "git_url": "",
            "git_commit_hash": None,
            "exclude_patterns": LEGACY_DEFAULT_EXCLUDE_PATTERNS,
            "visibility": "public",  # legacy/URL-less space → public
        }

    async def delete_space(self, space_id: str) -> dict[str, Any]:
        """Delete a space's vectors, knowledge base, and status from S3, holding its lock.

        The lock was taken by mark_space_deleting; a caller that skipped it takes it here.
        It ends with the prefix deletion, which removes lock.json itself.
        """
        locks = self._facade.status_store.locks_held_across_calls
        if not locks.holds(space_id):
            locks.take(self._facade.space_lock, space_id, "delete")
        try:
            return await self._delete_space_holding_lock(space_id)
        finally:
            locks.release(space_id)

    async def _delete_space_holding_lock(self, space_id: str) -> dict[str, Any]:
        """Delete a space's vectors, knowledge base, and status from S3.

        **Order matters.** Vectors go first and metadata (the ``spaces/<id>/``
        prefix, including status.json) last, so if the process dies partway
        through, status.json still reads DELETING and the space stays listed for
        a retry.

        Caller must mark_space_deleting() BEFORE scheduling this in the background.
        """
        import asyncio

        self._facade.invalidate_context(space_id)
        bucket_name = self._facade.kb_manager._get_s3_bucket()
        now = datetime.now(timezone.utc).isoformat()

        # Read status before deleting (need clone_directory for local cleanup)
        status_data = self._facade._read_status(space_id)
        try:
            has_kb = self._facade.kb_manager._exists(space_id)
        except Exception as e:
            logger.warning(
                f"KB existence check failed for '{space_id}', proceeding with delete: {e}"
            )
            has_kb = False  # Don't let existence check block deletion
        if status_data is None and not has_kb:
            # Write FAILED status before raising
            self._facade._write_status(space_id, {
                "space_id": space_id,
                "status": "FAILED",
                "error": f"Space '{space_id}' not found",
                "updated_at": now,
            })
            raise SpaceNotFoundError(space_id)

        errors = []

        try:
            # 1. Delete vectors from S3 Vectors store — FIRST, and a hard gate.
            try:
                from ..vector.s3_vectors_client import S3VectorsClient

                vector_client = S3VectorsClient()
                keys = await asyncio.to_thread(self._facade._vector_keys_for_space, space_id)
                deleted = await asyncio.to_thread(vector_client.delete_vectors_by_keys, keys)
                if deleted:
                    logger.info(f"Vector cleanup for '{space_id}': {deleted} key(s) processed")
            except Exception as e:
                logger.error(
                    f"Vector cleanup failed for '{space_id}'; aborting delete before "
                    f"metadata is touched so the operation can be retried: {e}",
                    exc_info=True,
                )
                error_msg = (
                    f"Could not delete the vectors for space '{space_id}', so the space "
                    "was left intact. Nothing was removed. Try again once the vector "
                    "store is reachable."
                )
                # Keep ownership and provenance so the caller can inspect and retry.
                self._facade._write_status(space_id, {
                    **(status_data or {}),
                    "space_id": space_id,
                    "status": "FAILED",
                    "error": error_msg,
                    "updated_at": now,
                })
                raise ServiceError(error_msg) from e

            # 2. Mark any hyperspaces that reference this space as invalid. We
            # keep the deleted space_id in the list so the user sees what was
            # lost, and we do not cascade-delete even if membership drops below
            # the usual ≥2 minimum — the hyperspace stays until the user
            # explicitly fixes or deletes it.
            hyperspaces_invalidated: list[str] = []
            try:
                for hs in self._facade.list_hyperspaces():
                    hs_id = hs.get("hyperspace_id")
                    space_ids = hs.get("space_ids", [])
                    if not hs_id or space_id not in space_ids:
                        continue
                    missing = list(dict.fromkeys([*hs.get("missing_space_ids", []), space_id]))
                    hs["missing_space_ids"] = missing
                    hs["invalid"] = True
                    hs["invalidated_at"] = datetime.now(timezone.utc).isoformat()
                    # Strip derived fields so we persist only config data
                    hs.pop("spaces", None)
                    self._facade.kb_manager.s3_client.put_object(
                        Bucket=bucket_name,
                        Key=self._facade._hyperspace_s3_key(hs_id),
                        Body=json.dumps(hs).encode("utf-8"),
                        ContentType="application/json",
                    )
                    hyperspaces_invalidated.append(hs_id)
                    logger.info(
                        f"Marked hyperspace '{hs_id}' invalid — member '{space_id}' was deleted"
                    )
            except Exception as e:
                errors.append(f"hyperspace cleanup: {e}")

            # 3. Delete ALL S3 objects under the space prefix
            prefix = f"spaces/{space_id}/"
            try:
                paginator = self._facade.kb_manager.s3_client.get_paginator("list_objects_v2")
                pages_seen = 0
                for page in paginator.paginate(Bucket=bucket_name, Prefix=prefix):
                    pages_seen += 1
                    keys = [obj["Key"] for obj in page.get("Contents", [])]
                    logger.debug(
                        f"s3.list_objects_v2 page {pages_seen}: prefix=s3://{bucket_name}/{prefix} "
                        f"returned {len(keys)} key(s)"
                    )
                    if keys:
                        logger.debug(
                            f"s3.delete_objects: {len(keys)} key(s) under s3://{bucket_name}/{prefix}"
                        )
                        self._facade.kb_manager.s3_client.delete_objects(
                            Bucket=bucket_name,
                            Delete={"Objects": [{"Key": k} for k in keys]},
                        )
                        logger.info(f"Deleted {len(keys)} S3 objects under {prefix}")
            except Exception as e:
                logger.error(f"S3 prefix cleanup failed for '{space_id}': {e}", exc_info=True)
                error_msg = (
                    f"Could not fully delete space '{space_id}'. Its vectors were "
                    "removed but some stored objects remain; retry the delete to "
                    "finish."
                )
                self._facade._write_status(space_id, {
                    **(status_data or {}),
                    "space_id": space_id,
                    "status": "FAILED",
                    "error": error_msg,
                    "updated_at": now,
                })
                raise ServiceError(error_msg) from e

            # 4. Best-effort cleanup of local source cache
            for local_path in (
                self._facade._source_local_path(space_id),
                self._facade._analysis_work_path(space_id),
                self._facade.source_provider.work_path(space_id, WORK_DIR_REFRESH),
            ):
                if local_path.exists():
                    if discard_directory(local_path):
                        logger.info(f"Deleted local source directory: {local_path}")
                    else:
                        errors.append(f"local cache cleanup: could not remove {local_path}")

            # Only best-effort steps can have contributed here — anything that could
            # strand data has already raised.
            if errors:
                logger.warning(f"Partial delete for {space_id}: {errors}")

            logger.info(f"Successfully deleted space '{space_id}'")

            return {
                "space_id": space_id,
                "deleted": True,
                "hyperspaces_invalidated": hyperspaces_invalidated,
                "errors": errors,
            }

        except (ServiceError, SpaceNotFoundError):
            # Already logged and status written
            raise
        except Exception as e:
            # Unexpected error — write FAILED status
            logger.error(f"Unexpected error deleting space '{space_id}': {e}", exc_info=True)
            error_msg = f"Unexpected error during deletion: {str(e)}"
            self._facade._write_status(space_id, {
                **(status_data or {}),
                "space_id": space_id,
                "status": "FAILED",
                "error": error_msg,
                "updated_at": now,
            })
            raise ServiceError(error_msg) from e

    def read_space_language_settings(self, space_id: str) -> SpaceLanguageSettingsView:
        """Raw per-space output languages (None when unset; no defaulting).

        Raises SpaceNotFoundError when the space has no status record.
        """
        status = self._facade._read_status(space_id)
        if status is None:
            raise SpaceNotFoundError(space_id)
        return SpaceLanguageSettingsView(
            overview_language=status.get("overview_language"),
            analysis_language=status.get("analysis_language"),
        )

    def _resolve_language(self, space_id: str, field: str, purpose: str) -> LanguageDirective:
        """Resolve one language setting; any read failure falls back to the default."""
        value: str | None = None
        try:
            value = getattr(self._facade.read_space_language_settings(space_id), field)
        except Exception as e:
            logger.warning(
                f"Could not read {field} for space '{space_id}', using default: {e}"
            )
        return resolve_language_directive(value, space_id=space_id, purpose=purpose)

    def _resolve_overview_language(self, space_id: str) -> LanguageDirective:
        return self._resolve_language(space_id, "overview_language", "overview")

    def _resolve_analysis_language(self, space_id: str) -> LanguageDirective:
        return self._resolve_language(space_id, "analysis_language", "analysis")
