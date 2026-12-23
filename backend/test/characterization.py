"""Helpers for characterization tests: pin what a module does today against golden files.

A characterization test runs a public entry point against fixture input and compares
what it returned, what it wrote to S3 and how its status moved with a committed golden
JSON file under ``fixtures/characterization/<module>/<case>.json``. The comparison runs
offline, using the fakes in ``conftest.py``.

Goldens are normalised first, so times, ids, hashes and temporary paths do not make a
test flaky. A golden is only written when it is absent and ``CODEKB_UPDATE_GOLDEN=1``;
a golden that differs always fails, because a refactor must be fixed, never the golden.
To change one on purpose, delete the file and regenerate it in a pull request that says why.

This module is not named ``test_*``, so pytest does not collect it.
"""

import difflib
import hashlib
import json
import os
import re
import subprocess
import zipfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from test.cobol_support import missing_cobol_hint

FIXTURES_DIR = Path(__file__).parent / "fixtures"
GOLDEN_ROOT = FIXTURES_DIR / "characterization"
UPDATE_GOLDEN_VARIABLE = "CODEKB_UPDATE_GOLDEN"

_TIME_KEY = re.compile(
    r"^(.*_at|.*_time|time|timestamp|started|finished|updated|duration.*|.*_seconds|.*_ms|elapsed.*)$"
)
_ISO_TIME = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?")
_UUID4 = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\b")
_GIT_SHA = re.compile(r"\b[0-9a-f]{40}\b")
_S3_ETAG = re.compile(r'"[0-9a-f]{32}"')
_SYSTEM_TEMP_PATH = "/tmp/codekb"
_STABLE_ID_KEYS = ("id", "component_id")


def normalise(value: Any, *, tmp_root: Path | None = None) -> Any:
    """Replace everything that changes between runs with a fixed placeholder."""
    return _normalise(value, None, tmp_root)


def _normalise(value: Any, key: str | None, tmp_root: Path | None) -> Any:
    if isinstance(value, dict):
        return {name: _normalise(item, name, tmp_root) for name, item in value.items()}
    if isinstance(value, list):
        items = [_normalise(item, None, tmp_root) for item in value]
        return _sorted_by_stable_id(items)
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and key is not None and _TIME_KEY.match(key):
        return "<time>"
    if isinstance(value, float):
        return round(value, 6)
    if isinstance(value, str):
        if key is not None and _TIME_KEY.match(key):
            return "<time>"
        return _normalise_text(value, tmp_root)
    return value


def _normalise_text(text: str, tmp_root: Path | None) -> str:
    # The suite points the source cache at a per-test directory, so the live root is
    # what a recorded path contains; the production default is kept for old goldens.
    from src.service import source_provider

    live_cache_root = str(source_provider.SOURCE_CACHE_ROOT)
    for root in (str(tmp_root) if tmp_root else None, live_cache_root, _SYSTEM_TEMP_PATH):
        if root:
            text = re.sub(re.escape(root) + r"(?=/|$)", "<tmp>", text)
    text = _ISO_TIME.sub("<time>", text)
    text = _UUID4.sub("<uuid>", text)
    text = _GIT_SHA.sub("<sha>", text)
    return _S3_ETAG.sub("<etag>", text)


def _sorted_by_stable_id(items: list[Any]) -> list[Any]:
    if not items or not all(isinstance(item, dict) for item in items):
        return items
    for id_key in _STABLE_ID_KEYS:
        if all(id_key in item for item in items):
            return sorted(items, key=lambda item: str(item[id_key]))
    return items


