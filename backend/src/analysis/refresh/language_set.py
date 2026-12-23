"""Refresh phase 2: the language set a refresh analyses and the files a language upgrade adds."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from ...core.language_patterns import applied_language_patterns, language_patterns_changed
from ...core.logging_utils import get_logger
from ...core.models import ChangeType, FileChange, KnowledgeBase
from .paths import DART_SUFFIX

if TYPE_CHECKING:
    from ...core.file_utils import FileScanner
    from .context import RefreshContext

logger = get_logger(__name__)


def step_language_set(ctx: RefreshContext) -> None:
    """Compare the recorded analysable language set with the current one.

    Unchanged or smaller: proceed and record nothing. Larger or absent: inject the
    newly readable languages' files as ADDED, disjoint from the diff's own sets.
    """
    ctx.codekb_service._update_pipeline_status(
        ctx.space_id, "REFRESHING", "language_set", "in_progress"
    )

    clone_dir = ctx._clone_dir
    assert clone_dir is not None, "clone step must run before language_set"

    current = ctx._compute_current_language_set()
    ctx._current_language_set = current
    recorded = read_recorded_language_set(ctx)
    ctx._recorded_language_set = recorded

    current_set = set(current)
    if recorded is None:
        # The space predates this record. The absent-language set needs the
        # prior KB, which merge loads much later; load it here and hand the object
        # to merge, so merge still sees exactly the KB it would have imported.
        ctx._language_set_case = "no_record"
        prior_languages = prior_kb_languages(ctx)
        if prior_languages is None:
            # The prior KB could not be read, so which languages are absent is
            # unknown — and unknown is not 'all of them'. Reconcile nothing; merge
            # raises the canonical failure and the next refresh retries.
            languages = []
        else:
            languages = sorted(current_set - prior_languages)
    else:
        recorded_set = set(recorded)
        if current_set == recorded_set:
            ctx._language_set_case = "unchanged"
            languages = []
        elif current_set > recorded_set:
            ctx._language_set_case = "larger"
            languages = sorted(current_set - recorded_set)
        elif current_set < recorded_set:
            ctx._language_set_case = "smaller"
            languages = []
        else:
            # Neither a superset nor a subset: something was gained and
            # something lost. The gain is an upgrade obligation; the loss
            # is not recorded, exactly as the shrunken case.
            ctx._language_set_case = "mixed"
            languages = sorted(current_set - recorded_set)

    injected: list[str] = []
    per_language_counts: dict[str, int] = {}
    if languages:
        injected, per_language_counts = ctx._select_language_upgrade_files(
            clone_dir, languages
        )

    ctx._language_upgrade_languages = languages
    injected_changes = [FileChange(path, ChangeType.ADDED) for path in injected]
    remapped = remapped_member_changes(ctx, clone_dir, set(injected))
    injected_changes += remapped
    # Every path added here keeps a same-commit refresh from ending as unchanged.
    ctx._injected_added_paths = frozenset(change.path for change in injected_changes)
    ctx._file_changes = list(ctx._file_changes) + injected_changes

    report = {
        "case": ctx._language_set_case,
        "recorded_languages": recorded,
        "current_languages": current,
        "reprocessed_languages": languages,
        "files_by_language": per_language_counts,
        "files_injected": len(injected),
        **({"files_remapped": len(remapped)} if remapped else {}),
    }

    ctx.codekb_service._update_pipeline_status(
        ctx.space_id,
        "REFRESHING",
        "language_set",
        "completed",
        extra={"language_set": report},
    )

    # A refresh that grew explains itself, so a run that takes much longer
    # than a normal delta is explained rather than surprising.
    if injected:
        logger.info(
            "refresh.language_set.upgrade",
            extra={"space_id": ctx.space_id, **report},
        )
    else:
        logger.info(
            "refresh.language_set.done",
            extra={"space_id": ctx.space_id, **report},
        )


def remapped_member_changes(
    ctx: RefreshContext, clone_dir: Path, already_injected: set[str]
) -> list[FileChange]:
    """The unchanged members whose language differs because the space's path patterns changed."""
    if not language_patterns_changed(ctx.prior_status):
        return []

    languages = set(ctx._current_language_set)
    before_scanner = ctx._space_scanner(languages)
    before_scanner.set_language_patterns(applied_language_patterns(ctx.prior_status), clone_dir)
    before = _languages_by_path(before_scanner, clone_dir)
    after = _languages_by_path(ctx._space_scanner(languages), clone_dir)

    skipped = already_injected | {change.path for change in ctx._file_changes}
    return [
        FileChange(path, ChangeType.MODIFIED if path in before else ChangeType.ADDED)
        for path in sorted(before.keys() | after.keys())
        if before.get(path) != after.get(path) and path not in skipped
    ]


def _languages_by_path(scanner: FileScanner, clone_dir: Path) -> dict[str, str | None]:
    return {
        file_path.relative_to(clone_dir).as_posix(): scanner.detect_language(file_path)
        for file_path in scanner.scan_directory(clone_dir)
    }


def compute_current_language_set(ctx: RefreshContext) -> list[str]:
    """The sorted language keys both configured and backed by a grammar.

    ``TreeSitterWrapper`` only creates a parser for a configured language
    whose grammar loaded, so its parser keys are exactly that set. Sorted
    on the way out so two records compare by value.
    """
    from ...core.tree_sitter_wrapper import TreeSitterWrapper

    try:
        return sorted(TreeSitterWrapper().get_supported_languages())
    except Exception as exc:
        # A wrapper that cannot initialise at all leaves the set empty,
        # which reads as "smaller" and therefore changes nothing — never
        # as an upgrade obligation, and never a failed refresh.
        logger.warning(
            "refresh.language_set.wrapper_unavailable",
            extra={"space_id": ctx.space_id, "error": str(exc)},
        )
        return []


