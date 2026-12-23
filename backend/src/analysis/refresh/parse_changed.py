"""Refresh phase 3: re-parse the changed files and qualify Dart libraries."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from ...core.codekb_ignore import ignore_set_for_refresh
from ...core.language_patterns import language_patterns_for_refresh
from ...core.logging_utils import get_logger
from ...core.models import ChangeType, Component, FileChange, IdScheme, resolve_id_scheme
from ..errors import RefreshFailed
from .language_set import changed_dart_paths, partition_generated_files
from .paths import DART_SUFFIX, legacy_prefix_id

if TYPE_CHECKING:
    from .context import RefreshContext

logger = get_logger(__name__)


def prepare_dart_library_qualification(
    ctx: RefreshContext, clone_dir: Path
) -> dict[str, Any] | None:
    """Build the Dart library qualifier and widen the changed set for it.

    Without this a refresh wrote part-file IDs back UNPREFIXED and the catalog
    dropped the collision — 540 identities on flutter/packages. The map needs the
    whole Dart set, so the clone is re-listed through FileScanner with a full
    index's exclusions; a changed parent's part files join as MODIFIED.
    """
    if not changed_dart_paths(ctx):
        return None

    languages = ctx._current_language_set or ctx._compute_current_language_set()
    scanner = ctx._space_scanner(set(languages))
    try:
        scanned = scanner.scan_directory(clone_dir)
    except Exception as exc:
        # The delta itself does not depend on this listing, so a scan that
        # cannot run leaves the refresh to proceed as an ordinary delta
        # rather than failing it. The part files it would have
        # re-keyed keep their prior identities, which is the defect this
        # method exists to fix — so it is logged as a warning, not debug.
        logger.warning(
            "refresh.dart_libraries.scan_failed",
            extra={"space_id": ctx.space_id, "error": str(exc)},
        )
        return {"scanned": False, "reason": "scan_failed"}

    dart_files = [f for f in scanned if f.suffix.lower() == DART_SUFFIX]
    if not dart_files:
        # A Dart file changed but the scan selects none of them — every one
        # was excluded, generated or oversized. Nothing to qualify, and the
        # second gate mirrors `analyze_directory`'s `has_dart_files`.
        return {"scanned": True, "dart_files": 0}

    from ..dart_libraries import DartLibraryQualifier

    qualifier = DartLibraryQualifier(clone_dir, dart_files)
    ctx._dart_qualifier = qualifier

    analysed_relative: set[str] = set()
    for file_path in dart_files:
        try:
            analysed_relative.add(str(file_path.relative_to(clone_dir)))
        except ValueError:
            continue

    already_selected = {fc.path for fc in ctx._file_changes}
    candidates = set(qualifier.qualified_part_paths)
    candidates.update(record.part_path for record in qualifier.unresolved_records)
    injected = sorted((candidates & analysed_relative) - already_selected)

    ctx._injected_part_paths = frozenset(injected)
    ctx._file_changes = list(ctx._file_changes) + [
        FileChange(path, ChangeType.MODIFIED) for path in injected
    ]

    report = {
        "scanned": True,
        "dart_files": len(dart_files),
        "changed_dart_files": len(changed_dart_paths(ctx)) - len(injected),
        "active": qualifier.active,
        "qualified_part_files": len(qualifier.qualified_part_paths),
        "unresolved_parts": len(qualifier.unresolved_records),
        "files_reprocessed_for_part_libraries": len(injected),
    }

    if injected:
        # A refresh that reprocesses files the commit did not touch explains
        # itself, so a run larger than the diff is explained rather than
        # surprising.
        logger.info(
            "refresh.dart_libraries.widened",
            extra={"space_id": ctx.space_id, **report},
        )
    else:
        logger.info(
            "refresh.dart_libraries.done",
            extra={"space_id": ctx.space_id, **report},
        )
    return report


def step_parse_changed(ctx: RefreshContext) -> None:
    """Parse components from all ADDED and MODIFIED files.

    Runs creation's CodeAnalyzer.analyze_directory on the changed set
    (added_files ∪ modified_files) and stores the components in
    ctx._parsed_components for the merge step. Files creation would skip
    (unsupported language, over the size cap, unparseable) are skipped here
    too; they do not fail the pipeline.

    Raises:
        RefreshFailed: If a critical error prevents parsing from completing.
    """
    ctx.codekb_service._update_pipeline_status(
        ctx.space_id, "REFRESHING", "parse_changed", "in_progress"
    )

    clone_dir = ctx._clone_dir
    assert clone_dir is not None, "clone step must run before parse_changed"

    # Dart split libraries, before the changed set is read: a part file's
    # library prefix is a cross-file fact the changed set cannot supply, and a
    # changed parent re-keys part files the diff never mentions. Builds the
    # qualifier over the whole clone and widens ctx._file_changes, so the
    # selection below and _step_merge both see the widened set.
    dart_report = ctx._prepare_dart_library_qualification(clone_dir)

    # Collect files to parse: ADDED and MODIFIED only
    files_to_parse: list[str] = [
        fc.path
        for fc in ctx._file_changes
        if fc.change_type in (ChangeType.ADDED, ChangeType.MODIFIED)
    ]

    # Generated files leave the run here, before any parser sees one, so this
    # path and the full index agree on which files are analysable. Their prior
    # components are still evicted by _step_merge — the diff named them — which
    # is the convergence we want: a touched generated file loses what a
    # pre-exclusion index left behind, landing where a full index would.
    files_to_parse, generated_excluded, generated_paths = partition_generated_files(
        ctx, clone_dir, files_to_parse
    )
    ctx._generated_files_excluded = generated_excluded
    ctx._generated_file_paths_excluded = generated_paths
    generated_total = sum(generated_excluded.values())
    if generated_excluded:
        logger.info(
            "refresh.parse_changed.generated_excluded",
            extra={
                "space_id": ctx.space_id,
                "files_excluded_generated": generated_total,
                "generated_files_excluded": generated_excluded,
            },
        )

    # Counted as excluded, never as a skip or a failure: three conditions with
    # three causes. Absent from the payload when nothing was excluded,
    # matching the scanner's own silent-when-empty reporting.
    generated_extra: dict[str, Any] = (
        {
            "files_excluded_generated": generated_total,
            "generated_files_excluded": generated_excluded,
        }
        if generated_excluded
        else {}
    )

    if not files_to_parse:
        # No files to parse — this is valid (e.g. only removals)
        ctx._parsed_components = []
        ctx._parsed_member_references = []
        ctx.codekb_service._update_pipeline_status(
            ctx.space_id,
            "REFRESHING",
            "parse_changed",
            "completed",
            extra={
                "files_parsed": 0,
                "components_extracted": 0,
                "files_skipped": 0,
                **generated_extra,
                **({"dart_libraries": dart_report} if dart_report is not None else {}),
            },
        )
        logger.info(
            "refresh.parse_changed.done",
            extra={
                "space_id": ctx.space_id,
                "files_parsed": 0,
                "components_extracted": 0,
                "files_skipped": 0,
            },
        )
        return

    from ...catalog.component_catalog import ComponentCatalog, SimpleBusinessBehaviorAnalyzer
    from ..code_analyzer import CodeAnalyzer

    catalog = ComponentCatalog(
        SimpleBusinessBehaviorAnalyzer() if ctx._business_behavior_enabled else None
    )
    # The space's own exclusion patterns, as refresh_diff uses; they also scope the Ruby app scan.
    analyzer = CodeAnalyzer(
        catalog, exclude_patterns=ignore_set_for_refresh(ctx.prior_status, clone_dir)
    )
    analyzer._file_scanner.set_language_patterns(
        language_patterns_for_refresh(ctx.prior_status), clone_dir
    )
    # Regenerate ids under the scheme this space was originally indexed with
    # (resolved from the persisted KB) so freshly parsed ids match the prior
    # ids and the merge stays stable. Existing (pre-scheme) spaces resolve to
    # the legacy V1 scheme; new spaces were indexed under DEFAULT_SCHEME and
    # carry that marker. Root is the clone dir so V2 path hashes are
    # repo-relative and identical to the original full index.
    prior_kb = ctx._ensure_prior_kb()
    scheme = resolve_id_scheme(prior_kb.id_scheme if prior_kb else None)
    kb = analyzer.analyze_directory(
        clone_dir,
        ctx.space_id,
        id_scheme=scheme,
        files=[clone_dir / path for path in files_to_parse],
        dart_qualifier=ctx._dart_qualifier,
    )


    failure_reports = analyzer.take_failure_reports()
    # Paths that reached the parser and came back, for the widening check below.
    parsed_paths = {str(report.file_path) for report in failure_reports}
    ctx._parse_dropped_paths = frozenset(kb.analysis_metadata.get("unparsed_files", []))

    parsed_components: list[Component] = kb.components
    for component in parsed_components:
        # Repo-relative while the refresh runs; stage_kb stores them under the source root.
        component.file_path = component.file_path.relative_to(clone_dir)
    files_parsed = kb.analysis_metadata["files_analyzed"]
    files_skipped = len(files_to_parse) - files_parsed
    parse_errors = kb.analysis_metadata["analysis_errors"]

    # The widening's precondition, checked not assumed: an injected part file
    # is here only because its identity must be rewritten, and _step_merge
    # evicts its components on that strength. Never reaching the parser means
    # eviction with no replacement. The condition is 'parsed and came back',
    # not 'produced components' — `part of 'x.dart';` alone yields none.
    unparsed_injected = sorted(
        # The excluded PATHS, not the per-language counts: an injected part
        # dropped as generated never reaches the parser by design.
        ctx._injected_part_paths - parsed_paths - ctx._generated_file_paths_excluded
    )
    if unparsed_injected:
        logger.error(
            "refresh.parse_changed.widened_file_unparsed",
            extra={
                "space_id": ctx.space_id,
                "files": unparsed_injected[:20],
                "count": len(unparsed_injected),
            },
        )
        raise RefreshFailed(
            step="parse_changed",
            reason="widened_file_unparsed",
            detail=(
                f"{len(unparsed_injected)} file(s) reprocessed for Dart split-library "
                f"re-keying produced no parse result: {', '.join(unparsed_injected[:10])}. "
                "The commit range did not touch them, so evicting their components with "
                "nothing to replace them would remove them from search. The clone changed "
                "under the refresh; retry it."
            ),
        )

    # Compute source hashes for the freshly-parsed components so the merge
    # step can compare them against the prior KB's hashes (method-level
    # change detection). Paths are repo-relative here, resolved vs the clone.
    from ..content_hash import backfill_component_hashes

    backfill_component_hashes(clone_dir, parsed_components)

    # Id continuity for V2 spaces: path_prefix() now mints the `stem<digest>`
    # form, but a space indexed before this change holds `stem_digest` ids.
    # For each freshly-parsed component whose legacy `_`-form id already
    # exists in the prior KB, rewrite its id back to that prior string so the
    # delta merge (prior_by_id exact-id lookup) still matches it — preserving
    # content hashes, carried-forward descriptions, relevance tiers, and
    # vector reconciliation. Genuinely new symbols have no prior id and keep
    # their new `<>` form. V1 spaces never carry `<digest>`, so the rewrite is
    # a no-op; the full-index creation path has no prior KB and is skipped.
    # parent_component is rewritten on the same rule and independently of the
    # component's own id: a NEW symbol added to a pre-existing (reconciled)
    # parent keeps its own `<>` id but must point at the parent's legacy id,
    # because the call-graph scoped-lookup matches parent_component against
    # exact component ids (_build_scoped_lookup) — a stale `<>` parent would
    # drop that symbol's scoped edges.
    if scheme is IdScheme.V2_PATH and prior_kb is not None:
        prior_ids = {comp.id for comp in prior_kb.components}
        reconciled = 0
        for component in parsed_components:
            legacy_id = legacy_prefix_id(component.id)
            if legacy_id != component.id and legacy_id in prior_ids:
                component.id = legacy_id
                reconciled += 1
            parent = component.parent_component
            if parent:
                legacy_parent = legacy_prefix_id(parent)
                if legacy_parent != parent and legacy_parent in prior_ids:
                    component.parent_component = legacy_parent
        logger.info(
            "refresh.parse_changed.id_reconciled",
            extra={
                "space_id": ctx.space_id,
                "reused_prior_ids": reconciled,
                "parsed_components": len(parsed_components),
            },
        )

    ctx._parsed_components = parsed_components
    ctx._parsed_member_references = analyzer.take_member_references()
    ctx._parse_failure_reports = failure_reports

    from ..analysis_metadata import PARSE_FAILURE_SUMMARY_KEY, collect_parse_failure_metadata

    failure_metadata = collect_parse_failure_metadata(failure_reports)
    failure_summary = failure_metadata[PARSE_FAILURE_SUMMARY_KEY]

    ctx.codekb_service._update_pipeline_status(
        ctx.space_id,
        "REFRESHING",
        "parse_changed",
        "completed",
        extra={
            "files_parsed": files_parsed,
            "components_extracted": len(parsed_components),
            "files_skipped": files_skipped,
            # Visible per run, not only inside the staged KB.
            "parse_failure_summary": failure_summary,
            **generated_extra,
            **({"dart_libraries": dart_report} if dart_report is not None else {}),
        },
    )

    logger.info(
        "refresh.parse_changed.done",
        extra={
            "space_id": ctx.space_id,
            "files_parsed": files_parsed,
            "components_extracted": len(parsed_components),
            "files_skipped": files_skipped,
            "files_excluded_generated": generated_total,
            "parse_errors": len(parse_errors),
            "files_with_defects": failure_summary["files_with_defects"],
            "error_nodes": failure_summary["error_node_count"],
            "missing_nodes": failure_summary["missing_node_count"],
        },
    )
