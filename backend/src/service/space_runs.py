"""Space runs: starting the analysis of a git repository and refreshing an analyzed space."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from botocore.exceptions import ClientError

from ..analysis.git_ops import redact_git_url
from ..analysis.run_checkpoint import (
    CheckpointLoader,
    CheckpointWriter,
    ResumeState,
    code_fingerprint,
)
from ..authz.repo_key import repo_key
from ..core.config import require_config
from ..core.logging_utils import get_logger
from ..gitcreds.providers import get_provider
from ..persistence.conditional_store import ConditionalStoreError
from ..persistence.knowledge_base_manager import KnowledgeBaseManager
from .analysis_resume import resume_analysis
from ..analysis.refresh.phase_state import record_interrupted_usage
from .errors import (
    PipelineCapacityError,
    ServiceError,
    SpaceLockUnavailableError,
    SpaceNotFoundError,
)
from .estimates import estimates_of
from .git_access import build_git_env, lookup_repo_visibility
from .git_url_policy import validate_git_url
from .pipeline_pool import pipeline_pool
from .space_lock import LockLease, RunControl
from .space_lock_scope import lock_held_until_submitted, run_locked

if TYPE_CHECKING:
    from .codekb_service import CodeKBService

logger = get_logger(__name__)

# The lock operations that are runs a user can stop; an overview, a settings change and a delete are not.
STOPPABLE_OPERATIONS = frozenset({"analysis", "upload_analysis", "refresh"})


@dataclass(frozen=True)
class StopOutcome:
    """What a stop request found: a run asked to stop, or the reason there was none."""

    stopping: bool
    operation: str | None = None
    reason: str | None = None


class SpaceRuns:
    """Starts the analysis of a new git space and refreshes an existing one on the pipeline pool."""

    def __init__(self, facade: "CodeKBService", kb_manager: KnowledgeBaseManager) -> None:
        self._facade = facade
        self.kb_manager = kb_manager
        # Handed from the request that starts a refresh to its worker. The facade's worker
        # signature is pinned, and the lock allows one refresh per space, so the space id is the key.
        self._refresh_actor_subs: dict[str, str | None] = {}

    def start_analysis(
        self,
        git_url: str,
        branch: str | None = None,
        summarize: bool = False,
        omit_low_business_relevance: bool = False,
        space_name: str | None = None,
        created_by: str | None = None,
        actor_sub: str | None = None,
        visibility: str | None = None,
        overview_language: str | None = None,
        analysis_language: str | None = None,
        estimate_id: str | None = None,
    ) -> dict[str, Any]:
        """Create a new space from a Git repository and start analysis.

        Returns immediately with SUBMITTED status. ``visibility`` may be supplied
        by the create gate to skip a second provider call; else looked up here.
        A finished estimate of the caller named by ``estimate_id`` is recorded on the status.

        Raises ServiceError (before any status write) if the URL scheme is not
        allowed or the saved git token is rejected.
        """
        git_url = validate_git_url(git_url)
        space_id = self._facade._generate_unique_space_id(git_url, from_git_url=True)
        logger.info(f"Starting analysis: space={space_id}, repo={git_url}, branch={branch}")

        # Record visibility before any status write; a rejected token raises here.
        if visibility is None:
            visibility = lookup_repo_visibility(git_url, actor_sub)
        logger.info(f"Repo visibility: space={space_id}, visibility={visibility}")

        # Write initial status to S3
        initial_status: dict[str, Any] = {
            "space_id": space_id,
            "status": "ANALYZING",
            "git_url": git_url,
            "branch": branch,
            "omit_low_business_relevance": omit_low_business_relevance,
            "visibility": visibility,
            "provider": get_provider(git_url),
            "repo_key": repo_key(git_url),
            "started_at": datetime.now(timezone.utc).isoformat(),
        }
        if space_name:
            initial_status["space_name"] = space_name
        if created_by:
            initial_status["created_by"] = created_by
            initial_status["admitted_by"] = created_by
        if actor_sub:
            initial_status["created_by_sub"] = actor_sub
        # Output languages are set once here, stored verbatim (resolution
        # validates at use). Unset stays absent, not null.
        if overview_language is not None:
            initial_status["overview_language"] = overview_language
        if analysis_language is not None:
            initial_status["analysis_language"] = analysis_language

        source_dir = self._facade._analysis_work_path(space_id)
        lock = self._facade.space_lock
        # Reserve before the first status write: a 429 must not leave an
        # ANALYZING space behind. The lock follows the write, so no lock.json ever
        # exists under a prefix without a status.json.
        with pipeline_pool().reserve("analysis", space_id) as slot:
            if estimate := estimates_of(self._facade).consume(estimate_id, actor_sub):
                initial_status["estimate"] = estimate
            self._facade._write_status(space_id, initial_status)
            undo = lambda: self._facade._write_status(  # noqa: E731
                space_id,
                {
                    **initial_status,
                    "status": "FAILED",
                    "error": self._facade._JOB_START_FAILED,
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                },
            )
            with (
                self._facade._undo_unless_submitted(slot, undo),
                lock_held_until_submitted(lock, space_id, "analysis") as lease,
            ):
                run_locked(
                    lock,
                    lease,
                    slot,
                    self._facade._run_pipeline,
                    space_id,
                    source_dir,
                    summarize,
                    omit_low_business_relevance,
                    lambda: self._facade._acquire_source_git(
                        space_id, source_dir, git_url, branch, actor_sub=actor_sub
                    ),
                    stoppable=True,
                )

        return {
            "space_id": space_id,
            "git_url": redact_git_url(git_url),
            "branch": branch,
            "status": "SUBMITTED",
            "message": "Analysis started. Poll GET /api/spaces/{id}/status for progress.",
        }

    def refresh_space(
        self,
        space_id: str,
        actor: str | None = None,
        actor_sub: str | None = None,
    ) -> dict[str, Any]:
        """Trigger a Space Refresh for an existing git-sourced Space.

        Reads prior status.json to validate that the Space exists, is READY,
        REFRESH_FAILED or STOPPED, and is git-sourced.
        Raises SpaceNotFoundError if no status.json exists.
        Raises ServiceError(status_code=409) if current status is neither, or if
        another request changed status.json between the read and the REFRESHING write.
        Raises ServiceError(status_code=400) if prior status lacks a git_url (upload-sourced).
        Writes an initial status.json with status=REFRESHING, current_step="clone",
        refresh_started_at=<now>, refresh_actor=<actor>.
        Dispatches _run_refresh_pipeline on the pipeline pool; raises
        PipelineCapacityError (429), before any status write, if the pool is full.
        Returns immediately with {"space_id": ..., "status": "SUBMITTED", "message": ...}.
        """
        # Read and validate prior status
        # The ETag lets the REFRESHING write below fail if another request wrote first.
        prior_status, etag = self._facade._read_status_with_etag(space_id)
        if prior_status is None:
            raise SpaceNotFoundError(space_id)

        # Taken before any state check, so a space held by another kind of operation answers
        # space_busy naming it. An unknown space is refused above, before any lock I/O.
        with lock_held_until_submitted(self._facade.space_lock, space_id, "refresh") as lease:
            return self._start_refresh(space_id, prior_status, etag, actor, actor_sub, lease)

    def stop_run(self, space_id: str) -> StopOutcome:
        """Ask the run that holds the space to stop at its next safe point.

        Raises SpaceNotFoundError for an unknown space and SpaceLockUnavailableError when the
        lock cannot be read or written. A repeated request while the run is stopping is
        answered the same way.
        """
        if self._facade.read_status(space_id) is None:
            raise SpaceNotFoundError(space_id)
        lock = self._facade.space_lock
        try:
            holder = lock.peek(space_id)
            if holder is not None and holder.operation in STOPPABLE_OPERATIONS:
                operation = lock.request_stop(space_id)
            else:
                operation = None
        except ConditionalStoreError as error:
            logger.error("run.stop_failed space=%s error=%s", space_id, error)
            raise SpaceLockUnavailableError() from error
        if operation is None:
            return StopOutcome(stopping=False, reason="nothing_to_stop")
        logger.info("run.stop_requested space=%s operation=%s", space_id, operation)
        return StopOutcome(stopping=True, operation=operation)

    def _start_refresh(
        self,
        space_id: str,
        prior_status: dict[str, Any],
        etag: str | None,
        actor: str | None,
        actor_sub: str | None,
        lease: LockLease,
    ) -> dict[str, Any]:
        current_state = prior_status.get("status") or "UNKNOWN"
        # A failed or stopped refresh never advanced git_commit_hash, so a retry repeats its diff.
        if current_state not in ("READY", "REFRESH_FAILED", "STOPPED"):
            if current_state in ("ANALYZING", "SUMMARIZING", "REFRESHING"):
                raise ServiceError(
                    f"Space '{space_id}' is busy (status: {current_state}). "
                    "Wait for the current operation to finish before refreshing.",
                    status_code=409,
                )
            raise ServiceError(
                f"Space '{space_id}' is not ready (status: {current_state}). "
                "Space refresh requires a successfully analyzed Space.",
                status_code=409,
            )
        # Overview generation keeps the Space READY, and its worker rewrites status.json without a lock.
        if self._facade._overview_run_is_fresh(prior_status):
            raise ServiceError(
                f"Space '{space_id}' is generating its Space Overview. "
                "Wait for it to finish before refreshing.",
                status_code=409,
            )

        git_url = prior_status.get("git_url")
        if not git_url:
            raise ServiceError(
                f"Space '{space_id}' is upload-sourced. "
                f"Space refresh supports git-sourced Spaces only in this release.",
                status_code=400,
            )

        logger.info(
            f"Starting space refresh: space={space_id}, "
            f"prior_commit={prior_status.get('git_commit_hash', 'unknown')}"
        )

        # Write initial REFRESHING status
        now = datetime.now(timezone.utc).isoformat()
        # Append a fresh refresh run to the history. The analysis pipeline_steps
        # and all prior refresh runs are preserved so the UI can show the full
        # timeline: initial space creation + space refresh #1..#N.
        refresh_runs = list(prior_status.get("refresh_pipeline_runs", []))
        refresh_runs.append({"started_at": now, "steps": []})
        initial_status: dict[str, Any] = {
            **prior_status,
            "status": "REFRESHING",
            "current_step": "clone",
            "refresh_pipeline_runs": refresh_runs,
            "refresh_started_at": now,
            "updated_at": now,
        }
        # Drop the legacy single-run field if a prior (old-code) refresh left it.
        initial_status.pop("refresh_pipeline_steps", None)
        # A retry clears the earlier run's error, stop and resume records; this run writes its own.
        for earlier_run_field in (
            "error",
            "stop_reason",
            "stopped_at",
            "failure_reason",
            "resume_pending",
            "resumed",
            "resumed_at",
        ):
            initial_status.pop(earlier_run_field, None)
        if actor:
            initial_status["refresh_actor"] = actor

        # Reserve before the REFRESHING write: a 429 must leave the space READY.
        with pipeline_pool().reserve("refresh", space_id) as slot:
            # Resolve the refreshing user's git credential for this repo's host (if
            # any) and hand the ready-built subprocess env to the worker. Built here,
            # while we still hold the caller's sub, and before the REFRESHING write
            # so the only step between that write and the submit is the submit.
            git_env = build_git_env(git_url, actor_sub)
            try:
                self._facade._write_status(space_id, initial_status, if_match=etag)
            except ClientError as e:
                # Another request changed status.json after our read, e.g. a second refresh won.
                if self._facade._is_precondition_failed(e):
                    raise ServiceError(
                        f"Space '{space_id}' is busy: another operation started first. "
                        "Wait for it to finish before refreshing.",
                        status_code=409,
                    ) from e
                raise
            # Nothing has run yet, so a refresh that cannot start puts the READY
            # record back, as a 429 leaves it.
            self._refresh_actor_subs[space_id] = actor_sub
            with self._facade._undo_unless_submitted(
                slot, lambda: self._abandon_refresh(space_id, prior_status)
            ):
                run_locked(
                    self._facade.space_lock,
                    lease,
                    slot,
                    self._facade._run_refresh_pipeline,
                    space_id,
                    prior_status,
                    git_env=git_env,
                    stoppable=True,
                )

        return {
            "space_id": space_id,
            "status": "SUBMITTED",
            "message": "Space refresh started. Poll GET /api/spaces/{id}/status for progress.",
        }

    def resume_refresh(self, space_id: str, lease: LockLease) -> None:
        """Continue the interrupted refresh of a space whose expired lease this replica took over.

        Returns once the run is submitted; the run then keeps the lease renewed and releases it.
        A space no longer in a resumable state, or with refresh resume switched off, has its
        checkpoint discarded and its lock released. A stop requested while the run waited for
        this resume ends the refresh STOPPED at its first safe point.
        A checkpoint of other code is discarded and the refresh starts again from HEAD. With
        every pipeline slot taken the lease is let run out, so the next sweep tries again.
        """
        lock = self._facade.space_lock
        state = CheckpointLoader(lock.store, space_id).load()
        if state is not None:
            record_interrupted_usage(self._facade, space_id, state)
        status = self._facade._read_status(space_id)
        if state is None or not _is_resumable(status):
            logger.info("refresh.resume.nothing_to_resume space=%s", space_id)
            self._discard_checkpoint(space_id, state)
            lock.release(lease)
            return
        assert status is not None
        checkpoint = state.checkpoint
        if not require_config("refresh.resume.enabled"):
            logger.info("refresh.resume.disabled space=%s", space_id)
            self._facade.status_store.record_interrupted(
                space_id,
                "refresh",
                interrupted="interrupted: the container running it stopped",
                failure_reason="lease_expired",
                resume_pending=False,
            )
            self._discard_checkpoint(space_id, state)
            lock.release(lease)
            return
        prior_status = {
            **status,
            "status": checkpoint.prior_state,
            "vector_count": checkpoint.prior_vector_count,
        }
        if checkpoint.code_fingerprint != code_fingerprint():
            logger.warning("refresh.resume.fingerprint_mismatch space=%s", space_id)
            self._discard_checkpoint(space_id, state)
            state = None
        try:
            with pipeline_pool().reserve("refresh", space_id) as slot:
                git_env = build_git_env(status["git_url"], checkpoint.refresh_actor_sub)
                self._facade._write_status(space_id, _resumed_status(status))
                with self._facade._undo_unless_submitted(
                    slot, lambda: self._facade._write_status(space_id, status)
                ):
                    run_locked(
                        lock,
                        lease,
                        slot,
                        self._run_refresh_pipeline,
                        space_id,
                        prior_status,
                        git_env=git_env,
                        resume=state,
                        stoppable=True,
                    )
        except PipelineCapacityError:
            logger.warning("resume.deferred_pool_full space=%s", space_id)
            lock.expire(lease)

    def resume_analysis(self, space_id: str, lease: LockLease) -> None:
        """Continue the interrupted first analysis of a space whose expired lease this replica took over."""
        resume_analysis(self._facade, space_id, lease)

    def _discard_checkpoint(self, space_id: str, state: ResumeState | None) -> None:
        if state is None:
            return
        writer = CheckpointWriter(
            self._facade.space_lock.store, space_id, state.checkpoint.run_id
        )
        writer.adopt(state.checkpoint)
        writer.discard()

    def _abandon_refresh(self, space_id: str, prior_status: dict[str, Any]) -> None:
        """Put the record back as it was before a refresh that could not start."""
        self._refresh_actor_subs.pop(space_id, None)
        self._facade._write_status(space_id, prior_status)

    def _run_refresh_pipeline(
        self,
        space_id: str,
        prior_status: dict[str, Any],
        git_env: dict[str, str] | None = None,
        control: RunControl | None = None,
        resume: ResumeState | None = None,
    ) -> None:
        """Background worker: construct RefreshOrchestrator and run the pipeline.

        ``git_env`` carries the refreshing user's host-scoped git credential (or
        the credential-free base env), resolved by ``refresh_space``. ``control``
        is checked at the refresh's safe points for a stop request, and a run that has
        one records a resume checkpoint. ``resume`` is what an interrupted run of this
        refresh completed, when this run continues it.

        On uncaught exception, writes REFRESH_FAILED status and logs the error.
        """
        from ..analysis.refresh_orchestrator import RefreshOrchestrator
        from ..vector.s3_vectors_client import S3VectorsClient

        try:
            vectors_client = S3VectorsClient()
            orchestrator = RefreshOrchestrator(
                space_id=space_id,
                prior_status=prior_status,
                kb_manager=self.kb_manager,
                vectors_client=vectors_client,
                codekb_service=self._facade,
                git_env=git_env,
                control=control,
                checkpoint=self._checkpoint_writer(space_id, control),
                refresh_actor_sub=(
                    resume.checkpoint.refresh_actor_sub
                    if resume is not None
                    else self._refresh_actor_subs.pop(space_id, None)
                ),
                resume=resume,
            )
            result = orchestrator.run()

            # run() catches RefreshFailed internally and returns a RefreshResult
            # with final_error_step set rather than raising, so a hard pipeline
            # failure surfaces here rather than in the except block below. The
            # terminal status.json (READY, REFRESH_FAILED or STOPPED) is written by run() itself.
            if result is not None and result.final_error_step and (
                result.final_error_reason != "stopped"
            ):
                logger.error(
                    f"[refresh] Pipeline failed for {space_id} at step "
                    f"'{result.final_error_step}' ({result.final_error_reason})"
                )

        except Exception as e:
            logger.error(f"[refresh] Pipeline failed for {space_id}: {e}", exc_info=True)
            existing = self._facade._read_status(space_id) or {}
            now_iso = datetime.now(timezone.utc).isoformat()
            # Not FAILED: git_commit_hash still names the prior commit, so a retry
            # repeats the same diff.
            failed_status: dict[str, Any] = {
                **existing,
                "space_id": space_id,
                "status": "REFRESH_FAILED",
                "error": f"[refresh] unexpected error: {e}",
                "updated_at": now_iso,
            }
            self._facade._fail_in_progress_refresh_steps(failed_status, now_iso)
            self._facade._write_status(space_id, failed_status)

    def _checkpoint_writer(self, space_id: str, control: RunControl | None) -> CheckpointWriter | None:
        if control is None:
            return None
        return CheckpointWriter(self._facade.space_lock.store, space_id, control.lease.record.run_id)

    def _fail_in_progress_refresh_steps(self, status: dict[str, Any], now_iso: str) -> None:
        """Mark the latest refresh run's in-progress steps failed; otherwise they spin forever."""
        runs = status.get("refresh_pipeline_runs") or []
        for step in runs[-1].get("steps", []) if runs else []:
            if step.get("status") == "in_progress":
                step["status"] = "failed"
                step["updated_at"] = now_iso


def _is_resumable(status: dict[str, Any] | None) -> bool:
    """A refresh still marked running, or recorded failed by a shutdown that handed it over."""
    if status is None:
        return False
    return status.get("status") == "REFRESHING" or (
        status.get("status") == "REFRESH_FAILED" and bool(status.get("resume_pending"))
    )


def _resumed_status(status: dict[str, Any]) -> dict[str, Any]:
    now = datetime.now(timezone.utc).isoformat()
    resumed = {
        field: value
        for field, value in status.items()
        if field not in ("error", "failure_reason", "resume_pending")
    }
    return {**resumed, "status": "REFRESHING", "resumed": True, "resumed_at": now, "updated_at": now}
