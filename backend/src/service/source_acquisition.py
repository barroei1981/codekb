"""Source acquisition: cloning a git repository or extracting an uploaded zip, and archiving the source."""

from __future__ import annotations

import subprocess
import tarfile
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..analysis.git_ops import redact_git_url, run_git
from ..core.logging_utils import get_logger
from ..persistence.knowledge_base_manager import KnowledgeBaseManager
from .errors import ServiceError
from .git_access import _GIT_SUBPROCESS_ENV, build_git_env
from .git_url_policy import validate_git_url
from .upload_intake import _is_git_dir_member
from ..core.link_resolver import MAX_REPORTED_LINKS, is_unsafe_link_member
from .zip_extraction import extract_zip_flattening_single_root

if TYPE_CHECKING:
    from .codekb_service import CodeKBService

logger = get_logger(__name__)


class SourceAcquisition:
    """Brings a space's source code into a local work directory and archives it to S3."""

    def __init__(self, facade: "CodeKBService", kb_manager: KnowledgeBaseManager) -> None:
        self._facade = facade
        self.kb_manager = kb_manager

    def _upload_source_archive(self, space_id: str, source_dir: Path) -> None:
        """Tar the cloned source and upload to S3."""
        archive_path = source_dir.parent / f"{space_id}-source.tar.gz"
        try:
            with tarfile.open(archive_path, "w:gz") as tar:
                # Exclude .git: it carries the remote config (and, historically,
                # any injected credential) and is dead weight for analysis.
                tar.add(
                    source_dir,
                    arcname=".",
                    filter=lambda ti: None
                    if _is_git_dir_member(ti.name) or is_unsafe_link_member(source_dir, ti)
                    else ti,
                )
            bucket = self.kb_manager._get_s3_bucket()
            key = self._facade._source_s3_key(space_id)
            archive_bytes = archive_path.read_bytes()
            logger.debug(
                f"s3.put_object: s3://{bucket}/{key} ({len(archive_bytes):,} bytes, source tarball)"
            )
            self.kb_manager.s3_client.put_object(
                Bucket=bucket,
                Key=key,
                Body=archive_bytes,
            )
            logger.info(
                f"Uploaded source archive to s3://{bucket}/{key} ({len(archive_bytes):,} bytes)"
            )
        finally:
            archive_path.unlink(missing_ok=True)

    def _fetch_remote_refs(
        self, git_url: str, env: dict[str, str] | None = None
    ) -> tuple[list[str], list[str]] | None:
        """Return (branches, tags) for a remote repo via ``git ls-remote``.

        Returns None if the remote can't be reached or listed (network/auth),
        so callers can decide whether to surface or ignore that.
        """
        try:
            result = run_git(
                ["git", "ls-remote", "--heads", "--tags", git_url],
                capture_output=True,
                text=True,
                # ls-remote is measured to be short RTT; also caps how long the
                # create-space button stays disabled.
                timeout=10,
                env=env or _GIT_SUBPROCESS_ENV,
            )
        except subprocess.TimeoutExpired:
            logger.warning(f"ls-remote timed out for {git_url}")
            return None
        if result.returncode != 0:
            logger.warning(f"ls-remote failed for {git_url}: {result.stderr.strip()}")
            return None

        branches: list[str] = []
        tags: list[str] = []
        for line in result.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) != 2:
                continue
            ref = parts[1]
            if ref.endswith("^{}"):  # peeled tag entries
                continue
            if ref.startswith("refs/heads/"):
                branches.append(ref.removeprefix("refs/heads/"))
            elif ref.startswith("refs/tags/"):
                tags.append(ref.removeprefix("refs/tags/"))

        return sorted(branches), sorted(tags)

    def list_remote_branches(self, git_url: str, actor_sub: str | None = None) -> dict[str, Any]:
        """List branches and tags for a remote git repository.

        Raises ServiceError if the remote cannot be reached or listed, so the
        API can return a clear error to the caller. When ``actor_sub`` has a
        stored credential for the repo's host, the caller's own token is used so
        private repos can be listed.
        """
        git_url = validate_git_url(git_url)

        refs = self._facade._fetch_remote_refs(git_url, env=build_git_env(git_url, actor_sub))
        if refs is None:
            raise ServiceError(
                f"Could not list branches for {redact_git_url(git_url)}. Check that the URL is "
                "correct and the repository is reachable. For a private repository, save a "
                "credential with access to it on the Git credentials page."
            )
        branches, tags = refs
        return {"git_url": redact_git_url(git_url), "branches": branches, "tags": tags}

    def _validate_remote_branch(
        self, git_url: str, branch: str, env: dict[str, str] | None = None
    ) -> str | None:
        """Check that ``branch`` exists on the remote.

        Returns None if the branch (or tag) exists, otherwise a human-readable
        error message that includes a sample of the available branches. If the
        remote cannot be reached we return None and let the subsequent clone
        surface the real connectivity/auth error.
        """
        refs = self._facade._fetch_remote_refs(git_url, env=env)
        if refs is None:
            # Could not list refs (network/auth). Don't block — let clone report it.
            return None

        branches, tags = refs
        if branch in branches or branch in tags:
            return None

        sample = ", ".join(branches[:10])
        more = f" (and {len(branches) - 10} more)" if len(branches) > 10 else ""
        return (
            f"Branch '{branch}' not found in {redact_git_url(git_url)}. "
            f"Available branches/tags: {sample}{more}"
        )

    def _acquire_source_git(
        self,
        space_id: str,
        source_dir: Path,
        git_url: str,
        branch: str | None = None,
        actor_sub: str | None = None,
    ) -> dict[str, Any] | None:
        """Acquire source code by cloning a git repository.

        If ``branch`` is None or empty, the repository's default branch is used
        (rather than assuming "main", which fails for repos whose default branch
        has a different name).

        When ``actor_sub`` has a stored credential for the repo's host, the
        caller's token is injected (host-scoped ``http.extraHeader``) so private
        repos clone; otherwise the clone runs credential-free as before.

        Returns source-specific metadata for the final status, or None on failure.
        """
        self._facade._update_pipeline_status(space_id, "ANALYZING", "clone", "in_progress")

        # Resolve the caller's git credential for this host, if any. Built once
        # and reused for branch validation and the clone.
        git_env = build_git_env(git_url, actor_sub)

        # Normalize the branch: trim surrounding whitespace/newlines that often
        # sneak in via copy-paste. A value like "b-8.0.x " would otherwise be
        # passed verbatim to git and fail with a misleading "Remote branch not
        # found" error that looks identical to a typo.
        branch = branch.strip() if branch else None

        # If a branch was requested, validate it against the remote first so we
        # can return a clear, actionable error (and the list of available
        # branches) instead of a raw git failure after a wasted clone attempt.
        if branch:
            validation_error = self._validate_remote_branch(git_url, branch, env=git_env)
            if validation_error:
                logger.error(f"[worker] Branch validation failed: {validation_error}")
                self._facade._update_pipeline_status(
                    space_id,
                    "FAILED",
                    "clone",
                    "failed",
                    extra={"error": validation_error},
                )
                return None

        branch_desc = branch if branch else "default"
        logger.info(f"[worker] Cloning {git_url} (branch={branch_desc}) into {source_dir}")

        cmd = ["git", "clone", "--depth", "1"]
        if branch:
            cmd += ["--branch", branch]
        cmd += ["--", git_url, str(source_dir)]
        result = run_git(cmd, capture_output=True, text=True, timeout=300, env=git_env)
        if result.returncode != 0:
            error_msg = result.stderr.strip() or "git clone failed"
            logger.error(f"[worker] Clone failed: {error_msg}")
            self._facade._update_pipeline_status(
                space_id,
                "FAILED",
                "clone",
                "failed",
                extra={
                    "error": "Git clone failed. Check the repository URL, branch, and access, then try again."
                },
            )
            return None
        self._facade._update_pipeline_status(space_id, "ANALYZING", "clone", "completed")

        # Capture the exact commit hash for reproducibility
        commit_hash = None
        try:
            hash_result = run_git(
                ["git", "-C", str(source_dir), "rev-parse", "HEAD"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if hash_result.returncode == 0:
                commit_hash = hash_result.stdout.strip()
                self._facade._update_pipeline_status(
                    space_id,
                    "ANALYZING",
                    "clone",
                    "completed",
                    extra={"git_commit_hash": commit_hash},
                )
        except Exception as e:
            logger.warning(f"[worker] Failed to capture commit hash: {e}")

        # Resolve the actual branch name if it wasn't explicitly requested
        resolved_branch = branch
        if not resolved_branch:
            try:
                branch_result = run_git(
                    ["git", "-C", str(source_dir), "rev-parse", "--abbrev-ref", "HEAD"],
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                if branch_result.returncode == 0:
                    resolved_branch = branch_result.stdout.strip() or None
            except Exception as e:
                logger.warning(f"[worker] Failed to resolve default branch: {e}")

        logger.info(f"[worker] Clone complete: {source_dir} (commit={commit_hash})")
        self._upload_source_archive(space_id, source_dir)

        return {
            "git_url": git_url,
            "git_commit_hash": commit_hash,
            "branch": resolved_branch,
        }

    def _acquire_source_upload(
        self, space_id: str, source_dir: Path, space_name: str
    ) -> dict[str, Any] | None:
        """Acquire source code by downloading and extracting an uploaded zip.

        Returns source-specific metadata for the final status, or None on failure.
        """
        self._facade._update_pipeline_status(space_id, "ANALYZING", "extract", "in_progress")
        bucket = self.kb_manager._get_s3_bucket()
        upload_key = self._facade._upload_s3_key(space_id)

        logger.info(f"[worker] Downloading upload from s3://{bucket}/{upload_key}")
        logger.debug(f"s3.get_object: s3://{bucket}/{upload_key}")
        try:
            resp = self.kb_manager.s3_client.get_object(Bucket=bucket, Key=upload_key)
            zip_bytes = resp["Body"].read()
            logger.debug(f"s3.get_object ok: s3://{bucket}/{upload_key} ({len(zip_bytes):,} bytes)")
        except Exception as e:
            logger.error(
                f"s3.get_object failed for upload s3://{bucket}/{upload_key}: {e}",
                exc_info=True,
            )
            self._facade._update_pipeline_status(
                space_id,
                "FAILED",
                "extract",
                "failed",
                extra={"error": f"Failed to download upload: {e}"},
            )
            return None

        # Write zip to temp file and extract
        zip_path = source_dir.parent / f"{space_id}-upload.zip"
        try:
            zip_path.write_bytes(zip_bytes)
            skipped_links = extract_zip_flattening_single_root(
                zip_path, source_dir, self._facade._max_extract_bytes()
            )
        except (zipfile.BadZipFile, ValueError) as e:
            logger.warning(
                f"[worker] Rejected upload for space '{space_id}' "
                f"from s3://{bucket}/{upload_key}: {e}"
            )
            self._facade._update_pipeline_status(
                space_id,
                "FAILED",
                "extract",
                "failed",
                extra={"error": f"Invalid zip file: {e}"},
            )
            return None
        finally:
            zip_path.unlink(missing_ok=True)

        # Extraction never creates a link, so the scan cannot find these on disk.
        self._facade._update_pipeline_status(
            space_id,
            "ANALYZING",
            "extract",
            "completed",
            extra={
                "upload_skipped_links": [
                    link._asdict() for link in skipped_links[:MAX_REPORTED_LINKS]
                ]
            }
            if skipped_links
            else None,
        )
        logger.info(f"[worker] Extracted upload to {source_dir}")

        self._upload_source_archive(space_id, source_dir)

        # Clean up the upload zip from S3
        try:
            self.kb_manager.s3_client.delete_object(Bucket=bucket, Key=upload_key)
        except Exception as e:
            logger.warning(
                f"[worker] Failed to clean up upload zip s3://{bucket}/{upload_key}: {e}"
            )

        return {
            "source_type": "upload",
            "space_name": space_name,
        }
