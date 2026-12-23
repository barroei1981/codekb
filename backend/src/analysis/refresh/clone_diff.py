"""Refresh phase 1: bring the prior commit into the clone, diff it and scan the tree."""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ...core.link_resolver import LinkResolver, skip_metadata
from ...core.codekb_ignore import ignore_set_for_refresh
from ...core.file_utils import FileScanner, discard_directory
from ...core.language_patterns import language_patterns_for_refresh
from ...core.logging_utils import get_logger
from ...core.models import ChangeType, FileChange, Component
from ..errors import GitCommandError, RefreshFailed
from ..git_ops import redact_git_url

if TYPE_CHECKING:
    from .context import RefreshContext

logger = get_logger(__name__)


def step_clone(
    ctx: RefreshContext,
    validate_git_url: Callable[[str], str],
    url_error: type[Exception],
    work_dir_kind: str,
) -> None:
    """Clone the repository at HEAD and record the new commit hash.

    Uses git_ops.clone_shallow to re-clone the Space's recorded git_url
    at its recorded branch. Records the new HEAD SHA for later diff. A resumed
    refresh clones at the commit its first run recorded instead.

    Raises:
        RefreshFailed: If the clone fails (network error, bad URL, timeout).
    """
    git_url = ctx.prior_status.get("git_url", "")
    branch = ctx.prior_status.get("branch") or None

    # Re-validate the stored URL before re-cloning. It passed validation when
    # the space was created, but DNS can change in between: an allowlisted
    # host that resolved to a public address then could later rebind to an
    # internal, loopback or cloud-metadata address. Re-running the full SSRF
    # validation (scheme + host allowlist + post-resolution address guard)
    # here resolves-and-rejects on every refresh clone, not just the first.
    try:
        git_url = validate_git_url(git_url)
    except url_error as exc:
        logger.error(
            "refresh.clone.url_rejected",
            extra={
                "space_id": ctx.space_id,
                "git_url": redact_git_url(git_url),
                "error": str(exc),
            },
        )
        raise RefreshFailed(
            step="clone",
            reason="url_rejected",
            detail=f"stored git_url failed re-validation before refresh: {exc}",
        )

    ctx.codekb_service._update_pipeline_status(ctx.space_id, "REFRESHING", "clone", "in_progress")

    # Prepare a clean clone directory. The "-refresh" suffix puts it outside the
    # source cache's eviction namespace, so nothing reclaims it mid-run; run()'s
    # finally returns it. Asking the provider for the path keeps that naming in
    # one place rather than rebuilt from a literal here.
    clone_dir = ctx.codekb_service.source_provider.work_path(ctx.space_id, work_dir_kind)
    discard_directory(clone_dir)
    ctx._clone_dir = clone_dir

    # One of the two points where the local cache grows. make_room only enforces
    # the size ceiling against existing cache entries — the incoming clone's size
    # isn't known yet — so peak disk can still exceed the ceiling by one repo.
    # Free disk space is deliberately not consulted. Never raises.
    ctx.codekb_service.source_provider.make_room(incoming_space_id=ctx.space_id)

    try:
        if ctx._resume is None:
            new_commit_hash = ctx.git_ops.clone_shallow(
                git_url, branch, clone_dir, env=ctx.git_env
            )
        else:
            new_commit_hash = clone_at_commit(
                ctx.git_ops,
                git_url,
                branch,
                clone_dir,
                ctx._resume.checkpoint.new_commit,
                ctx.git_env,
            )
    except GitCommandError as exc:
        logger.error(
            "refresh.clone.failed",
            extra={
                "space_id": ctx.space_id,
                "git_url": redact_git_url(git_url),
                "branch": branch,
                "error": str(exc),
            },
        )
        raise RefreshFailed(
            step="clone",
            reason="clone_failed",
            detail=f"git clone failed: {exc.stderr or str(exc)}",
        )
    except subprocess.TimeoutExpired:
        logger.error(
            "refresh.clone.timeout",
            extra={
                "space_id": ctx.space_id,
                "git_url": redact_git_url(git_url),
                "branch": branch,
            },
        )
        raise RefreshFailed(
            step="clone",
            reason="clone_timeout",
            detail="git clone timed out",
        )

    # Kept in memory only: status.json gets it once the refresh has fully applied.
    ctx._new_commit_hash = new_commit_hash

    ctx.codekb_service._update_pipeline_status(
        ctx.space_id, "REFRESHING", "clone", "completed"
    )

    logger.info(
        "refresh.clone.done",
        extra={
            "space_id": ctx.space_id,
            "new_commit_hash": new_commit_hash,
            "git_url": redact_git_url(git_url),
            "branch": branch,
        },
    )


