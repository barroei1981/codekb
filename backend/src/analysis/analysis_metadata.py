"""The parse-failure rows and totals a knowledge base keeps in its analysis metadata."""

from pathlib import Path
from typing import Any, Dict, Iterable, List

from ..core.logging_utils import get_logger
from ..core.models import ParseFailureReport, ParseResult

logger = get_logger(__name__)

PARSE_FAILURE_REPORTS_KEY = "parse_failure_reports"
PARSE_FAILURE_SUMMARY_KEY = "parse_failure_summary"


def collect_parse_failure_metadata(
    reports: Iterable[ParseFailureReport],
    *,
    scope: str = "full-run",
) -> Dict[str, Any]:
    per_language: Dict[str, Dict[str, int]] = {}
    detail: List[Dict[str, Any]] = []
    # `untrusted_name_count` is summed here because `is_structurally_clean`
    # factors it into the defect tally: without it a file whose only defect is a
    # refused name reports as defective with every tracked count at zero.
    totals = {
        "files_reported": 0,
        "structurally_clean_files": 0,
        "files_with_defects": 0,
        "parse_error_count": 0,
        "error_node_count": 0,
        "missing_node_count": 0,
        "untrusted_name_count": 0,
    }

    for report in reports:
        clean = report.is_structurally_clean()
        language_totals = per_language.setdefault(
            report.language,
            {
                "files_reported": 0,
                "structurally_clean_files": 0,
                "files_with_defects": 0,
                "parse_error_count": 0,
                "error_node_count": 0,
                "missing_node_count": 0,
                "untrusted_name_count": 0,
            },
        )
        for bucket in (totals, language_totals):
            bucket["files_reported"] += 1
            bucket["structurally_clean_files"] += 1 if clean else 0
            bucket["files_with_defects"] += 0 if clean else 1
            bucket["parse_error_count"] += report.parse_error_count
            bucket["error_node_count"] += report.error_node_count
            bucket["missing_node_count"] += report.missing_node_count
            bucket["untrusted_name_count"] += report.untrusted_name_count

        if not clean:
            detail.append(report.to_dict())

    summary: Dict[str, Any] = {"scope": scope}
    summary.update(totals)
    summary["by_language"] = per_language

    return {
        PARSE_FAILURE_REPORTS_KEY: detail,
        PARSE_FAILURE_SUMMARY_KEY: summary,
    }


def repo_relative_reports(
    results: Iterable[ParseResult], source_directory: Path
) -> List[ParseFailureReport]:
    """Defect reports keyed the way the refresh path keys its own: repo-relative.

    Analysis scans absolute paths, but the refresh supersedes a prior row by
    matching it against git-diff paths. An absolute row can never match one, so a
    file defective at index time would keep its row through every later refresh.
    """
    reports = []
    for result in results:
        report = result.failure_report()
        try:
            report.file_path = report.file_path.relative_to(source_directory)
        except ValueError:
            # Outside the scanned root (a symlink out of the tree); leave it as
            # given rather than inventing a relative form for it.
            pass
        reports.append(report)
    return reports


def merge_parse_failure_metadata(
    prior_metadata: Dict[str, Any],
    run_reports: Iterable[ParseFailureReport],
    superseded_files: Iterable[str],
) -> Dict[str, Any]:
    superseded = set(superseded_files)
    retained: List[ParseFailureReport] = []
    for row in prior_metadata.get(PARSE_FAILURE_REPORTS_KEY, []) or []:
        try:
            if str(row.get("file_path", "")) in superseded:
                continue
            retained.append(ParseFailureReport.from_dict(row))
        except Exception:
            logger.warning("Skipping unreadable prior parse-failure report row")

    return collect_parse_failure_metadata(list(run_reports) + retained, scope="changed-files")