def read_recorded_language_set(ctx: RefreshContext) -> list[str] | None:
    """Read the recorded set from the space's status, or None if absent.

    A malformed value is treated as absent, which routes to the reconciling
    path — bounded, and it rewrites the record at the next commit.
    """
    raw = ctx.prior_status.get(ctx.LANGUAGE_SET_FIELD)
    if raw is None:
        return None
    if not isinstance(raw, (list, tuple, set, frozenset)):
        logger.warning(
            "refresh.language_set.malformed_record",
            extra={"space_id": ctx.space_id, "recorded": str(raw)[:200]},
        )
        return None
    languages = [str(item) for item in raw if isinstance(item, str) and item.strip()]
    if len(languages) != len(list(raw)):
        logger.warning(
            "refresh.language_set.malformed_record",
            extra={"space_id": ctx.space_id, "recorded": str(raw)[:200]},
        )
        return None
    return sorted(languages)


def prior_kb_languages(ctx: RefreshContext) -> set[str] | None:
    """Languages that have components in the prior knowledge base.

    Loaded early and kept for merge to reuse. A load failure returns None, meaning
    unknown rather than "all absent"; an empty set is the different, real answer.
    """
    try:
        prior_kb = ctx.kb_manager.import_knowledge_base(ctx.space_id)
    except Exception as exc:
        logger.warning(
            "refresh.language_set.prior_kb_unavailable",
            extra={"space_id": ctx.space_id, "error": str(exc)},
        )
        return None

    if prior_kb is None:
        logger.warning(
            "refresh.language_set.prior_kb_missing",
            extra={"space_id": ctx.space_id},
        )
        return None

    ctx._preloaded_prior_kb = prior_kb
    return {c.language for c in prior_kb.components if getattr(c, "language", None)}


def ensure_prior_kb(ctx: RefreshContext) -> KnowledgeBase | None:
    """Return the space's prior KB, importing and caching it once.

    Shared by parse_changed (which needs the recorded id scheme before
    regenerating ids) and merge (which needs the full prior KB), so the KB
    is imported from S3 at most once per refresh. Returns None if it cannot
    be loaded — merge raises on that, while parse_changed falls back to the
    legacy scheme.
    """
    if ctx._preloaded_prior_kb is None:
        try:
            ctx._preloaded_prior_kb = ctx.kb_manager.import_knowledge_base(ctx.space_id)
        except Exception as exc:
            logger.warning(
                "refresh.prior_kb_unavailable",
                extra={"space_id": ctx.space_id, "error": str(exc)},
            )
            return None
    return ctx._preloaded_prior_kb


def select_language_upgrade_files(
    ctx: RefreshContext, clone_dir: Path, languages: list[str]
) -> tuple[list[str], dict[str, int]]:
    """List the clone's files of each named language, through the scanner.

    Through the space's own scanner so its recorded exclusions and limits apply.
    Files the diff already selected are subtracted, keeping the merge's sets
    disjoint.
    """
    already_selected = {fc.path for fc in ctx._file_changes}

    scanner = ctx._space_scanner(set(ctx._current_language_set))
    try:
        scanned = scanner.scan_directory(clone_dir)
    except Exception as exc:
        # Nothing of the normal delta depends on this listing, so a scan
        # that cannot run leaves the refresh to proceed as an ordinary
        # delta; the record stays as it was and the next refresh retries.
        logger.warning(
            "refresh.language_set.scan_failed",
            extra={"space_id": ctx.space_id, "error": str(exc)},
        )
        return [], {}

    wanted = set(languages)
    selected: list[str] = []
    counts: dict[str, int] = {language: 0 for language in languages}
    for file_path in scanned:
        language = scanner.detect_language(file_path)
        if language not in wanted:
            continue
        try:
            rel_path = str(file_path.relative_to(clone_dir))
        except ValueError:
            continue
        if rel_path in already_selected:
            continue
        selected.append(rel_path)
        counts[language] += 1

    return selected, counts


def partition_generated_files(
    ctx: RefreshContext, clone_dir: Path, candidates: list[str]
) -> tuple[list[str], dict[str, int], set[str]]:
    """Split the changed set into analysable files and generated ones.

    A full index never analyses a generated file; the delta path used to, so the
    two disagreed on what is analysable. Not identity-neutral: an excluded file is
    never prefixed, so two `state.g.dart` under different libraries both became
    `state.g.Store` and one description stood for two files.
    """
    if not candidates:
        return [], {}, set()

    languages = ctx._current_language_set or ctx._compute_current_language_set()
    scanner = ctx._space_scanner(set(languages))

    kept: list[str] = []
    excluded: dict[str, int] = {}
    excluded_paths: set[str] = set()
    for rel_path in candidates:
        language = scanner.generated_language_for(clone_dir / rel_path)
        if language:
            excluded[language] = excluded.get(language, 0) + 1
            excluded_paths.add(rel_path)
            continue
        kept.append(rel_path)

    return kept, excluded, excluded_paths


def changed_dart_paths(ctx: RefreshContext) -> list[str]:
    """Repo-relative paths of the Dart files this refresh touched.

    Every change type counts, removals included: a removed parent file
    orphans the part files it used to claim, which re-keys them just as
    surely as adding a directive does.
    """
    return [
        fc.path for fc in ctx._file_changes if Path(fc.path).suffix.lower() == DART_SUFFIX
    ]
