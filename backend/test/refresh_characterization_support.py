"""Shared parts of the refresh orchestrator characterization tests: repositories, runs, snapshots.

Not named ``test_*``, so pytest does not collect it. Fixture bodies are plain functions here and
the test file registers the ones it needs with ``pytest.fixture(...)``.

The orchestrator is driven through ``RefreshOrchestrator(...).run()`` against a real local git
repository served under a fake remote URL, so the clone, the fetch of the prior commit and the diff
all run real git. Only ``socket.getaddrinfo``, ``subprocess.run``, the Bedrock fakes and the
in-memory S3 Vectors store are replaced; none of those names move when the orchestrator is split.
"""

import dataclasses
import hashlib
import io
import json
import logging
import re
import socket
import subprocess
import tarfile
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from test.config_reload_support import set_env_and_reload_config
from src.analysis.refresh_orchestrator import RefreshOrchestrator
from src.core.file_utils import discard_directory
from src.core.models import RefreshResult
from src.service.codekb_service import CodeKBService
from src.service.pipeline_pool import pipeline_pool
from src.service.source_provider import SOURCE_CACHE_ROOT
from src.vector.s3_vectors_client import S3VectorsClient
from test.bedrock_fakes import FakeBody, anthropic_bytes
from test.characterization import StatusRecorder, assert_matches_golden, snapshot_bucket

GOLDEN_MODULE = "refresh"
BUCKET = "codekb-knowledgebase"
GIT_HOST = "git.example.test"
GIT_URL = f"https://{GIT_HOST}/char-org/refresh-repo.git"
PUBLIC_ADDRESS = "93.184.216.34"
TERMINAL_STATUSES = frozenset({"READY", "FAILED", "REFRESH_FAILED"})
POLL_INTERVAL_SECONDS = 0.05
WAIT_TIMEOUT_SECONDS = 30
ABBREVIATED_COMMIT_LENGTH = 7
SET_ORDERED_KEYS = frozenset({"languages", "languages_detected", "supported_languages"})
GIT_IDENTITY = (
    "-c",
    "user.name=characterization",
    "-c",
    "user.email=characterization@example.invalid",
)
REAL_SUBPROCESS_RUN = subprocess.run

STALE_TREE = {
    "core/stale.py": "def stale_helper():\n    return 0\n",
}

# The first indexed version: pricing is called by checkout (the unchanged caller), the legacy
# module is removed by the next version, and the TypeScript cart is never touched.
TREE_V1 = {
    "core/pricing.py": (
        "def apply_discount(price, rate):\n"
        '    """Return the price after a percentage discount."""\n'
        "    return price - price * rate\n"
    ),
    "core/checkout.py": (
        "from core.pricing import apply_discount\n"
        "\n"
        "\n"
        "def checkout(price):\n"
        '    """Charge a customer the discounted price."""\n'
        "    return apply_discount(price, 0.1)\n"
    ),
    "core/legacy.py": (
        "def legacy_total(prices):\n"
        '    """Sum prices the way the retired billing did."""\n'
        "    return sum(prices)\n"
    ),
    "web/cart.ts": (
        "export class Cart {\n"
        "  private items: number[] = [];\n"
        "\n"
        "  add(price: number): void {\n"
        "    this.items.push(price);\n"
        "  }\n"
        "\n"
        "  total(): number {\n"
        "    return this.items.reduce((sum, price) => sum + price, 0);\n"
        "  }\n"
        "}\n"
    ),
}

# The second version: one modified file, one added file, one removed file.
TREE_V2_CHANGES: dict[str, str | None] = {
    "core/pricing.py": (
        "def apply_discount(price, rate):\n"
        '    """Return the price after a percentage discount, never below zero."""\n'
        "    return max(0, price - price * rate)\n"
    ),
    "core/tax.py": (
        "def add_tax(price, rate=0.2):\n"
        '    """Return the price with sales tax added."""\n'
        "    return price + price * rate\n"
    ),
    "core/legacy.py": None,
}


class RemoteRepository:
    """A local git repository that stands in for the remote behind ``GIT_URL``."""

    def __init__(self, path: Path) -> None:
        self.path = path
        path.mkdir(parents=True)
        self._git("init", "-q", "-b", "main")

    def commit(self, changes: dict[str, str | None], message: str) -> str:
        """Write or (for ``None``) delete files, commit them and return the commit id."""
        for relative, text in changes.items():
            target = self.path / relative
            if text is None:
                target.unlink()
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        self._git("add", "-A")
        self._git(*GIT_IDENTITY, "commit", "-q", "-m", message)
        return self._git("rev-parse", "HEAD").strip()

    def _git(self, *arguments: str) -> str:
        completed = REAL_SUBPROCESS_RUN(
            ["git", "-C", str(self.path), *arguments],
            check=True,
            capture_output=True,
            text=True,
            timeout=60,
        )
        return completed.stdout

    def commits(self) -> list[str]:
        return self._git("rev-list", "--all").split()