def _dump(document: Any) -> str:
    return json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def assert_matches_golden(module: str, case: str, actual: dict[str, Any]) -> None:
    """Compare ``normalise(actual)`` with the golden for ``module``/``case``."""
    path = GOLDEN_ROOT / module / f"{case}.json"
    observed = _dump(normalise(actual))
    if not path.exists():
        if os.environ.get(UPDATE_GOLDEN_VARIABLE) != "1":
            raise AssertionError(
                f"No golden at {path}. Run once with {UPDATE_GOLDEN_VARIABLE}=1 to create it, "
                "then review the file before committing it."
            )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(observed, encoding="utf-8")
        return
    expected = path.read_text(encoding="utf-8")
    if expected != observed:
        diff = "".join(
            difflib.unified_diff(
                expected.splitlines(keepends=True),
                observed.splitlines(keepends=True),
                fromfile=f"golden/{module}/{case}.json",
                tofile="observed",
            )
        )
        # The goldens list every configured language, so a missing grammar changes them.
        raise AssertionError(
            f"{module}/{case} no longer matches its golden:\n{diff}{missing_cobol_hint()}"
        )


def build_fixture_repo(root: Path, files: Sequence[str], *, git: bool = True) -> Path:
    """Copy named parser fixtures into ``root/src`` and, by default, commit them in a new repository."""
    source_dir = root / "src"
    source_dir.mkdir(parents=True, exist_ok=True)
    for name in files:
        (source_dir / name).write_bytes((FIXTURES_DIR / name).read_bytes())
    if git:
        _run_git(root, "init", "-q", "-b", "main")
        _run_git(root, "add", "-A")
        _run_git(
            root,
            "-c",
            "user.name=characterization",
            "-c",
            "user.email=characterization@example.invalid",
            "commit",
            "-q",
            "-m",
            "fixture",
        )
    return root


def _run_git(cwd: Path, *arguments: str) -> None:
    subprocess.run(["git", *arguments], cwd=cwd, check=True, capture_output=True, timeout=60)


def zip_fixture_repo(repo: Path, destination: Path) -> Path:
    """Zip a fixture repository without its ``.git`` directory, like an uploaded source archive."""
    with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(repo.rglob("*")):
            relative = path.relative_to(repo)
            if path.is_file() and ".git" not in relative.parts:
                archive.write(path, relative.as_posix())
    return destination


def pinnable_key(key: str) -> str:
    """``key`` with a history point's run time and id replaced, so that its presence can be pinned."""
    return re.sub(r"/history/[^/]+\.json$", "/history/<point>.json", key)


def snapshot_bucket(s3_client: Any, bucket: str, prefix: str) -> dict[str, Any]:
    """Read every object under ``prefix``: parsed JSON bodies, or a byte count and digest otherwise."""
    snapshot: dict[str, Any] = {}
    pages = s3_client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix)
    for page in pages:
        for entry in page.get("Contents", []):
            # A history point is named by its run's time and id, which no golden can pin.
            if "/history/" in entry["Key"]:
                continue
            body = s3_client.get_object(Bucket=bucket, Key=entry["Key"])["Body"].read()
            try:
                snapshot[entry["Key"]] = json.loads(body)
            except (UnicodeDecodeError, json.JSONDecodeError):
                snapshot[entry["Key"]] = {
                    "bytes": len(body),
                    "sha256": hashlib.sha256(body).hexdigest(),
                }
    return snapshot


class StatusRecorder:
    """Records each ``_update_pipeline_status`` call and forwards it to the real method.

    Install it with ``patch.object(CodeKBService, "_update_pipeline_status",
    new=recorder.wrap(CodeKBService._update_pipeline_status))`` to pin the order of status transitions.
    """

    def __init__(self) -> None:
        self.transitions: list[dict[str, str]] = []

    def __call__(
        self,
        space_id: str,
        status: str,
        step: str,
        step_status: str,
        extra: dict[str, Any] | None = None,
        refresh_run: bool = False,
    ) -> None:
        self.transitions.append({"status": status, "step": step, "step_status": step_status})

    def wrap(self, original: Any) -> Any:
        """Return a replacement for the unbound method that records and then calls ``original``."""

        def recording(service: Any, *args: Any, **kwargs: Any) -> None:
            self(*args, **kwargs)
            return original(service, *args, **kwargs)

        return recording
