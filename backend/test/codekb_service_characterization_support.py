"""Shared parts of the CodeKBService characterization tests: waiting, snapshots, fakes, fixtures.

Not named ``test_*``, so pytest does not collect it. The fixture bodies are plain functions here
and each test file registers the ones it needs with ``pytest.fixture(...)``.
"""

import hashlib
import io
import json
import re
import socket
import subprocess
import tarfile
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest

from src.service.codekb_service import CodeKBService
from src.core.file_utils import discard_directory
from src.service.pipeline_pool import pipeline_pool
from src.service.source_provider import SOURCE_CACHE_ROOT
from test.config_reload_support import set_env_and_reload_config
from test.bedrock_fakes import FakeBody, anthropic_bytes
from test.characterization import (
    StatusRecorder,
    assert_matches_golden,
    build_fixture_repo,
    snapshot_bucket,
    zip_fixture_repo,
)

GOLDEN_MODULE = "codekb_service"
BUCKET = "codekb-knowledgebase"
FIXTURE_FILES = ["parser_test_python.py", "parser_test_typescript.ts"]
GIT_HOST = "git.example.test"
GIT_URL = f"https://{GIT_HOST}/char-org/char-repo.git"
PUBLIC_ADDRESS = "93.184.216.34"
TERMINAL_STATUSES = frozenset({"READY", "FAILED", "REFRESH_FAILED"})
POLL_INTERVAL_SECONDS = 0.05
WAIT_TIMEOUT_SECONDS = 30
ABBREVIATED_COMMIT_LENGTH = 7
SET_ORDERED_KEYS = frozenset({"languages", "languages_detected", "supported_languages"})


def wait_for(service: CodeKBService, space_id: str, is_done, *, what: str) -> dict[str, Any]:
    """Poll the status until ``is_done`` accepts it, then let the background job finish."""
    deadline = time.monotonic() + WAIT_TIMEOUT_SECONDS
    status: dict[str, Any] = {}
    while time.monotonic() < deadline:
        status = service.get_analysis_status(space_id)
        if is_done(status):
            break
        time.sleep(POLL_INTERVAL_SECONDS)
    else:
        pytest.fail(f"{what} for {space_id} did not finish in time; last status: {status}")
    while (pipeline_pool().in_use or service.space_lock.peek(space_id)) and (
        time.monotonic() < deadline
    ):
        time.sleep(POLL_INTERVAL_SECONDS)
    return service.get_analysis_status(space_id)


def wait_for_terminal_status(service: CodeKBService, space_id: str) -> dict[str, Any]:
    return wait_for(
        service,
        space_id,
        lambda status: status["status"] in TERMINAL_STATUSES,
        what="the pipeline",
    )


def wait_for_overview(service: CodeKBService, space_id: str) -> dict[str, Any]:
    return wait_for(
        service,
        space_id,
        lambda status: status.get("overview_status") in ("completed", "failed"),
        what="the overview",
    )


def sort_set_ordered_lists(node: Any) -> Any:
    """Sort the lists the service builds from sets, whose order follows the per-process hash seed."""
    if isinstance(node, dict):
        return {
            key: sorted(value) if key in SET_ORDERED_KEYS else sort_set_ordered_lists(value)
            for key, value in node.items()
        }
    if isinstance(node, list):
        return [sort_set_ordered_lists(item) for item in node]
    return node


def mask_identifiers(document: Any, placeholders: dict[str, str]) -> Any:
    """Replace the random ids of spaces, hyperspaces and commits, which differ on every run."""
    text = json.dumps(sort_set_ordered_lists(document), default=str)
    for identifier, placeholder in placeholders.items():
        text = text.replace(identifier, placeholder)
    return json.loads(text)


def commit_placeholders(repository: Path) -> dict[str, str]:
    """Placeholders for commit ids, in full and as the abbreviation the status keeps as a trigger."""
    log = subprocess.run(
        ["git", "-C", str(repository), "rev-list", "--all"],
        check=True,
        capture_output=True,
        text=True,
    )
    commits = log.stdout.split()
    return {
        **{commit: "<sha>" for commit in commits},
        **{commit[:ABBREVIATED_COMMIT_LENGTH]: "<short-sha>" for commit in commits},
    }


