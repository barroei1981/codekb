"""Space Overview: reading its documents, starting a run, and the background runner."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from botocore.exceptions import ClientError

from ..core.config import require_config
from ..core.logging_utils import get_logger
from ..core.token_usage import operation_usage
from ..persistence.knowledge_base_manager import KnowledgeBaseManager
from .errors import OverviewInProgressError, ServiceError, SpaceNotFoundError
from .pipeline_pool import pipeline_pool
from .space_lock import LockLease
from .space_lock_scope import lock_held_until_submitted, run_locked

if TYPE_CHECKING:
    from .codekb_service import CodeKBService

logger = get_logger(__name__)


class SpaceOverviews:
    """Reads, starts and runs the Space Overview documents of a space."""

    def __init__(self, facade: "CodeKBService", kb_manager: KnowledgeBaseManager) -> None:
        self._facade = facade
        self.kb_manager = kb_manager

    def _run_space_overview(
        self,
        space_id: str,
    ) -> dict[str, Any] | None:
        """Run the Space Overview documentation generation step.

        Uses a Strands agent with the existing Hopper tools to explore the
        codebase and generate reverse engineered markdown documents. Each document
        is saved as a separate .md file in S3. The document catalog is stored
        in status.json.

        Returns overview stats or None on failure.
        """
        # Write overview progress without changing the top-level space status.
        # (Prior docs were already deleted + the catalog cleared synchronously
        # in start_overview_generation, so the UI never sees a catalog pointing
        # at deleted objects during regeneration.)
        current = self._facade._read_status(space_id) or {}
        current["overview_status"] = "in_progress"
        current["updated_at"] = datetime.now(timezone.utc).isoformat()
        self._facade._write_status(space_id, current)

        logger.info(f"[worker] Starting Space Overview generation for '{space_id}'...")
        try:
            import time as _time
            from ..vector.space_overview_generator import SpaceOverviewGenerator

            _last_progress_write = [0.0]

            def _on_progress(done: int, total: int) -> None:
                now = _time.monotonic()
                if done > 0 and done < total and (now - _last_progress_write[0]) < 15.0:
                    return
                _last_progress_write[0] = now
                pct = round((done / total) * 100, 1) if total > 0 else 0.0
                cur = self._facade._read_status(space_id) or {}
                cur.update(
                    {
                        "overview_status": "in_progress",
                        "overview_total": total,
                        "overview_done": done,
                        "overview_percent": pct,
                        "updated_at": datetime.now(timezone.utc).isoformat(),
                    }
                )
                self._facade._write_status(space_id, cur)

            generator = SpaceOverviewGenerator(
                space_id=space_id,
                on_progress=_on_progress,
                language_directive=self._facade._resolve_overview_language(space_id),
                model_override=current.get("model_id"),
            )
            result = generator.generate_all()

            # Save each generated .md file to S3
            bucket = self.kb_manager._get_s3_bucket()
            doc_catalog = []
            for doc in result["documents"]:
                s3_path = f"spaces/{space_id}/docs/{doc['filename']}"
                self.kb_manager.s3_client.put_object(
                    Bucket=bucket,
                    Key=s3_path,
                    Body=doc["content"].encode("utf-8"),
                    ContentType="text/markdown",
                )
                doc_catalog.append(
                    {
                        "key": doc["key"],
                        "title": doc["title"],
                        "s3_path": s3_path,
                        "generated_at": doc["generated_at"],
                    }
                )
                logger.info(f"[worker] Saved overview doc: s3://{bucket}/{s3_path}")

            cur = self._facade._read_status(space_id) or {}
            overview_usage = operation_usage([result["stats"]])
            token_usage = cur.get("token_usage") or {}
            prior_overview = token_usage.get("space_overview") or {}
            trigger = "manual" if prior_overview.get("generation_count") else "initial"
            if overview_usage:
                token_usage["space_overview"] = self._facade._record_recurring_usage(
                    prior_overview,
                    overview_usage,
                    trigger=trigger,
                    extra={"documents": result["stats"].get("generated", 0)},
                )
            cur.update(
                {
                    "overview_status": "completed",
                    "space_overview_docs": doc_catalog,
                    "overview_stats": result["stats"],
                    "bedrock_model": self._facade._model_metadata(result["stats"].get("region")),
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                }
            )
            if token_usage:
                cur["token_usage"] = token_usage
            self._facade._write_status(space_id, cur)

            logger.info(
                f"[worker] Space Overview complete: "
                f"{result['stats']['generated']} generated, "
                f"{result['stats']['failed']} failed"
            )
            return result["stats"]

        except Exception as e:
            cur = self._facade._read_status(space_id) or {}
            cur.update(
                {
                    "overview_status": "failed",
                    "overview_error": str(e),
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                }
            )
            self._facade._write_status(space_id, cur)
            logger.error(
                f"[worker] Space Overview failed for {space_id}: {e}",
                exc_info=True,
            )
            return None

    def get_space_overview_document(self, space_id: str, doc_key: str) -> str:
        """Read a Space Overview markdown document from S3.

        Args:
            space_id: Space identifier.
            doc_key: Document key (e.g. 'business_overview').

        Returns:
            The markdown content as a string.

        Raises:
            SpaceNotFoundError: If the document doesn't exist.
        """
        bucket = self.kb_manager._get_s3_bucket()
        # Look up the filename from the document definitions
        from ..vector.space_overview_generator import OVERVIEW_DOCUMENTS

        doc_def = next((d for d in OVERVIEW_DOCUMENTS if d["key"] == doc_key), None)
        if not doc_def:
            raise SpaceNotFoundError(f"Unknown overview document: {doc_key}")

        s3_key = f"spaces/{space_id}/docs/{doc_def['filename']}"
        try:
            resp = self.kb_manager.s3_client.get_object(Bucket=bucket, Key=s3_key)
            return resp["Body"].read().decode("utf-8")
        except Exception:
            raise SpaceNotFoundError(f"Overview document not found: {doc_key} for space {space_id}")

    @staticmethod
    def _overview_run_is_fresh(record: dict[str, Any]) -> bool:
        """Whether an overview run is in progress and its heartbeat is recent.

        A fresh ``in_progress`` run means a generator is genuinely active, so a
        new trigger must be refused. A run whose ``updated_at`` heartbeat is
        older than ``summarization.fail_after_stale_s`` is treated as dead (e.g.
        its worker task was recycled with no checkpoint/resume) and a restart is
        allowed — mirrors the stale-in-progress detection in get_analysis_status.
        The overview workers refresh ``updated_at`` on every document, so a live
        run always looks fresh and a dead one eventually ages out.
        """
        if record.get("overview_status") != "in_progress":
            return False
        updated_at = record.get("updated_at")
        if not updated_at:
            return True  # in_progress with no heartbeat → assume a run is active
        try:
            age_s = (
                datetime.now(timezone.utc) - datetime.fromisoformat(updated_at)
            ).total_seconds()
        except (ValueError, TypeError):
            return True  # malformed heartbeat → do not clobber a possible run
        fail_after = int(require_config("summarization.fail_after_stale_s"))
        if fail_after <= 0:
            return True
        return age_s <= fail_after

    def start_overview_generation(
        self, space_id: str, overview_language: str | None = None
    ) -> dict[str, Any]:
        """Trigger Space Overview generation for an existing READY space.

        Runs in a background thread. Returns immediately with status. Raises
        ServiceError if the space is not READY, or OverviewInProgressError (409)
        if a generation run is already active for this space.

        ``overview_language``, when set, replaces the space's stored overview
        language in the same conditional claim write, so this run and later
        ones use it. A refused request leaves the setting unchanged.
        """
        status, etag = self._facade._read_status_with_etag(space_id)
        if not status:
            raise SpaceNotFoundError(space_id)
        # A second trigger while this space's own overview runs keeps its dedicated refusal
        # (and message). Any other holder is refused by the lock before the state checks.
        if status.get("status") == "READY" and self._facade._overview_run_is_fresh(status):
            raise OverviewInProgressError(space_id)
        with lock_held_until_submitted(self._facade.space_lock, space_id, "overview") as lease:
            return self._claim_and_submit(space_id, overview_language, status, etag, lease)

    def _claim_and_submit(
        self,
        space_id: str,
        overview_language: str | None,
        status: dict[str, Any],
        etag: str | None,
        lease: LockLease,
    ) -> dict[str, Any]:
        if status.get("status") != "READY":
            raise ServiceError(
                f"Space '{space_id}' is not READY (status: {status.get('status')}). "
                f"Cannot generate overview."
            )
        # Reserve a pipeline slot before the claim write, so a 429 leaves no
        # in_progress claim behind. A lost claim below returns the slot.
        with pipeline_pool().reserve("space_overview", space_id) as slot:
            # Claim the run atomically BEFORE touching S3 objects: clear the catalog
            # and mark in_progress with a conditional write (IfMatch on the ETag we
            # just read). If another request claimed it between our read and write,
            # the write fails and we refuse rather than starting a second generator.
            prior_docs = status.get("space_overview_docs") or []
            status["space_overview_docs"] = []
            status["overview_status"] = "in_progress"
            status["overview_done"] = 0
            status["overview_total"] = 0
            status["overview_percent"] = 0.0
            if overview_language is not None:
                status["overview_language"] = overview_language
            status["updated_at"] = datetime.now(timezone.utc).isoformat()
            try:
                self._facade._write_status(space_id, status, if_match=etag)
            except ClientError as e:
                if self._facade._is_precondition_failed(e):
                    raise OverviewInProgressError(space_id) from e
                raise

            # The claim is ours. If the job then fails to start, end the run failed
            # rather than leave it in_progress. The catalog is already empty and some
            # prior documents may be deleted, so it ends as a failed run would.
            def _undo_claim() -> None:
                status.update(
                    {
                        "overview_status": "failed",
                        "overview_error": self._facade._JOB_START_FAILED,
                        "updated_at": datetime.now(timezone.utc).isoformat(),
                    }
                )
                self._facade._write_status(space_id, status)

            with self._facade._undo_unless_submitted(slot, _undo_claim):
                # Now safe to delete the previously generated documents from S3 (the
                # catalog pointing at them was just cleared, so no reader follows a
                # dangling reference). A losing request never reaches here.
                if prior_docs:
                    bucket = self.kb_manager._get_s3_bucket()
                    for doc in prior_docs:
                        s3_path = doc.get("s3_path")
                        if not s3_path:
                            continue
                        try:
                            self.kb_manager.s3_client.delete_object(Bucket=bucket, Key=s3_path)
                        except Exception:
                            logger.debug(
                                f"Failed to delete prior overview doc {s3_path}", exc_info=True
                            )

                run_locked(
                    self._facade.space_lock,
                    lease,
                    slot,
                    self._facade._run_space_overview,
                    space_id,
                )

        return {
            "space_id": space_id,
            "status": "SUBMITTED",
            "message": "Space Overview generation started. Poll GET /api/spaces/{id}/status for progress.",
        }
