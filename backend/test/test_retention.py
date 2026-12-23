"""The retention job: audit days and chats past their period, run once a day on one replica."""

import ast
import asyncio
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from src.core import config as config_module
from src.core.config import ConfigurationManager
from src.core.logging_utils import ConfigurationError
from src.persistence.audit_store import AuditStore
from src.persistence.chat_store import ChatStore
from src.persistence.conditional_store import ConditionalObjectStore
from src.service.replica_jobs import DailyJob, ReplicaJobRunner, periodic_jobs
from src.service.retention import RetentionJob, RetentionResult, retention_job_for

SOURCE_ROOT = Path(__file__).resolve().parent.parent / "src"
WAIT_SECONDS = 10


class FakeClock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def conditional_store(mock_s3) -> ConditionalObjectStore:
    bucket = f"retention-{uuid4().hex}"
    mock_s3.create_bucket(Bucket=bucket)
    return ConditionalObjectStore(mock_s3, bucket)


@pytest.fixture
def audit_store(conditional_store) -> AuditStore:
    return AuditStore(conditional_store)


@pytest.fixture
def chat_store(conditional_store) -> ChatStore:
    return ChatStore(conditional_store)


def put_entry(audit_store: AuditStore, day: date) -> None:
    moment = datetime(day.year, day.month, day.day, 9, 30, tzinfo=timezone.utc)
    audit_store.put(moment, uuid4().hex, {"day": day.isoformat()})


def put_chat(chat_store: ChatStore, subject: str, updated_at: datetime) -> str:
    chat_id = uuid4().hex
    chat_store.put(
        subject,
        {
            "schema_version": 1,
            "chat_id": chat_id,
            "owner_subject": subject,
            "title": "t",
            "updated_at": updated_at.isoformat(),
            "history": [],
        },
    )
    return chat_id


def days_with_entries(audit_store: AuditStore, days: list[date]) -> list[date]:
    return [day for day in days if audit_store.list_day(day, None, 1)]


def test_audit_days_older_than_period_deleted_newer_kept(audit_store, chat_store):
    today = date(2032, 6, 1)
    cutoff = today - timedelta(days=30)
    days = [
        date(2031, 12, 31),
        cutoff - timedelta(days=1),
        cutoff,
        cutoff + timedelta(days=1),
        today,
    ]
    for day in days:
        put_entry(audit_store, day)
    clock = FakeClock(datetime(2032, 6, 1, 12, 0, tzinfo=timezone.utc))

    result = RetentionJob(audit_store, chat_store, 30, 90, clock).run_once()

    assert result == RetentionResult(audit_days_deleted=2, chats_deleted=0, errors=0)
    assert days_with_entries(audit_store, days) == days[2:]


def test_chats_older_than_period_deleted(audit_store, chat_store):
    now = datetime.now(timezone.utc) + timedelta(days=400)
    old_id = put_chat(chat_store, "sub-a", now - timedelta(days=91))
    new_id = put_chat(chat_store, "sub-a", now - timedelta(days=89))

    result = RetentionJob(audit_store, chat_store, 365, 90, FakeClock(now)).run_once()

    assert result.chats_deleted == 1
    assert chat_store.get("sub-a", old_id) is None
    assert chat_store.get("sub-a", new_id) is not None


def test_a_failing_day_is_counted_and_the_other_work_goes_on(audit_store, chat_store):
    put_entry(audit_store, date(2031, 1, 1))
    put_entry(audit_store, date(2031, 1, 2))
    real_delete_day = audit_store.delete_day
    audit_store.delete_day = lambda day: (0, 1) if day == date(2031, 1, 1) else real_delete_day(day)
    clock = FakeClock(datetime(2032, 6, 1, tzinfo=timezone.utc))

    result = RetentionJob(audit_store, chat_store, 30, 90, clock).run_once()

    assert result == RetentionResult(audit_days_deleted=1, chats_deleted=0, errors=1)
    assert days_with_entries(audit_store, [date(2031, 1, 1), date(2031, 1, 2)]) == [
        date(2031, 1, 1)
    ]


def test_only_retention_module_deletes_audit():
    callers = set()
    for path in SOURCE_ROOT.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Attribute) and node.attr == "delete_day":
                callers.add(path.relative_to(SOURCE_ROOT).as_posix())

    assert callers == {"service/retention.py"}


