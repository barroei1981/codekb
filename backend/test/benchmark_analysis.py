"""Offline analysis benchmark over repositories built from the committed parser fixtures.

Run from ``backend/``: ``uv run python -m test.benchmark_analysis [--repo NAME]
[--update-baseline] [--json]``. Exit 0: every count equals the baseline. Exit 1: a count
differs or a repository has no baseline. Exit 2: the run could not be made. Times are printed
and never gate. No model is called and no AWS credential is used.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import sys
import tempfile
import time
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

# Set before anything of src is imported: the same switches the test suite turns off.
os.environ.setdefault("CODEKB_BEDROCK_GUARDRAIL_ENABLED", "false")
os.environ.setdefault("CODEKB_LLM_STARTUP_CHECK", "false")
os.environ.pop("AWS_PROFILE", None)

from src.analysis.code_analyzer import CodeAnalyzer  # noqa: E402
from src.catalog.component_catalog import ComponentCatalog  # noqa: E402
from src.flow.flow_analyzer import FlowAnalyzer  # noqa: E402
from test.characterization import FIXTURES_DIR, build_fixture_repo  # noqa: E402

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
REPOSITORIES_PATH = FIXTURES_DIR / "benchmark_repos.json"
BASELINE_PATH = FIXTURES_DIR / "benchmark_baseline.json"


class BenchmarkError(Exception):
    """The benchmark cannot run as asked."""


@dataclass(frozen=True)
class RepoMeasure:
    seconds: float
    components_by_type: dict[str, int]
    flows: int
    parse_errors: int


@dataclass(frozen=True)
class MeasureDiff:
    repo: str
    measure: str
    baseline: float | int | None
    current: float | int
    difference: float | int | None
    gating: bool


def measure_repo(name: str, files: Sequence[str], work_root: Path) -> RepoMeasure:
    """Analyse one repository built from ``files`` and build its call graph."""
    root = build_fixture_repo(work_root / name, files, git=False)
    started = time.perf_counter()
    catalog = ComponentCatalog()
    analyzer = CodeAnalyzer(catalog, exclude_patterns=[])
    knowledge_base = analyzer.analyze_directory(root, name)
    edges = FlowAnalyzer(catalog).build_call_graph(
        knowledge_base.components, tree_cache=analyzer.take_parsed_trees()
    )
    seconds = time.perf_counter() - started
    counts = Counter(component.type.value for component in knowledge_base.components)
    return RepoMeasure(
        seconds=round(seconds, 3),
        components_by_type=dict(sorted(counts.items())),
        flows=sum(len(callees) for callees in edges.values()),
        parse_errors=knowledge_base.analysis_metadata["parse_failure_summary"][
            "files_with_defects"
        ],
    )


def _values(measure: RepoMeasure) -> dict[str, float | int]:
    by_type = {
        f"components.{name}": count for name, count in measure.components_by_type.items()
    }
    return {
        "seconds": measure.seconds,
        **by_type,
        "flows": measure.flows,
        "parse_errors": measure.parse_errors,
    }


def compare(
    current: dict[str, RepoMeasure], baseline: dict[str, RepoMeasure]
) -> list[MeasureDiff]:
    """Each measure beside its baseline; every measure but the time gates the run."""
    diffs = []
    for repo, measure in current.items():
        now = _values(measure)
        before = _values(baseline[repo]) if repo in baseline else {}
        for name in [*now, *(name for name in before if name not in now)]:
            value = now.get(name, 0)
            # A component type missing on one side counts as zero there.
            earlier = before.get(name, 0) if before else None
            difference = None if earlier is None else round(value - earlier, 3)
            diffs.append(MeasureDiff(repo, name, earlier, value, difference, name != "seconds"))
    return diffs


def _read_json(path: Path) -> dict:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise BenchmarkError(f"cannot read {path.name}: {error}") from None
    if document.get("schema_version") != SCHEMA_VERSION:
        raise BenchmarkError(f"{path.name} is not schema version {SCHEMA_VERSION}")
    return document


def _read_baseline(path: Path) -> dict[str, RepoMeasure]:
    if not path.exists():
        return {}
    return {name: RepoMeasure(**values) for name, values in _read_json(path)["repos"].items()}


def _write_baseline(path: Path, measures: dict[str, RepoMeasure]) -> None:
    document = {
        "schema_version": SCHEMA_VERSION,
        "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "repos": {name: asdict(measure) for name, measure in sorted(measures.items())},
    }
    path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")


def _table(diffs: list[MeasureDiff]) -> str:
    rows = [("repo", "measure", "baseline", "current", "difference")]
    rows += [
        (
            diff.repo,
            diff.measure,
            "-" if diff.baseline is None else str(diff.baseline),
            str(diff.current),
            "-" if diff.difference is None else f"{diff.difference:+}",
        )
        for diff in diffs
    ]
    widths = [max(len(row[column]) for row in rows) for column in range(len(rows[0]))]
    return "\n".join(
        "  ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip() for row in rows
    )


def _run(arguments: argparse.Namespace) -> int:
    repositories = _read_json(REPOSITORIES_PATH)["repos"]
    if arguments.repo is not None:
        if arguments.repo not in repositories:
            raise BenchmarkError(f"unknown repository: {arguments.repo}")
        repositories = {arguments.repo: repositories[arguments.repo]}
    baseline = _read_baseline(BASELINE_PATH)

    work_root = Path(tempfile.mkdtemp(prefix="codekb-benchmark-"))
    try:
        current = {
            name: measure_repo(name, repository["files"], work_root)
            for name, repository in repositories.items()
        }
    finally:
        shutil.rmtree(work_root, ignore_errors=True)

    diffs = compare(current, baseline)
    if arguments.json:
        report = {
            "repos": {name: asdict(measure) for name, measure in current.items()},
            "diffs": [asdict(diff) for diff in diffs],
        }
        print(json.dumps(report, indent=2))
    else:
        print(_table(diffs))
    if arguments.update_baseline:
        _write_baseline(BASELINE_PATH, {**baseline, **current})
        return 0
    changed = any(diff.gating and diff.difference != 0 for diff in diffs)
    return 1 if changed else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Offline analysis benchmark")
    parser.add_argument("--repo", help="measure one repository")
    parser.add_argument("--update-baseline", action="store_true", help="record this run")
    parser.add_argument("--json", action="store_true", help="print JSON instead of a table")
    arguments = parser.parse_args(argv)
    try:
        return _run(arguments)
    except Exception as error:
        logger.error("benchmark failed: %s", error)
        return 2


if __name__ == "__main__":
    logging.disable(logging.INFO)
    sys.exit(main())