def describe_archive(archive_bytes: bytes) -> dict[str, Any]:
    """Member names and content digests of a source tarball, whose own digest varies with mtimes."""
    members: dict[str, str | None] = {}
    with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as archive:
        for member in archive.getmembers():
            payload = archive.extractfile(member) if member.isfile() else None
            members[member.name] = hashlib.sha256(payload.read()).hexdigest() if payload else None
    return {"archive_members": dict(sorted(members.items()))}


def describe_knowledge_base(knowledge_base: dict[str, Any]) -> dict[str, Any]:
    """Top-level fields and one content hash per component, enough to see what a refresh changed."""
    return {
        "fields": sorted(knowledge_base),
        "component_hashes": {
            component["id"]: component["content_hash"] for component in knowledge_base["components"]
        },
    }


def snapshot_space(
    service: CodeKBService, space_id: str, *, whole_knowledge_base: bool = False
) -> dict[str, Any]:
    objects = snapshot_bucket(service.kb_manager.s3_client, BUCKET, f"spaces/{space_id}/")
    for key in objects:
        if key.endswith("/source.tar.gz"):
            body = service.kb_manager.s3_client.get_object(Bucket=BUCKET, Key=key)["Body"].read()
            objects[key] = describe_archive(body)
        elif key.endswith("/knowledge_base.json") and not whole_knowledge_base:
            objects[key] = describe_knowledge_base(objects[key])
    return objects


def describe_upload_url(upload: dict[str, Any]) -> dict[str, Any]:
    """The presigned URL carries a signature and an expiry, so keep only its stable parts."""
    parts = urlsplit(upload["upload_url"])
    return {
        **upload,
        "upload_url": {
            "host": parts.netloc,
            "path": parts.path,
            "query": sorted(parse_qs(parts.query)),
        },
    }


def assert_case(
    case: str,
    entry_point: str,
    return_value: Any,
    placeholders: dict[str, str],
    *,
    s3_objects: dict[str, Any] | None = None,
    transitions: list[dict[str, str]] | None = None,
) -> None:
    document = {
        "schema_version": 1,
        "entry_point": entry_point,
        "case": case,
        "return_value": return_value,
        "s3_objects": s3_objects or {},
        "status_transitions": transitions or [],
    }
    assert_matches_golden(GOLDEN_MODULE, case, mask_identifiers(document, placeholders))


def commit_all(repository: Path, message: str) -> None:
    identity = [
        "-c",
        "user.name=characterization",
        "-c",
        "user.email=characterization@example.invalid",
    ]
    subprocess.run(["git", "-C", str(repository), "add", "-A"], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repository), *identity, "commit", "-q", "-m", message],
        check=True,
        capture_output=True,
    )


class FakeStrandsResult:
    def __init__(self, text: str) -> None:
        self._text = text
        self.metrics = type(
            "Metrics",
            (),
            {"accumulated_usage": {"inputTokens": 7, "outputTokens": 3, "totalTokens": 10}},
        )()

    def __str__(self) -> str:
        return self._text


class FakeStrandsAgent:
    """Stands in for ``strands.Agent``: answers every prompt with a fixed document."""

    def __init__(self, *, model: Any, tools: list[Any], system_prompt: str) -> None:
        self._explores = bool(tools)

    def __call__(self, prompt: str) -> FakeStrandsResult:
        heading = "Exploration report" if self._explores else "Generated document"
        return FakeStrandsResult(f"# {heading}\n\nWritten by the fake model.")


def isolate_vector_store(mock_s3vectors):
    """The fake vector index is session-wide and ignores filters, so each case starts empty."""
    store = mock_s3vectors._vectors_store
    saved = dict(store)
    store.clear()
    yield store
    store.clear()
    store.update(saved)