@pytest.mark.parametrize("key", ["audit.retention_days", "chats.retention_days"])
@pytest.mark.parametrize("bad_value", ["0", "-5", "many"])
def test_invalid_retention_days_refuses_startup(monkeypatch, key, bad_value):
    env_name = "CODEKB_" + key.replace(".", "_").upper()
    monkeypatch.setenv(env_name, bad_value)
    manager = ConfigurationManager()
    manager.load_configuration()
    monkeypatch.setattr(config_module, "_config_manager", manager)

    with pytest.raises(ConfigurationError, match=key):
        retention_job_for(MagicMock())


def test_invalid_run_time_refuses_startup(monkeypatch):
    monkeypatch.setenv("CODEKB_RETENTION_RUN_AT_UTC", "25:99")
    manager = ConfigurationManager()
    manager.load_configuration()
    monkeypatch.setattr(config_module, "_config_manager", manager)

    with pytest.raises(ConfigurationError, match="retention.run_at_utc"):
        periodic_jobs(MagicMock())


def test_defaults_are_a_year_of_audit_ninety_days_of_chats_and_three_in_the_morning():
    manager = ConfigurationManager()
    manager.load_configuration()

    assert manager.get_config_value("audit.retention_days") == 365
    assert manager.get_config_value("chats.retention_days") == 90
    assert manager.get_config_value("retention.run_at_utc") == "03:00"


class CountingWork:
    def __init__(self, fail: bool = False) -> None:
        self.calls = 0
        self._fail = fail

    def __call__(self) -> RetentionResult:
        self.calls += 1
        if self._fail:
            raise RuntimeError("deletion broke")
        return RetentionResult(audit_days_deleted=2, chats_deleted=5, errors=0)


def daily_job(store, clock, work, name="retention") -> DailyJob:
    return DailyJob(name, store, time(3, 0), work, clock=clock, interval_seconds=60)


def test_job_waits_for_the_run_time(conditional_store):
    clock = FakeClock(datetime(2032, 6, 1, 2, 59, tzinfo=timezone.utc))
    work = CountingWork()
    job = daily_job(conditional_store, clock, work)

    job.run_once()
    assert work.calls == 0

    clock.now = datetime(2032, 6, 1, 3, 0, tzinfo=timezone.utc)
    job.run_once()
    assert work.calls == 1


def test_job_runs_once_a_day_and_again_the_next_day(conditional_store):
    clock = FakeClock(datetime(2032, 6, 1, 3, 5, tzinfo=timezone.utc))
    work = CountingWork()
    job = daily_job(conditional_store, clock, work)

    job.run_once()
    clock.now += timedelta(hours=5)
    job.run_once()
    assert work.calls == 1

    clock.now += timedelta(days=1)
    job.run_once()
    assert work.calls == 2


def test_job_does_not_try_to_claim_again_after_the_first_attempt_of_the_day(conditional_store):
    clock = FakeClock(datetime(2032, 6, 1, 3, 5, tzinfo=timezone.utc))
    job = daily_job(conditional_store, clock, CountingWork())

    with patch("src.service.replica_jobs.claim_daily", return_value=False) as claim:
        job.run_once()
        job.run_once()

    assert claim.call_count == 1


def test_job_records_the_outcome_in_the_claim(conditional_store):
    clock = FakeClock(datetime(2032, 6, 1, 3, 5, tzinfo=timezone.utc))

    daily_job(conditional_store, clock, CountingWork()).run_once()

    body, _ = conditional_store.read_json("jobs/retention/2032-06-01.json")
    assert body["state"] == "completed"
    assert body["result"] == {"audit_days": 2, "chats": 5, "errors": 0}
    assert {"replica_id", "claimed_at"} <= set(body)


def test_job_records_a_failure_and_raises_it(conditional_store):
    clock = FakeClock(datetime(2032, 6, 1, 3, 5, tzinfo=timezone.utc))
    work = CountingWork(fail=True)
    job = daily_job(conditional_store, clock, work)

    with pytest.raises(RuntimeError, match="deletion broke"):
        job.run_once()
    job.run_once()

    body, _ = conditional_store.read_json("jobs/retention/2032-06-01.json")
    assert body["state"] == "failed"
    assert work.calls == 1


def test_job_claimed_once_across_two_runners(conditional_store):
    clock = FakeClock(datetime(2032, 6, 1, 3, 5, tzinfo=timezone.utc))
    works = [CountingWork(), CountingWork()]
    runners = [
        ReplicaJobRunner([daily_job(conditional_store, clock, work)], clock=clock) for work in works
    ]
    clock.now += timedelta(seconds=60)

    async def run_both() -> None:
        await asyncio.wait_for(
            asyncio.gather(*(runner.run_due() for runner in runners)), WAIT_SECONDS
        )

    asyncio.run(run_both())

    assert sorted(work.calls for work in works) == [0, 1]
