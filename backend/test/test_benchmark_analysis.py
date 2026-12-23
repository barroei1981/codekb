"""The benchmark's comparison and exit codes, on one small repository."""

import json
from dataclasses import replace

import pytest

from test import benchmark_analysis as benchmark

_MEASURE = benchmark.RepoMeasure(
    seconds=1.0, components_by_type={"function": 3}, flows=2, parse_errors=0
)


@pytest.fixture
def baseline_path(tmp_path, monkeypatch):
    path = tmp_path / "baseline.json"
    monkeypatch.setattr(benchmark, "BASELINE_PATH", path)
    return path


def test_compare_reports_baseline_current_and_difference():
    current = {"python": replace(_MEASURE, flows=5, components_by_type={"class": 1})}
    diffs = {diff.measure: diff for diff in benchmark.compare(current, {"python": _MEASURE})}

    assert (diffs["flows"].baseline, diffs["flows"].current, diffs["flows"].difference) == (2, 5, 3)
    assert diffs["components.class"].difference == 1
    assert diffs["components.function"].difference == -3
    assert not diffs["seconds"].gating


def test_counts_differing_exit_one_and_time_never_gates(baseline_path):
    arguments = ["--repo", "python"]
    assert benchmark.main(arguments) == 1  # No baseline yet.
    assert benchmark.main([*arguments, "--update-baseline"]) == 0
    assert benchmark.main(arguments) == 0

    document = json.loads(baseline_path.read_text())
    document["repos"]["python"]["seconds"] += 1000
    baseline_path.write_text(json.dumps(document))
    assert benchmark.main(arguments) == 0

    document["repos"]["python"]["flows"] += 1
    baseline_path.write_text(json.dumps(document))
    assert benchmark.main(arguments) == 1
    assert benchmark.main(["--repo", "no-such-repo"]) == 2


def test_runs_without_aws_credentials(baseline_path, monkeypatch, capsys):
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_PROFILE"):
        monkeypatch.delenv(name, raising=False)

    assert benchmark.main(["--repo", "python", "--json"]) == 1

    report = json.loads(capsys.readouterr().out)
    assert report["repos"]["python"]["flows"] > 0
    assert report["repos"]["python"]["components_by_type"]


def test_update_baseline_writes_schema_version_1(baseline_path):
    assert benchmark.main(["--repo", "python", "--update-baseline"]) == 0

    document = json.loads(baseline_path.read_text())
    assert document["schema_version"] == 1
    assert document["recorded_at"]
    assert set(document["repos"]["python"]) == {
        "seconds",
        "components_by_type",
        "flows",
        "parse_errors",
    }
