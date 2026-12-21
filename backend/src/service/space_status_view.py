"""Space status view: the polled analysis status with stale-run detection, and the global metrics."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from ..analysis.git_ops import redact_git_url
from ..core.config import require_config
from ..core.logging_utils import get_logger
from ..persistence.conditional_store import ConditionalStoreError
from ..persistence.knowledge_base_manager import KnowledgeBaseManager
from .errors import SpaceNotFoundError
from .source_provider import SourceCodeProvider

if TYPE_CHECKING:
    from .codekb_service import CodeKBService

logger = get_logger(__name__)


class SpaceStatusView:
    """Reads a space's status for pollers and aggregates metrics across spaces."""

    def __init__(
        self,
        facade: "CodeKBService",
        kb_manager: KnowledgeBaseManager,
        source_provider: SourceCodeProvider,
    ) -> None:
        self._facade = facade
        self.kb_manager = kb_manager
        self.source_provider = source_provider

    def get_analysis_status(self, space_id: str) -> dict[str, Any]:
        """Get analysis status by reading status.json from S3.

        Includes stale in-progress detection: if the status is ANALYZING,
        SUMMARIZING, or REFRESHING and updated_at is older than 1800s,
        the status is rewritten as FAILED (REFRESH_FAILED for a refresh).
        """
        status = self._facade._read_status(space_id)
        if status:
            # Surface the AWS Bedrock pricing link alongside token usage so the
            # UI can show "see pricing to estimate cost" — we never compute $.
            if status.get("token_usage"):
                from ..core.token_usage import pricing_url

                status.setdefault("pricing_url", pricing_url())
            # Stale in-progress detection — two-tier and age-based. Thresholds
            # are config-driven (summarization.warn_after_stale_s /
            # fail_after_stale_s in default.yaml); age uses the updated_at
            # heartbeat, which the summarize on_progress callback refreshes every
            # ~15s while the worker is making progress.
            current_state = status.get("status", "")
            if current_state in ("ANALYZING", "SUMMARIZING", "REFRESHING"):
                updated_at = status.get("updated_at")
                if updated_at:
                    try:
                        updated_dt = datetime.fromisoformat(updated_at)
                        age_s = (datetime.now(timezone.utc) - updated_dt).total_seconds()
                        warn_after = int(require_config("summarization.warn_after_stale_s"))
                        fail_after = int(require_config("summarization.fail_after_stale_s"))
                        current_step = status.get("current_step", "unknown")

                        if fail_after > 0 and age_s > fail_after:
                            # Hard flip (FAILED; a stalled refresh goes to REFRESH_FAILED).
                            # Because updated_at is a ~15s heartbeat while the worker
                            # progresses, an age past this (12h default) means the run
                            # is genuinely dead/wedged — e.g. its ECS task was recycled
                            # mid step with no checkpoint/resume — not merely slow.
                            # Persist so the space stops being reported
                            # in-progress forever and can be retried.
                            now_iso = datetime.now(timezone.utc).isoformat()
                            stalled = (
                                f"step '{current_step}' made no progress for {age_s:.0f}s "
                                f"(limit {fail_after}s). The worker was interrupted or stalled."
                            )
                            if current_state == "REFRESHING":
                                # git_commit_hash is still the prior commit, so a retry
                                # repeats the same diff.
                                status["status"] = "REFRESH_FAILED"
                                status["error"] = f"Refresh failed: {stalled}"
                                self._facade._fail_in_progress_refresh_steps(status, now_iso)
                            else:
                                status["status"] = "FAILED"
                                status["error"] = f"Analysis failed: {stalled} Please retry."
                                status["failed_at"] = now_iso
                            status["updated_at"] = now_iso
                            status.pop("warning", None)
                            self._facade._write_status(space_id, status)
                            logger.error(
                                f"Stale in-progress flipped to {status['status']} for {space_id}: "
                                f"status={current_state}, step={current_step}, "
                                f"age={age_s:.0f}s (limit {fail_after}s)"
                            )
                        elif warn_after > 0 and age_s > warn_after:
                            # Soft warning only — the background worker is likely
                            # still running and will complete. Keep the current
                            # status so the UI shows "taking longer than expected"
                            # rather than a false failure that self-resolves.
                            done = status.get("summarize_done")
                            total = status.get("summarize_total")
                            progress_detail = (
                                f" ({done}/{total})"
                                if done is not None and total is not None
                                else ""
                            )
                            status["warning"] = (
                                f"Taking longer than usual — step "
                                f"'{current_step}' is still running"
                                f"{progress_detail}. Large repositories "
                                f"can take a while. No action needed."
                            )
                            logger.warning(
                                f"Stale in-progress detected for {space_id}: "
                                f"status={current_state}, step={current_step}, "
                                f"age={age_s:.0f}s"
                            )
                    except (ValueError, TypeError):
                        pass  # Malformed timestamp — skip detection
            # Credentials must not reach callers: redact them from git_url
            if "git_url" in status:
                status["git_url"] = redact_git_url(status["git_url"])
            lock_view = self._lock_view(space_id)
            if lock_view is not None:
                status["lock"] = lock_view
            return status
        # No status file — check if KB exists (legacy space)
        try:
            ctx = self._facade._load_context(space_id)
            return {
                "space_id": space_id,
                "status": "READY",
                "component_count": ctx.knowledge_base.get_component_count(),
            }
        except SpaceNotFoundError:
            return {
                "space_id": space_id,
                "status": "NOT_FOUND",
            }
        except Exception as e:
            return {
                "space_id": space_id,
                "status": "ERROR",
                "error": str(e),
            }

    def _lock_view(self, space_id: str) -> dict[str, str] | None:
        """The operation holding the space and since when; None when free, expired or unreadable."""
        try:
            record = self._facade.space_lock.peek(space_id)
        except ConditionalStoreError as error:
            logger.warning("Space lock of %s could not be read for the status: %s", space_id, error)
            return None
        if record is None or record.is_expired(datetime.now(timezone.utc)):
            return None
        return {"operation": record.operation, "since": record.acquired_at.isoformat()}

    def get_global_metrics(self, spaces: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        """Aggregate metrics across a set of spaces and the vector store.

        ``spaces`` scopes the aggregation. The route passes the caller's
        readable spaces when authorization is on, so a tenant's metrics never
        count spaces they cannot see. When ``None`` (authorization off), this
        falls back to every space.
        """
        if spaces is None:
            spaces = self._facade.list_spaces()
        total_spaces = len(spaces)
        ready_spaces = sum(1 for p in spaces if p.get("status") == "READY")
        failed_spaces = sum(1 for p in spaces if p.get("status") in ("FAILED", "REFRESH_FAILED"))
        in_progress_spaces = sum(
            1 for p in spaces if p.get("status") in ("ANALYZING", "SUBMITTED", "SUMMARIZING")
        )
        total_components = sum(p.get("component_count") or 0 for p in spaces)
        total_lines = sum(p.get("total_lines") or 0 for p in spaces)

        # Collect all languages across spaces
        all_languages: set[str] = set()
        for p in spaces:
            for lang in p.get("languages") or []:
                all_languages.add(lang)

        # Vector count is persisted per-space in status.json at summarize
        # time — sum those instead of walking the entire S3 Vectors index,
        # which is O(total_vectors) and dominated /metrics latency.
        total_vectors = sum(p.get("vector_count") or 0 for p in spaces)

        return {
            "total_spaces": total_spaces,
            "ready_spaces": ready_spaces,
            "failed_spaces": failed_spaces,
            "in_progress_spaces": in_progress_spaces,
            "total_components": total_components,
            "total_lines_of_code": total_lines,
            "total_vectors": total_vectors,
            "languages": sorted(all_languages),
            "language_count": len(all_languages),
        }
