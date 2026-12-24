"""Hyperspaces proposed from a shared library or a service call (FR-24)."""

import time
from datetime import date, datetime, timezone
from unittest.mock import patch

import pytest

from src.analysis.orchestrator import AnalysisOrchestrator
from src.persistence.knowledge_base_manager import KnowledgeBaseManager
from src.service.codekb_service import CodeKBService
from src.service.replica_jobs import claim_daily, periodic_jobs
from test.config_reload_support import set_env_and_reload_config

BUCKET = "codekb-knowledgebase"
CLIENT = {
    "client.py": (
        "def fetch():\n"
        '    return requests.get("https://user:secret@orders.example/orders/42?token=abc")\n'
    ),
    "requirements.txt": "",
    "pyproject.toml": '[project]\nname = "client"\ndependencies = ["shared-lib"]\n',
}
ORDERS = {
    "api.py": '@app.get("/orders/{order_id}")\ndef one_order(order_id):\n    return order_id\n'
}
LIBRARY = {
    "pyproject.toml": '[project]\nname = "shared_lib"\n',
    "lib.py": "def helper():\n    pass\n",
}


@pytest.fixture(autouse=True)
def empty_bucket(mock_s3):
    """The job reads every space in the bucket, which the session's other tests share."""

    def clear():
        for page in mock_s3.get_paginator("list_objects_v2").paginate(Bucket=BUCKET):
            for entry in page.get("Contents", []):
                mock_s3.delete_object(Bucket=BUCKET, Key=entry["Key"])

    clear()
    yield
    clear()


@pytest.fixture
def index(tmp_path):
    """Analyse repositories into READY spaces whose source the service can read."""
    service = CodeKBService.instance()
    roots = {}

    def run(space_id: str, files: dict[str, str]) -> str:
        roots[space_id] = root = tmp_path / space_id
        root.mkdir()
        for relative, text in files.items():
            (root / relative).write_text(text)
        AnalysisOrchestrator(KnowledgeBaseManager()).analyze_space(root, space_id)
        service.write_status(space_id, {"space_id": space_id, "status": "READY"})
        return space_id

    with patch.object(service, "ensure_source_local", side_effect=roots.__getitem__):
        yield run


def _run() -> int:
    return CodeKBService.instance().proposals.run_daily(time.monotonic() + 60)


def _open() -> list[dict]:
    return CodeKBService.instance().proposals.list_visible(None)


def test_service_call_between_two_spaces_proposed_with_evidence(index):
    index("web", CLIENT), index("orders", ORDERS)

    assert _run() == 1

    (proposal,) = _open()
    assert proposal["spaces"] == ["orders", "web"]
    (evidence,) = proposal["evidence"]
    assert (evidence["kind"], evidence["from_space"], evidence["to_space"]) == (
        "service_call",
        "web",
        "orders",
    )
    assert evidence["basis"] == "url_path_match_heuristic"
    assert evidence["detail"] == (
        'GET /orders/{} matched by "https://orders.example/orders/42"'
    )
    assert evidence["file_path"] == "client.py"


def test_shared_library_proposed(index):
    index("web", CLIENT), index("lib", LIBRARY)

    _run()

    (proposal,) = _open()
    (evidence,) = proposal["evidence"]
    assert (evidence["kind"], evidence["detail"], evidence["basis"]) == (
        "shared_library",
        "pypi:shared-lib",
        "manifest_name",
    )


def test_two_publishers_of_one_name_are_marked_ambiguous(index):
    index("web", CLIENT), index("lib", LIBRARY), index("fork", LIBRARY)

    _run()

    (proposal,) = _open()
    assert [e["ambiguous"] for e in proposal["evidence"]] == [True, True]


def test_existing_hyperspace_not_proposed(index):
    index("web", CLIENT), index("orders", ORDERS)
    CodeKBService.instance().create_hyperspace("both", ["web", "orders"])

    assert _run() == 0


def test_dismissed_not_reopened(index):
    index("web", CLIENT), index("orders", ORDERS)
    _run()
    proposals = CodeKBService.instance().proposals
    proposals.dismiss(_open()[0]["proposal_id"], None)

    _run()

    assert _open() == []


def test_a_proposal_whose_member_is_gone_is_removed(index):
    index("web", CLIENT), index("orders", ORDERS)
    _run()
    service = CodeKBService.instance()

    with patch.object(service, "list_spaces", return_value=[{"space_id": "web"}]):
        _run()

    assert _open() == []


def test_a_group_is_no_larger_than_the_limit(index):
    index("web", CLIENT), index("orders", ORDERS), index("lib", LIBRARY)

    with patch(
        "src.service.hyperspace_proposals.require_config",
        side_effect=lambda key: {"proposals.max_members": 2}.get(key, 2000),
    ):
        _run()

    assert [len(p["spaces"]) for p in _open()] == [2]


def test_job_claimed_once_per_day():
    store = CodeKBService.instance().space_lock.store
    day = date(2027, 1, 2)

    assert claim_daily(store, "hyperspace_proposals", day) is True
    assert claim_daily(store, "hyperspace_proposals", day) is False


def _proposal_jobs() -> list:
    jobs = periodic_jobs(CodeKBService.instance())
    return [job for job in jobs if job.name == "hyperspace_proposals"]


def test_the_daily_job_is_off_by_default(monkeypatch):
    set_env_and_reload_config(monkeypatch, "CODEKB_PROPOSALS_ENABLED", None)

    assert _proposal_jobs() == []


def test_the_enabled_daily_job_writes_proposals(index, monkeypatch):
    set_env_and_reload_config(monkeypatch, "CODEKB_PROPOSALS_ENABLED", "true")
    index("web", CLIENT), index("orders", ORDERS)
    monkeypatch.setattr(
        CodeKBService.instance().space_lock,
        "now",
        lambda: datetime(2027, 1, 3, 4, tzinfo=timezone.utc),
    )
    (job,) = _proposal_jobs()

    job.run_once()

    assert [p["spaces"] for p in _open()] == [["orders", "web"]]


def test_a_proposal_naming_a_deleted_space_is_not_listed(index):
    index("web", CLIENT), index("orders", ORDERS)
    _run()
    service = CodeKBService.instance()
    read_status = service.read_status

    with patch.object(
        service,
        "read_status",
        side_effect=lambda space_id: None if space_id == "orders" else read_status(space_id),
    ):
        assert _open() == []