def clone_at_commit(
    git_ops: Any,
    git_url: str,
    branch: str | None,
    dest: Path,
    commit: str,
    env: dict[str, Any] | None,
) -> str:
    """Clone the branch and leave the working tree at ``commit``, which may be behind its head.

    A resumed refresh uses the commit its first run recorded, not whatever the branch holds now.
    """
    head = git_ops.clone_shallow(git_url, branch, dest, env=env)
    if head == commit:
        return head
    git_ops.fetch_specific_sha(dest, "origin", commit, env=env)
    git_ops.checkout_detached(dest, commit, env=env)
    return commit


def step_remediate_depth(ctx: RefreshContext) -> None:
    """Fetch the last indexed commit into the shallow clone so refresh_diff can use it.

    Raises:
        RefreshFailed: If no prior commit is recorded or it can't be fetched.
    """
    ctx.codekb_service._update_pipeline_status(
        ctx.space_id, "REFRESHING", "remediate_depth", "in_progress"
    )

    prior_sha = ctx._prior_commit_hash
    clone_dir = ctx._clone_dir
    assert clone_dir is not None, "clone step must run before remediate_depth"

    if not prior_sha:
        raise RefreshFailed(
            step="remediate_depth",
            reason="no_prior_commit",
            detail=(
                "Space has no prior git_commit_hash; space refresh requires a prior commit. "
                "Delete this Space and create it again to re-index it from scratch."
            ),
        )

    try:
        ctx.git_ops.fetch_specific_sha(clone_dir, "origin", prior_sha, env=ctx.git_env)
    except GitCommandError as exc:
        logger.error(
            "refresh.remediate_depth.failed",
            extra={"space_id": ctx.space_id, "prior_commit_hash": prior_sha, "error": str(exc)},
        )
        if "unadvertised object" in (exc.stderr or ""):
            # Protocol v0/v1 servers refuse fetching by SHA unless configured to allow it.
            remedy = (
                "The git server refuses to fetch a commit by SHA. Allow it on the server "
                "(uploadpack.allowReachableSHA1InWant) or enable git protocol v2."
            )
        else:
            remedy = "If the branch history was rewritten, delete this Space and create it again."
        raise RefreshFailed(
            step="remediate_depth",
            reason="prior_commit_unavailable",
            detail=(
                f"Could not fetch the last indexed commit {prior_sha[:12]}: "
                f"{exc.stderr or exc}. {remedy}"
            ),
        )
    except subprocess.TimeoutExpired:
        logger.error(
            "refresh.remediate_depth.timeout",
            extra={"space_id": ctx.space_id, "prior_commit_hash": prior_sha},
        )
        raise RefreshFailed(
            step="remediate_depth",
            reason="fetch_timeout",
            detail="Fetching the last indexed commit timed out.",
        )

    ctx.codekb_service._update_pipeline_status(
        ctx.space_id, "REFRESHING", "remediate_depth", "completed"
    )


def _without_links(clone_dir: Path, file_changes: list[FileChange]) -> list[FileChange]:
    """Keep the parse away from links; a file that became one has its components removed."""
    resolver = LinkResolver(clone_dir)
    kept: list[FileChange] = []
    for change in file_changes:
        if change.change_type == ChangeType.REMOVED or resolver.is_regular_inside_root(
            clone_dir / change.path
        ):
            kept.append(change)
        elif change.change_type == ChangeType.MODIFIED:
            kept.append(FileChange(path=change.path, change_type=ChangeType.REMOVED))
    return kept


