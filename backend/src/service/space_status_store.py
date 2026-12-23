"""Space status store: the status.json record of a space, read, written and advanced step by step."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from botocore.exceptions import ClientError

from ..analysis.errors import LockLost
from ..core.config import require_config
from ..core.logging_utils import get_logger
from ..core.token_usage import operation_usage
from .errors import ServiceError, SpaceBusyError, SpaceNotFoundError
from .space_lock_scope import LocksHeldAcrossCalls

if TYPE_CHECKING:
    from .codekb_service import CodeKBService

logger = get_logger(__name__)

_RUNNING_STATUSES = ("ANALYZING", "SUMMARIZING", "REFRESHING")
_MAX_STATUS_WRITE_ATTEMPTS = 3

# Steps that belong exclusively to the space-refresh pipeline. Used to route
# status updates into ``refresh_pipeline_runs`` so the original analysis
# ``pipeline_steps`` remain visible after a refresh. "clone" is intentionally
# excluded because it is shared with the analysis pipeline; refresh clone
# updates are routed by their REFRESHING status instead.
_REFRESH_ONLY_STEPS = frozenset(
    {
        "remediate_depth",
        "refresh_diff",
        "parse_changed",
        "merge",
        "rebuild_call_graph",
        "summarize_changed",
        "stage_kb",
        "vector_deletes",
        "commit_kb",
        "invalidate_caches",
        "mark_overviews_stale",
    }
)


class SpaceStatusStore:
    """Reads and writes a space's status.json and records pipeline progress in it."""

    def __init__(self, facade: "CodeKBService") -> None:
        self._facade = facade
        self.locks_held_across_calls = LocksHeldAcrossCalls()
        self._frozen_spaces: set[str] = set()

    def read_status(self, space_id: str) -> dict[str, Any] | None:
        """Public seam: a space's status record, or None. Used by authz/backfill."""
        return self._facade._read_status(space_id)

    def write_status(self, space_id: str, status: dict[str, Any]) -> None:
        """Public seam: persist a space's status record. Used by the backfill."""
        self._facade._write_status(space_id, status)

    def _write_status(
        self, space_id: str, status: dict[str, Any], *, if_match: str | None = None
    ) -> None:
        """Write status.json to S3 for a space.

        When ``if_match`` is set, the write is conditional on the object still
        having that ETag (S3 ``IfMatch``). A concurrent writer that changed the
        object first makes this fail with ``PreconditionFailed``, which lets a
        read-modify-write claim the status atomically instead of racing.
        """
        if space_id in self._frozen_spaces:
            raise LockLost(f"space '{space_id}' was handed over at shutdown; its status is final")
        self._put_status(space_id, status, if_match=if_match)

    def _put_status(
        self, space_id: str, status: dict[str, Any], *, if_match: str | None = None
    ) -> None:
        bucket_name = self._facade.kb_manager._get_s3_bucket()
        key = f"spaces/{space_id}/status.json"
        body = json.dumps(status, default=str).encode("utf-8")
        logger.debug(
            f"s3.put_object status: s3://{bucket_name}/{key} "
            f"status={status.get('status', '?')} step={status.get('current_step', '-')} "
            f"({len(body)} bytes)"
        )
        extra = {"IfMatch": if_match} if if_match else {}
        self._facade.kb_manager.s3_client.put_object(
            Bucket=bucket_name,
            Key=key,
            Body=body,
            ContentType="application/json",
            **extra,
        )

    def freeze_space(self, space_id: str) -> None:
        """Refuse every later status write for the space, from any run still working on it.

        Used at shutdown, so a pipeline thread cannot overwrite the terminal status written for it.
        """
        self._frozen_spaces.add(space_id)

    def record_interrupted(
        self,
        space_id: str,
        operation: str,
        *,
        interrupted: str,
        failure_reason: str,
        resume_pending: bool,
    ) -> bool:
        """End a run that is still marked running as failed, because its container stopped.

        ``interrupted`` completes the sentence "<run> <interrupted>". A refresh ends
        REFRESH_FAILED and a first analysis FAILED. Also ends a run recorded failed with
        resume_pending, whose resume will not happen. Returns False, writing nothing, when the
        space is neither. Frozen spaces can be written here: this is the freeze's own write.
        """
        status = self._facade._read_status(space_id)
        if status is None or not (
            status.get("status") in _RUNNING_STATUSES or status.get("resume_pending")
        ):
            return False
        now = datetime.now(timezone.utc).isoformat()
        ended = {
            **{field: value for field, value in status.items() if field != "resume_pending"},
            "space_id": space_id,
            "failure_reason": failure_reason,
            "updated_at": now,
        }
        if resume_pending:
            ended["resume_pending"] = True
        if operation == "refresh":
            ended["status"] = "REFRESH_FAILED"
            ended["error"] = f"[refresh] {status.get('current_step') or 'unknown'}: {interrupted}"
            self._facade._fail_in_progress_refresh_steps(ended, now)
        else:
            ended["status"] = "FAILED"
            follow_up = "It resumes automatically." if resume_pending else "Please retry."
            ended["error"] = f"Analysis {interrupted}. {follow_up}"
        self._put_status(space_id, ended)
        return True

    def _read_status(self, space_id: str) -> dict[str, Any] | None:
        """Read status.json from S3. Returns None if not found."""
        status, _etag = self._facade._read_status_with_etag(space_id)
        return status

    def _read_status_with_etag(self, space_id: str) -> tuple[dict[str, Any] | None, str | None]:
        """Read status.json plus its S3 ETag, for a conditional claim write."""
        bucket_name = self._facade.kb_manager._get_s3_bucket()
        key = f"spaces/{space_id}/status.json"
        try:
            return self._get_status_object(bucket_name, key)
        except Exception as e:
            logger.warning(f"s3.get_object status failed for s3://{bucket_name}/{key}: {e}")
            return None, None

    def read_status_strictly(self, space_id: str) -> dict[str, Any] | None:
        """The status record, None when the space has none; a failed read raises instead of reading as None."""
        bucket_name = self._facade.kb_manager._get_s3_bucket()
        return self._get_status_object(bucket_name, f"spaces/{space_id}/status.json")[0]

    def _get_status_object(
        self, bucket_name: str, key: str
    ) -> tuple[dict[str, Any] | None, str | None]:
        logger.debug(f"s3.get_object status: s3://{bucket_name}/{key}")
        try:
            resp = self._facade.kb_manager.s3_client.get_object(Bucket=bucket_name, Key=key)
        except self._facade.kb_manager.s3_client.exceptions.NoSuchKey:
            logger.debug(f"s3.get_object status NoSuchKey: s3://{bucket_name}/{key}")
            return None, None
        status = json.loads(resp["Body"].read().decode("utf-8"))
        logger.debug(
            f"s3.get_object status ok: s3://{bucket_name}/{key} status={status.get('status', '?')}"
        )
        return status, resp.get("ETag")

    def change_status(
        self, space_id: str, change: Callable[[dict[str, Any]], dict[str, Any]]
    ) -> None:
        """Rewrite status.json, starting again from a fresh read when another writer got in between."""
        for _ in range(_MAX_STATUS_WRITE_ATTEMPTS):
            status, etag = self._facade._read_status_with_etag(space_id)
            if status is None:
                raise SpaceNotFoundError(space_id)
            try:
                self._facade._write_status(space_id, change(status), if_match=etag)
                return
            except ClientError as error:
                if not self._facade._is_precondition_failed(error):
                    raise
        raise ServiceError(
            f"Space '{space_id}' is busy: its status kept changing. Try again.", status_code=409
        )

    def mark_space_deleting(self, space_id: str) -> None:
        """Mark a space as DELETING before the background delete task starts.

        Atomically writes status=DELETING to status.json so the space appears as
        deleting immediately. Raises SpaceNotFoundError if the space doesn't exist.
        """
        current = self._facade._read_status(space_id)
        if current is None:
            # Space must exist to delete it
            raise SpaceNotFoundError(space_id)

        # Held until delete_space ends; a refusal or a failure before that gives it back.
        locks = self.locks_held_across_calls
        locks.take(self._facade.space_lock, space_id, "delete")
        try:
            if current.get("status") in _RUNNING_STATUSES:
                raise SpaceBusyError(space_id)

            now = datetime.now(timezone.utc).isoformat()
            current.update(
                {
                    "space_id": space_id,
                    "status": "DELETING",
                    "updated_at": now,
                }
            )
            self._facade._write_status(space_id, current)
        except BaseException:
            locks.release(space_id)
            raise
        logger.info(f"Marked space '{space_id}' as DELETING")

    def _update_pipeline_status(
        self,
        space_id: str,
        status: str,
        step: str,
        step_status: str,
        extra: dict[str, Any] | None = None,
        refresh_run: bool = False,
    ) -> None:
        """Read-modify-write status.json, updating the pipeline steps list.

        Space-refresh steps are tracked in ``refresh_pipeline_runs`` (one entry
        per refresh run) so the original analysis ``pipeline_steps`` stay visible
        after a refresh instead of being overwritten. The latest run is updated
        when the status is REFRESHING, the step is a refresh-only step, or
        ``refresh_run`` is set: a refresh's last write, READY at ``unchanged`` or
        REFRESH_FAILED at the failed step (which can be a shared one such as ``clone``).
        """
        current = self._facade._read_status(space_id) or {}
        now = datetime.now(timezone.utc).isoformat()

        def _upsert(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
            """Update an existing step in place, or append a new one."""
            for s in steps:
                if s["step"] == step:
                    s["status"] = step_status
                    s["updated_at"] = now
                    return steps
            steps.append(
                {
                    "step": step,
                    "status": step_status,
                    "started_at": now,
                    "updated_at": now,
                }
            )
            return steps

        is_refresh = refresh_run or status == "REFRESHING" or step in _REFRESH_ONLY_STEPS
        if is_refresh:
            # Each refresh run is its own entry in refresh_pipeline_runs so the UI
            # can show the initial analysis plus a history of every space refresh.
            # refresh_space() appends a fresh run on each trigger; here we always
            # update the most recent run.
            runs: list[dict[str, Any]] = current.get("refresh_pipeline_runs", [])
            if not runs:
                # Defensive: a step arrived without a run being opened first.
                runs = [{"started_at": now, "steps": []}]
            runs[-1]["steps"] = _upsert(runs[-1].get("steps", []))
            current["refresh_pipeline_runs"] = runs
        else:
            current["pipeline_steps"] = _upsert(current.get("pipeline_steps", []))

        current.update(
            {
                "space_id": space_id,
                "status": status,
                "current_step": step,
                "updated_at": now,
            }
        )
        if extra:
            current.update(extra)
        self._facade._write_status(space_id, current)


def _model_metadata(region: str | None = None) -> dict[str, Any]:
    """Space-level Bedrock model identity, written by every operation on the space.

    Always the summarization model, which writes the space's descriptions,
    so the field stays stable when the overview or chat use another model.
    Needed so users can compute actual token cost from the AWS Bedrock
    pricing page. Each workload can use its own model, so the per-operation
    ``by_model`` token records are the authoritative per-model breakdown.
    """
    from ..core.llm_settings import Workload
    from ..core.llm_settings import resolve as resolve_llm_settings

    return {
        "model_id": resolve_llm_settings(Workload.SUMMARIZATION).model_id,
        "region": region or require_config("llm.providers.bedrock.region"),
    }


def _creation_usage(summary_stats: dict[str, Any] | None, kb: Any) -> dict[str, Any] | None:
    """The space_creation token record: summarization plus business vocabulary.

    Business vocabulary runs during analysis, before summarization, and its
    usage is carried in the knowledge base's analysis metadata.
    """
    metadata = getattr(kb, "analysis_metadata", None)
    business_context = (
        metadata.get("business_context_usage") if isinstance(metadata, dict) else None
    )
    return operation_usage([summary_stats or {}, business_context or {}])


def _record_recurring_usage(
    existing: dict[str, Any] | None,
    run_usage: dict[str, Any] | None,
    *,
    trigger: str,
    count_key: str = "generation_count",
    last_key: str = "last_generation",
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Fold one run's token usage into a recurring per-operation record.

    Recurring operations (Space Overview regeneration, and later space
    refresh) run many times against the same space. This keeps a running
    ``cumulative`` total, a monotonically increasing count, the most recent
    run, and a bounded ``recent`` history. Returns the new record; callers
    store it under the appropriate ``token_usage`` key.
    """
    from ..core.token_usage import TokenUsage

    existing = existing or {}
    cumulative = TokenUsage.from_dict(existing.get("cumulative"))
    cumulative.merge(TokenUsage.from_dict(run_usage))

    last = dict(run_usage or {})
    last["at"] = datetime.now(timezone.utc).isoformat()
    last["trigger"] = trigger
    if extra:
        last.update(extra)

    limit = int(require_config("pricing.recent_history_limit"))
    recent = list(existing.get("recent", []))
    recent.append(last)
    if limit > 0:
        recent = recent[-limit:]

    return {
        "cumulative": cumulative.to_dict(),
        count_key: int(existing.get(count_key, 0)) + 1,
        last_key: last,
        "recent": recent,
    }
