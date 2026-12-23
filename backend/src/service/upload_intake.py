"""Upload intake: presigned zip upload URLs and the upload analysis start."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..core.config import get_config
from ..core.logging_utils import get_logger
from ..persistence.knowledge_base_manager import KnowledgeBaseManager
from .errors import ServiceError
from .estimates import estimates_of
from .pipeline_pool import pipeline_pool
from .space_lock_scope import lock_held_until_submitted, run_locked
from .zip_extraction import safe_extract_zip  # noqa: F401  re-exported by codekb_service

if TYPE_CHECKING:
    from .codekb_service import CodeKBService

logger = get_logger(__name__)


def _is_git_dir_member(name: str) -> bool:
    """True if a tar member path is the ``.git`` directory or lives inside it."""
    return ".git" in Path(name).parts


class UploadIntake:
    """Hands out presigned upload URLs and starts the analysis of an uploaded source zip."""

    # A source zip is rejected when its decompressed size exceeds this multiple
    # of the compressed-upload cap -- an effective compression-ratio ceiling
    # (zip-bomb guard). Tied to the upload cap so the two cannot drift apart.
    MAX_DECOMPRESSION_RATIO = 10

    def __init__(
        self,
        facade: "CodeKBService",
        kb_manager: KnowledgeBaseManager,
    ) -> None:
        self._facade = facade
        self.kb_manager = kb_manager

    def _upload_s3_key(self, space_id: str) -> str:
        """S3 key for the temporary upload zip."""
        return f"uploads/{space_id}/source.zip"

    def _max_upload_bytes(self) -> int:
        """Maximum accepted upload-zip size in bytes (from config).

        Fails closed: the cap MUST be configured (it ships in default.yaml);
        a missing value is a misconfiguration, not a reason to silently assume
        a limit. Guards CWE-770 -- the download path reads the whole zip into
        memory, so an oversized object could exhaust worker memory. A
        non-positive configured value disables the check.
        """
        mb = get_config("storage.s3.max_upload_size_mb")
        if mb is None:
            raise RuntimeError(
                "storage.s3.max_upload_size_mb is not configured; refusing to "
                "process uploads without an enforced size cap"
            )
        return int(mb) * 1024 * 1024

    def _max_extract_bytes(self) -> int:
        """Max decompressed size allowed for an uploaded source zip.

        Derived from the compressed-upload cap so raising/lowering the upload
        limit scales this in lock-step. Bounds decompression expansion to guard
        against zip bombs. A non-positive value disables the check.
        """
        return self._facade._max_upload_bytes() * self.MAX_DECOMPRESSION_RATIO

    def generate_upload_url(
        self,
        space_name: str,
        summarize: bool = False,
        omit_low_business_relevance: bool = False,
        created_by: str | None = None,
        actor_sub: str | None = None,
    ) -> dict[str, Any]:
        """Generate a presigned S3 URL for uploading a source zip.

        Returns the space_id, presigned URL, and the S3 key so the frontend
        can PUT the zip directly to S3, then call start_upload_analysis.
        """
        space_id = self._facade._generate_unique_space_id(space_name)
        bucket = self.kb_manager._get_s3_bucket()
        key = self._facade._upload_s3_key(space_id)

        url = self.kb_manager.s3_client.generate_presigned_url(
            "put_object",
            Params={
                "Bucket": bucket,
                "Key": key,
                "ContentType": "application/zip",
            },
            ExpiresIn=3600,  # 1 hour
        )
        logger.info(
            f"Generated presigned PUT URL for s3://{bucket}/{key} (expires in 3600s, "
            f"space_id={space_id})"
        )

        # Write a preliminary status so created_by is captured early
        status_data: dict[str, Any] = {
            "space_id": space_id,
            "status": "PENDING_UPLOAD",
            "source_type": "upload",
            "space_name": space_name,
            "omit_low_business_relevance": omit_low_business_relevance,
            "started_at": datetime.now(timezone.utc).isoformat(),
        }
        if created_by:
            status_data["created_by"] = created_by
        if actor_sub:
            status_data["created_by_sub"] = actor_sub
        self._facade._write_status(space_id, status_data)

        return {
            "space_id": space_id,
            "upload_url": url,
            "s3_key": key,
            "expires_in": 3600,
        }

    def start_upload_analysis(
        self,
        space_id: str,
        space_name: str,
        summarize: bool = False,
        omit_low_business_relevance: bool = False,
        created_by: str | None = None,
        actor_sub: str | None = None,
        overview_language: str | None = None,
        analysis_language: str | None = None,
        estimate_id: str | None = None,
    ) -> dict[str, Any]:
        """Start analysis of an uploaded zip file.

        The zip must already be uploaded to S3 via the presigned URL from generate_upload_url(),
        or be the archive of a finished upload estimate of the caller named by ``estimate_id``.

        Returns immediately with SUBMITTED status.
        """
        logger.info(f"Starting upload analysis: space={space_id}, name={space_name}")

        # Authz gate for the upload route, which accepts an arbitrary space_id.
        # Only the space's creator may drive its upload, and only into the fresh
        # PENDING_UPLOAD slot that generate_upload_url created. It holds
        # regardless of the authz feature switch, and it keeps a later signed-in
        # caller from taking over an existing space's owner key.
        existing_status = self._facade._read_status(space_id) or {}
        existing_owner_sub = existing_status.get("created_by_sub")
        if existing_owner_sub and actor_sub and existing_owner_sub != actor_sub:
            # Non-owner: 404 so we never confirm the space exists (matches the
            # ReadDenied posture in the authz gate).
            raise ServiceError("You do not have access to this space.", status_code=404)
        if existing_status and existing_status.get("status") != "PENDING_UPLOAD":
            # Owner-only reaches here (a non-owner was already rejected above).
            # Re-upload into an existing space is not a supported flow, so return
            # an honest conflict rather than a misleading "no access".
            raise ServiceError(
                f"Space '{space_id}' already exists and cannot be re-uploaded.",
                status_code=409,
            )

        bucket = self.kb_manager._get_s3_bucket()
        upload_key = self._facade._upload_s3_key(space_id)
        estimates = estimates_of(self._facade)
        estimates.stage_upload(estimate_id, actor_sub, upload_key)
        # Verify the upload exists
        logger.debug(f"s3.head_object: s3://{bucket}/{upload_key}")
        try:
            head = self.kb_manager.s3_client.head_object(Bucket=bucket, Key=upload_key)
        except Exception as e:
            logger.warning(f"s3.head_object failed for upload s3://{bucket}/{upload_key}: {e}")
            raise ServiceError(f"Upload not found for space {space_id}. Upload the zip first.")

        # Reject oversized uploads before spawning the worker.
        max_upload_bytes = self._facade._max_upload_bytes()
        content_length = head.get("ContentLength")
        if (
            max_upload_bytes > 0
            and content_length is not None
            and content_length > max_upload_bytes
        ):
            logger.warning(
                f"Rejected oversized upload for space '{space_id}': "
                f"{content_length:,} bytes > limit {max_upload_bytes:,} bytes"
            )
            # Remove the oversized object so it can't be re-submitted or linger.
            try:
                self.kb_manager.s3_client.delete_object(Bucket=bucket, Key=upload_key)
            except Exception as e:
                logger.warning(f"Failed to delete oversized upload s3://{bucket}/{upload_key}: {e}")
            limit_mb = max_upload_bytes // (1024 * 1024)
            actual_mb = content_length / (1024 * 1024)
            self._facade._write_status(
                space_id,
                {
                    **existing_status,
                    "space_id": space_id,
                    "status": "FAILED",
                    "source_type": "upload",
                    "space_name": space_name,
                    "error": (
                        f"Upload is too large ({actual_mb:.1f} MB). "
                        f"Maximum allowed is {limit_mb} MB."
                    ),
                    "started_at": datetime.now(timezone.utc).isoformat(),
                    **{
                        k: existing_status[k]
                        for k in ("overview_language", "analysis_language")
                        if k in existing_status
                    },
                },
            )
            raise ServiceError(
                f"Upload is too large ({actual_mb:.1f} MB). Maximum allowed is {limit_mb} MB."
            )

        # Write initial status
        status_data: dict[str, Any] = {
            "space_id": space_id,
            "status": "ANALYZING",
            "source_type": "upload",
            "space_name": space_name,
            "omit_low_business_relevance": omit_low_business_relevance,
            "started_at": datetime.now(timezone.utc).isoformat(),
        }
        # The owner key is write-once: the PENDING_UPLOAD record written by
        # generate_upload_url wins, so a later caller can never reassign it.
        # created_by_sub is the zip space's owner key for authz.
        effective_created_by = existing_status.get("created_by") or created_by
        if effective_created_by:
            status_data["created_by"] = effective_created_by
        effective_created_by_sub = existing_status.get("created_by_sub") or actor_sub
        if effective_created_by_sub:
            status_data["created_by_sub"] = effective_created_by_sub
        # A language in this request wins; otherwise keep what the PENDING_UPLOAD
        # record already holds. Unset stays absent, not null.
        for _lang_field, _lang_value in (
            ("overview_language", overview_language),
            ("analysis_language", analysis_language),
        ):
            if _lang_value is not None:
                status_data[_lang_field] = _lang_value
            elif _lang_field in existing_status:
                status_data[_lang_field] = existing_status[_lang_field]

        source_dir = self._facade._analysis_work_path(space_id)
        # Reserve before the ANALYZING write: on a 429 the status record and the
        # uploaded zip are untouched, so the same upload can be started again.
        lock = self._facade.space_lock
        # The lock comes before the ANALYZING write: a second start of the same upload that
        # passed the checks above must be refused before it can overwrite this run's status.
        with (
            lock_held_until_submitted(lock, space_id, "upload_analysis") as lease,
            pipeline_pool().reserve("upload_analysis", space_id) as slot,
        ):
            if estimate := estimates.consume(estimate_id, actor_sub):
                status_data["estimate"] = estimate
            self._facade._write_status(space_id, status_data)
            # Nothing has run yet: put the PENDING_UPLOAD record back so the same
            # upload can be started again, as after a 429. With no record to put
            # back, end FAILED instead.
            undo = lambda: self._facade._write_status(  # noqa: E731
                space_id,
                existing_status
                or {
                    **status_data,
                    "status": "FAILED",
                    "error": self._facade._JOB_START_FAILED,
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                },
            )
            with self._facade._undo_unless_submitted(slot, undo):
                run_locked(
                    lock,
                    lease,
                    slot,
                    self._facade._run_pipeline,
                    space_id,
                    source_dir,
                    summarize,
                    omit_low_business_relevance,
                    lambda: self._facade._acquire_source_upload(space_id, source_dir, space_name),
                    stoppable=True,
                )

        return {
            "space_id": space_id,
            "source_type": "upload",
            "status": "SUBMITTED",
            "message": "Analysis started. Poll GET /api/spaces/{id}/status for progress.",
        }