def step_refresh_diff(ctx: RefreshContext) -> None:
    """Compute file-level changes between the prior and new commits.

    Calls git_ops.diff_name_status to get the list of changed files,
    classifies them by change type, and writes the refresh_diff pipeline
    step with file counts.

    Populates ctx._file_changes for use by subsequent steps.

    Raises:
        RefreshFailed: If git diff fails (subprocess error, timeout).
    """
    ctx.codekb_service._update_pipeline_status(
        ctx.space_id, "REFRESHING", "refresh_diff", "in_progress"
    )

    clone_dir = ctx._clone_dir
    prior_sha = ctx._prior_commit_hash
    new_sha = ctx._new_commit_hash
    assert clone_dir is not None, "clone step must run before refresh_diff"
    assert prior_sha is not None, "remediate_depth step must run before refresh_diff"
    assert new_sha is not None, "clone step must set _new_commit_hash"

    try:
        file_changes = ctx.git_ops.diff_name_status(clone_dir, prior_sha, new_sha)
    except GitCommandError as exc:
        logger.error(
            "refresh.diff.failed",
            extra={
                "space_id": ctx.space_id,
                "prior_commit_hash": prior_sha,
                "new_commit_hash": new_sha,
                "error": str(exc),
            },
        )
        raise RefreshFailed(
            step="refresh_diff",
            reason="diff_failed",
            detail=f"git diff failed: {exc.stderr or str(exc)}",
        )
    except subprocess.TimeoutExpired:
        logger.error(
            "refresh.diff.failed",
            extra={
                "space_id": ctx.space_id,
                "prior_commit_hash": prior_sha,
                "new_commit_hash": new_sha,
                "error": "git diff timed out",
            },
        )
        raise RefreshFailed(
            step="refresh_diff",
            reason="diff_failed",
            detail="git diff timed out",
        )

    # A space keeps the exclusion patterns it was created with for its whole
    # life, so filter the diff with those, not with the current config.
    scanner = ctx._space_scanner()
    file_changes = [fc for fc in file_changes if not scanner.is_excluded_path(fc.path)]
    file_changes = _without_links(clone_dir, file_changes)

    # Classify files by change type
    added_count = sum(1 for fc in file_changes if fc.change_type == ChangeType.ADDED)
    modified_count = sum(1 for fc in file_changes if fc.change_type == ChangeType.MODIFIED)
    removed_count = sum(1 for fc in file_changes if fc.change_type == ChangeType.REMOVED)

    # Store for subsequent steps
    ctx._file_changes = file_changes

    # Write pipeline step with file counts
    ctx.codekb_service._update_pipeline_status(
        ctx.space_id,
        "REFRESHING",
        "refresh_diff",
        "completed",
        extra={
            "refresh_diff": {
                "added_files": added_count,
                "modified_files": modified_count,
                "removed_files": removed_count,
                "unchanged_files": 0,  # computed later in merge step when prior KB is loaded
                "total_changed_files": added_count + modified_count + removed_count,
            },
        },
    )

    logger.info(
        "refresh.diff.done",
        extra={
            "space_id": ctx.space_id,
            "prior_commit_hash": prior_sha,
            "new_commit_hash": new_sha,
            "added_files": added_count,
            "modified_files": modified_count,
            "removed_files": removed_count,
        },
    )


def space_scanner(ctx: RefreshContext, languages: set[str] | None = None) -> FileScanner:
    """A scanner filtered the way this space was created, not the way config is now.

    A space keeps its exclusion patterns for its whole life. A scanner built
    without them silently applies the current defaults, so a scan can select a
    file the committed KB never analysed — which, for the part map, re-keys
    components a full index would leave alone. The clone's .codekbignore is
    read on every run, so an edit to it takes effect at the next refresh.
    """
    assert ctx._clone_dir is not None, "clone step must set _clone_dir"
    scanner = FileScanner(exclude_patterns=ignore_set_for_refresh(ctx.prior_status, ctx._clone_dir))
    scanner.set_language_patterns(language_patterns_for_refresh(ctx.prior_status), ctx._clone_dir)
    if languages is not None:
        scanner.set_available_languages(languages)
    return scanner


def whole_tree_totals(
    ctx: RefreshContext, clone_dir: Path, components: list[Component]
) -> dict[str, Any]:
    """Whole-clone totals, as a full index records them; the parse saw only changed files."""
    languages = ctx._current_language_set or ctx._compute_current_language_set()
    scanner = ctx._space_scanner(set(languages))
    scanned = scanner.scan_directory(clone_dir)
    prior_metadata = ctx._prior_kb.analysis_metadata if ctx._prior_kb else None
    reparsed = {fc.path for fc in ctx._file_changes}
    # Unchanged files keep the prior run's outcome; older spaces have no record, so count all.
    unparsed = {
        path
        for path in (prior_metadata or {}).get("unparsed_files", [])
        if path not in reparsed
    } | ctx._parse_dropped_paths
    files_analyzed = 0
    total_lines = 0
    detected: set[str] = set()
    for path in scanned:
        if path.relative_to(clone_dir).as_posix() in unparsed:
            continue
        try:
            # Creation's CodeAnalyzer counts lines this way.
            lines = path.read_text(errors="replace").count("\n") + 1
        except OSError:
            # Creation also leaves out a file it can't read.
            continue
        files_analyzed += 1
        total_lines += lines
        language = scanner.detect_language(path)
        if language:
            detected.add(language)
    return {
        "files_analyzed": files_analyzed,
        "total_components": len(components),
        "total_lines": total_lines,
        "languages_detected": sorted(detected),
        **skip_metadata(scanner),
        "unparsed_files": sorted(unparsed),
    }