def discard_source_cache_entries_created_by_the_test():
    """Reading source hydrates a cache under the fixed production root; do not leave it behind."""
    existing = set(SOURCE_CACHE_ROOT.iterdir()) if SOURCE_CACHE_ROOT.is_dir() else set()
    yield
    if SOURCE_CACHE_ROOT.is_dir():
        for entry in set(SOURCE_CACHE_ROOT.iterdir()) - existing:
            discard_directory(entry)


def describe_components_with_fake_bedrock(mock_bedrock_runtime):
    """Answer summarization calls with one description per component id found in the prompt."""
    embedding_handler = mock_bedrock_runtime.invoke_model.side_effect

    def invoke_model(**request: Any) -> dict[str, Any]:
        if "titan" in request["modelId"]:
            return embedding_handler(**request)
        prompt = json.loads(request["body"])["messages"][0]["content"]
        descriptions = {
            component_id: f"Describes {component_id.split('::')[-1]}"
            for component_id in re.findall(r'"id": "([^"]+)"', prompt)
        }
        usage = {"input_tokens": 10, "output_tokens": 5}
        return {"body": FakeBody(anthropic_bytes(json.dumps(descriptions), usage=usage))}

    mock_bedrock_runtime.invoke_model.side_effect = invoke_model
    yield
    mock_bedrock_runtime.invoke_model.side_effect = embedding_handler


def get_service() -> CodeKBService:
    return CodeKBService.instance()


def record_status_transitions():
    recorder = StatusRecorder()
    wrapped = recorder.wrap(CodeKBService._update_pipeline_status)
    with patch.object(CodeKBService, "_update_pipeline_status", new=wrapped):
        yield recorder


def upload_zip_space(service, mock_s3, tmp_path, *, summarize: bool) -> tuple[dict, dict, dict]:
    repository = build_fixture_repo(tmp_path / "upload-source", FIXTURE_FILES)
    archive = zip_fixture_repo(repository, tmp_path / "source.zip")
    upload = service.generate_upload_url("char-upload")
    mock_s3.put_object(Bucket=BUCKET, Key=upload["s3_key"], Body=archive.read_bytes())
    started = service.start_upload_analysis(upload["space_id"], "char-upload", summarize=summarize)
    final_status = wait_for_terminal_status(service, upload["space_id"])
    return upload, started, final_status


def create_ready_space(tmp_path, mock_s3, service) -> str:
    upload, _, final_status = upload_zip_space(service, mock_s3, tmp_path, summarize=True)
    assert final_status["status"] == "READY"
    return upload["space_id"]


def serve_git_url_from_local_repository(tmp_path, monkeypatch):
    """Serve GIT_URL from a local repository without touching the network."""
    repository = build_fixture_repo(tmp_path / "remote", FIXTURE_FILES)
    set_env_and_reload_config(monkeypatch, "CODEKB_ALLOWED_GIT_HOSTS", GIT_HOST)
    real_getaddrinfo = socket.getaddrinfo
    real_run = subprocess.run

    def resolve_to_public_address(host, *args, **kwargs):
        if host == GIT_HOST:
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC_ADDRESS, 0))]
        return real_getaddrinfo(host, *args, **kwargs)

    def run_against_local_remote(argv, *args, **kwargs):
        if argv and argv[0] == "git":
            argv = [str(repository) if part == GIT_URL else part for part in argv]
            environment = kwargs.get("env")
            if environment is not None:
                kwargs["env"] = {k: v for k, v in environment.items() if k != "GIT_ALLOW_PROTOCOL"}
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", resolve_to_public_address)
    monkeypatch.setattr(subprocess, "run", run_against_local_remote)
    return repository


def create_git_space(service, git_remote, status_recorder) -> dict[str, Any]:
    started = service.start_analysis(GIT_URL, branch="main", visibility="public")
    final_status = wait_for_terminal_status(service, started["space_id"])
    assert final_status["status"] == "READY", final_status
    return {"started": started, "transitions": list(status_recorder.transitions)}


def component_id(service: CodeKBService, space_id: str, suffix: str, file_stem: str) -> str:
    return next(
        component["id"]
        for component in service.list_components(space_id)
        if component["id"].endswith(suffix) and file_stem in component["id"]
    )
