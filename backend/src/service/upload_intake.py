"""Upload intake: presigned zip upload URLs, the zip-extraction guard and the upload analysis start."""

from __future__ import annotations

import ntpath
import os
import posixpath
import stat
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..core.config import get_config
from ..core.logging_utils import get_logger
from ..persistence.knowledge_base_manager import KnowledgeBaseManager
from .errors import ServiceError
from .pipeline_pool import pipeline_pool
from .space_lock_scope import lock_held_until_submitted, run_locked

if TYPE_CHECKING:
    from .codekb_service import CodeKBService

logger = get_logger(__name__)


def _is_git_dir_member(name: str) -> bool:
    """True if a tar member path is the ``.git`` directory or lives inside it."""
    return ".git" in Path(name).parts


def safe_extract_zip(zf: zipfile.ZipFile, dest: Path, max_extract_bytes: int) -> None:
    """Extract a zip archive into ``dest``, rejecting members that escape it.

    A substring check for ``".."`` is not sufficient: it misses drive-letter
    and UNC prefixes, and it says nothing about link members whose *target*
    points outside the destination. This validates the resolved path of every
    member instead:

    - members whose unix file type is anything other than a regular file or a
      directory (symlink, hardlink, device, fifo, socket) are rejected
    - absolute paths, including Windows drive and UNC forms, are rejected
    - ``realpath(dest / name)`` must land on ``realpath(dest)`` or below it

    All members are validated before anything is written, so an unsafe archive
    leaves no partial extraction behind. Because link members are rejected,
    extraction cannot introduce a symlink that would invalidate the resolved
    paths computed here.

    Raises:
        ValueError: if any member is unsafe, or if the archive's total
            uncompressed size exceeds ``max_extract_bytes`` (a non-positive
            value disables that check). The message is suitable for surfacing
            to the uploader.
    """
    dest.mkdir(parents=True, exist_ok=True)
    dest_root = os.path.realpath(dest)
    prefix = dest_root.rstrip(os.sep) + os.sep

    total_uncompressed = 0
    for info in zf.infolist():
        name = info.filename
        total_uncompressed += info.file_size

        # The unix mode sits in the high 16 bits of external_attr and is only
        # populated by unix-built archives. When the file-type bits are absent
        # (Windows/DOS archives) there is nothing to check, so skip the test
        # rather than reject a legitimate upload.
        mode = info.external_attr >> 16
        file_type = stat.S_IFMT(mode)
        if file_type and file_type not in (stat.S_IFREG, stat.S_IFDIR):
            raise ValueError(f"unsupported member type in zip: {name}")

        # Absolute paths: posix (/etc/...), Windows drive-relative (C:foo),
        # drive-absolute (C:\foo) and UNC (\\server\share\foo). ntpath covers
        # the Windows forms without misreading a colon elsewhere in the name.
        if (
            posixpath.isabs(name)
            or ntpath.isabs(name)
            or ntpath.splitdrive(name)[0]
            or name.startswith("\\")
        ):
            raise ValueError(f"absolute path in zip: {name}")

        resolved = os.path.realpath(os.path.join(dest_root, name))
        if resolved != dest_root and not resolved.startswith(prefix):
            raise ValueError(f"path traversal in zip: {name}")

    # Reject archives whose decompressed size would exhaust the task's
    # ephemeral storage (zip bomb): the compressed size does not bound
    # expansion. A non-positive ``max_extract_bytes`` disables the check.
    if max_extract_bytes > 0 and total_uncompressed > max_extract_bytes:
        raise ValueError(
            f"zip expands to {total_uncompressed} bytes, exceeding the "
            f"{max_extract_bytes}-byte extraction limit"
        )

    zf.extractall(dest)


def extract_zip_flattening_single_root(zip_path: Path, dest: Path, max_extract_bytes: int) -> None:
    """Extract ``zip_path`` into ``dest`` through ``safe_extract_zip``; a lone root folder is flattened.

    Raises:
        zipfile.BadZipFile, ValueError: as ``safe_extract_zip`` and ``zipfile.ZipFile`` do.
    """
    with zipfile.ZipFile(zip_path, "r") as zf:
        safe_extract_zip(zf, dest, max_extract_bytes)
    # Rename to a temp name first to avoid conflicts when a child has
    # the same name as the root dir (e.g. Foo/Foo/...).
    entries = list(dest.iterdir())
    if len(entries) == 1 and entries[0].is_dir():
        single_dir = entries[0]
        tmp = single_dir.with_name(single_dir.name + "__tmp")
        single_dir.rename(tmp)
        for item in tmp.iterdir():
            item.rename(dest / item.name)
        tmp.rmdir()


class UploadIntake:
    """Hands out presigned upload URLs and starts the analysis of an uploaded source zip."""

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
        return self._facade._max_upload_bytes() * self._facade._MAX_DECOMPRESSION_RATIO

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
    ) -> dict[str, Any]:
        """Start analysis of an uploaded zip file.

        The zip must already be uploaded to S3 via the presigned URL
        from generate_upload_url().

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

        # Verify the upload exists
        bucket = self.kb_manager._get_s3_bucket()
        upload_key = self._facade._upload_s3_key(space_id)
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