def serve_git_url_from_local_repository(tmp_path: Path, monkeypatch) -> RemoteRepository:
    """Serve ``GIT_URL`` from a local repository without touching the network."""
    repository = RemoteRepository(tmp_path / "remote")
    set_env_and_reload_config(monkeypatch, "CODEKB_ALLOWED_GIT_HOSTS", GIT_HOST)
    real_getaddrinfo = socket.getaddrinfo

    def resolve_to_public_address(host, *args, **kwargs):
        if host == GIT_HOST:
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC_ADDRESS, 0))]
        return real_getaddrinfo(host, *args, **kwargs)

    def run_against_local_remote(argv, *args, **kwargs):
        if argv and argv[0] == "git":
            argv = [str(repository.path) if part == GIT_URL else part for part in argv]
            environment = kwargs.get("env")
            if environment is not None:
                kwargs["env"] = {k: v for k, v in environment.items() if k != "GIT_ALLOW_PROTOCOL"}
        return REAL_SUBPROCESS_RUN(argv, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", resolve_to_public_address)
    monkeypatch.setattr(subprocess, "run", run_against_local_remote)
    return repository


def get_service() -> CodeKBService:
    return CodeKBService.instance()


def isolate_vector_store(mock_s3vectors):
    """The fake vector index is session-wide and ignores filters, so each case starts empty."""
    store = mock_s3vectors._vectors_store
    saved = dict(store)
    store.clear()
    yield store
    store.clear()
    store.update(saved)


def discard_source_cache_entries_created_by_the_test():
    """Analysis and refresh hydrate a cache under the fixed production root; do not leave it."""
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


def wait_for_ready(service: CodeKBService, space_id: str) -> dict[str, Any]:
    """Poll until the creation pipeline ends, then until its worker has left the pool."""
    deadline = time.monotonic() + WAIT_TIMEOUT_SECONDS
    status: dict[str, Any] = {}
    while time.monotonic() < deadline:
        status = service.get_analysis_status(space_id)
        if status["status"] in TERMINAL_STATUSES:
            break
        time.sleep(POLL_INTERVAL_SECONDS)
    else:
        pytest.fail(f"creation of {space_id} did not finish in time; last status: {status}")
    while pipeline_pool().in_use and time.monotonic() < deadline:
        time.sleep(POLL_INTERVAL_SECONDS)
    assert status["status"] == "READY", status
    return service.get_analysis_status(space_id)


def create_space_at(service: CodeKBService) -> str:
    """Index the remote's current commit as a new summarized space and return its id."""
    started = service.start_analysis(GIT_URL, branch="main", summarize=True, visibility="public")
    wait_for_ready(service, started["space_id"])
    return started["space_id"]


def read_status(service: CodeKBService, space_id: str) -> dict[str, Any]:
    body = service.kb_manager.s3_client.get_object(
        Bucket=BUCKET, Key=f"spaces/{space_id}/status.json"
    )["Body"]
    return json.loads(body.read())


def read_space_object(service: CodeKBService, space_id: str, name: str) -> bytes:
    body = service.kb_manager.s3_client.get_object(Bucket=BUCKET, Key=f"spaces/{space_id}/{name}")
    return body["Body"].read()


def write_status(service: CodeKBService, space_id: str, status: dict[str, Any]) -> None:
    service.kb_manager.s3_client.put_object(
        Bucket=BUCKET,
        Key=f"spaces/{space_id}/status.json",
        Body=json.dumps(status).encode("utf-8"),
        ContentType="application/json",
    )


def open_refresh_run(service: CodeKBService, space_id: str) -> dict[str, Any]:
    """Write the REFRESHING status ``refresh_space`` writes before it starts the worker.

    Returns the READY status the worker receives as ``prior_status``.
    """
    prior_status = read_status(service, space_id)
    started_at = "2026-01-01T00:00:00+00:00"
    write_status(
        service,
        space_id,
        {
            **prior_status,
            "status": "REFRESHING",
            "current_step": "clone",
            "refresh_pipeline_runs": [
                *prior_status.get("refresh_pipeline_runs", []),
                {"started_at": started_at, "steps": []},
            ],
            "refresh_started_at": started_at,
        },
    )
    return prior_status


@dataclasses.dataclass
class RefreshRun:
    """What one ``RefreshOrchestrator.run()`` returned and what it left behind."""

    result: RefreshResult
    transitions: list[dict[str, str]]
    log_events: list[str]
    vectors_written: list[str]
    vectors_deleted: list[str]


def run_refresh(
    service: CodeKBService,
    space_id: str,
    prior_status: dict[str, Any],
    mock_s3vectors,
    caplog,
) -> RefreshRun:
    """Run the orchestrator once, recording status transitions, log events and vector calls."""
    recorder = StatusRecorder()
    written_before = len(mock_s3vectors.put_vectors.call_args_list)
    deleted_before = len(mock_s3vectors.delete_vectors.call_args_list)
    orchestrator = RefreshOrchestrator(
        space_id,
        prior_status,
        kb_manager=service.kb_manager,
        vectors_client=S3VectorsClient(),
        codekb_service=service,
    )
    recording = recorder.wrap(CodeKBService._update_pipeline_status)
    with (
        caplog.at_level(logging.INFO),
        patch.object(CodeKBService, "_update_pipeline_status", new=recording),
    ):
        result = orchestrator.run()
    return RefreshRun(
        result=result,
        transitions=recorder.transitions,
        log_events=refresh_event_names(caplog),
        vectors_written=sorted(
            vector["key"]
            for call in mock_s3vectors.put_vectors.call_args_list[written_before:]
            for vector in call.kwargs["vectors"]
        ),
        vectors_deleted=sorted(
            key
            for call in mock_s3vectors.delete_vectors.call_args_list[deleted_before:]
            for key in call.kwargs["keys"]
        ),
    )


def refresh_event_names(caplog) -> list[str]:
    """Names of the ``refresh.*`` events the run logged, in order, without their fields."""
    return [
        record.getMessage()
        for record in caplog.records
        if re.fullmatch(r"refresh(\.[a-z_]+)+", record.getMessage())
    ]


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
    """Replace the random space id and the commit ids, which differ on every run."""
    text = json.dumps(sort_set_ordered_lists(document), default=str)
    for identifier, placeholder in placeholders.items():
        text = text.replace(identifier, placeholder)
    return json.loads(text)


def commit_placeholders(repository: RemoteRepository) -> dict[str, str]:
    """Placeholders for commit ids, in full and as the abbreviation the status keeps as a trigger."""
    commits = repository.commits()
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


def describe_components(knowledge_base: dict[str, Any]) -> dict[str, Any]:
    """Per component: where it is, what it is and the hash of its source text."""
    return {
        "fields": sorted(knowledge_base),
        "components": {
            component["id"]: {
                "type": component["type"],
                "language": component["language"],
                "file_path": component["file_path"],
                "line_range": [component["line_number"], component["end_line_number"]],
                "content_hash": component["content_hash"],
            }
            for component in knowledge_base["components"]
        },
        "call_graph": {
            caller: sorted(callee[0] if isinstance(callee, list) else callee for callee in callees)
            for caller, callees in sorted(knowledge_base["call_graph"].items())
        },
    }


def snapshot_space_objects(service: CodeKBService, space_id: str) -> dict[str, Any]:
    """Every object under the space except status.json, which the golden records on its own."""
    objects = snapshot_bucket(service.kb_manager.s3_client, BUCKET, f"spaces/{space_id}/")
    objects.pop(f"spaces/{space_id}/status.json")
    for key in objects:
        body_loader = service.kb_manager.s3_client.get_object
        if key.endswith("source.tar.gz") or key.endswith("source.tar.gz.staging"):
            objects[key] = describe_archive(body_loader(Bucket=BUCKET, Key=key)["Body"].read())
        elif key.endswith("knowledge_base.json"):
            objects[key] = describe_components(objects[key])
    return objects


def describe_vector_store(store: dict[str, dict[str, Any]]) -> dict[str, Any]:
    return {
        key: {
            "metadata_fields": sorted(vector["metadata"]),
            "description": vector["metadata"]["description"],
        }
        for key, vector in sorted(store.items())
    }


def assert_refresh_case(
    case: str,
    service: CodeKBService,
    space_id: str,
    run: RefreshRun,
    store: dict[str, dict[str, Any]],
    placeholders: dict[str, str],
) -> None:
    document = {
        "schema_version": 1,
        "case": case,
        "result": dataclasses.asdict(run.result),
        "status_transitions": run.transitions,
        "final_status": read_status(service, space_id),
        "s3_objects": snapshot_space_objects(service, space_id),
        "vectors_written_by_run": run.vectors_written,
        "vectors_deleted_by_run": run.vectors_deleted,
        "vector_store_after_run": describe_vector_store(store),
        "log_events": run.log_events,
    }
    assert_matches_golden(GOLDEN_MODULE, case, mask_identifiers(document, placeholders))
