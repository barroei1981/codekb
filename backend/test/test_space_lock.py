"""Space lock core against moto: acquire, refuse, take over, renew, flag, release, run control."""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from src.core.logging_utils import ConfigurationError
from src.persistence.conditional_store import ConditionalObjectStore, ConditionalStoreError
from src.service.errors import SpaceBusyError, SpaceLockUnavailableError
from src.service.space_lock import (
    LeaseKeeper,
    LockLease,
    LockLost,
    LockRecord,
    RunControl,
    RunStopped,
    SpaceLock,
    current_replica_id,
)

BUCKET = "codekb-knowledgebase"
LEASE_SECONDS = 120
RENEW_SECONDS = 30


class FakeClock:
    def __init__(self) -> None:
        self.now = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: int) -> None:
        self.now += timedelta(seconds=seconds)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def store(mock_s3) -> ConditionalObjectStore:
    return ConditionalObjectStore(mock_s3, BUCKET)


def make_lock(store, clock, **overrides) -> SpaceLock:
    settings = {
        "lease_seconds": LEASE_SECONDS,
        "renew_seconds": RENEW_SECONDS,
        "stop_poll_seconds": 0,
        "clock": clock,
    }
    return SpaceLock(store, **{**settings, **overrides})


@pytest.fixture
def lock(store, clock) -> SpaceLock:
    return make_lock(store, clock)


@pytest.fixture
def space_id() -> str:
    return f"lock-test-{uuid4().hex}"


def test_acquire_free_space_writes_lock_record(lock, store, space_id):
    lease = lock.acquire(space_id, "refresh")

    assert lease.record.operation == "refresh"
    body, etag = store.read_json(f"spaces/{space_id}/lock.json")
    assert etag == lease.etag
    assert body["schema_version"] == 1
    assert body["holder"] == {"replica_id": current_replica_id(), "run_id": lease.record.run_id}


def test_second_acquire_refused_with_operation_and_since(lock, clock, space_id):
    first = lock.acquire(space_id, "refresh")
    clock.advance(10)

    with pytest.raises(SpaceBusyError) as refused:
        lock.acquire(space_id, "delete")

    assert refused.value.operation == "refresh"
    assert refused.value.since == first.record.acquired_at.isoformat()
    assert refused.value.status_code == 409
    assert "refresh" in str(refused.value)


def test_expired_lease_taken_over(lock, clock, space_id):
    first = lock.acquire(space_id, "refresh")
    clock.advance(LEASE_SECONDS + 1)

    second = lock.acquire(space_id, "delete")

    assert second.record.operation == "delete"
    assert second.record.run_id != first.record.run_id
    assert lock.peek(space_id).run_id == second.record.run_id


def test_lease_still_valid_at_expiry_instant_is_not_taken(lock, clock, space_id):
    lock.acquire(space_id, "refresh")
    clock.advance(LEASE_SECONDS)

    with pytest.raises(SpaceBusyError):
        lock.acquire(space_id, "delete")


def test_take_over_expired_returns_none_while_lease_is_valid(lock, space_id):
    lock.acquire(space_id, "refresh")

    assert lock.take_over_expired(space_id, "delete", uuid4().hex) is None


def test_take_over_expired_returns_none_on_free_space(lock, space_id):
    assert lock.take_over_expired(space_id, "delete", uuid4().hex) is None


def test_two_takeovers_only_one_wins(store, clock, space_id):
    first_lock = make_lock(store, clock)
    second_lock = make_lock(store, clock)
    first_lock.acquire(space_id, "refresh")
    clock.advance(LEASE_SECONDS + 1)
    expired_snapshot = store.read_json(f"spaces/{space_id}/lock.json")

    assert first_lock.take_over_expired(space_id, "delete", uuid4().hex) is not None

    class StaleReads:
        """Both replicas read the lock before either one wrote."""

        def __getattr__(self, name):
            return getattr(store, name)

        def read_json(self, key):
            return expired_snapshot

    second_lock._store = StaleReads()
    assert second_lock.take_over_expired(space_id, "analysis", uuid4().hex) is None
    assert lock_holder_operation(store, space_id) == "delete"


def lock_holder_operation(store, space_id) -> str:
    return store.read_json(f"spaces/{space_id}/lock.json")[0]["operation"]


def test_two_spaces_independent(lock, space_id):
    other_space = f"{space_id}-other"

    first = lock.acquire(space_id, "refresh")
    second = lock.acquire(other_space, "refresh")

    assert first.space_id != second.space_id


def test_renew_extends_expiry(lock, clock, space_id):
    lease = lock.acquire(space_id, "analysis")
    clock.advance(RENEW_SECONDS)

    renewed = lock.renew(lease)

    assert renewed.record.expires_at == clock.now + timedelta(seconds=LEASE_SECONDS)
    assert renewed.record.acquired_at == lease.record.acquired_at
    assert renewed.etag != lease.etag


def test_renew_after_takeover_raises_lock_lost(lock, clock, space_id):
    lease = lock.acquire(space_id, "refresh")
    clock.advance(LEASE_SECONDS + 1)
    lock.acquire(space_id, "delete")

    with pytest.raises(LockLost):
        lock.renew(lease)


def test_renew_after_lock_deleted_raises_lock_lost(lock, store, space_id):
    lease = lock.acquire(space_id, "refresh")
    store.delete(f"spaces/{space_id}/lock.json")

    with pytest.raises(LockLost):
        lock.renew(lease)


def test_renew_survives_flag_set_by_another_replica(lock, space_id):
    lease = lock.acquire(space_id, "refresh")
    lock.request_stop(space_id)

    renewed = lock.renew(lease)

    assert renewed.record.stop_requested is True


def test_release_frees_the_space(lock, space_id):
    lease = lock.acquire(space_id, "refresh")

    assert lock.release(lease) is True
    assert lock.peek(space_id) is None
    lock.acquire(space_id, "delete")


def test_release_after_flag_update_still_deletes(lock, space_id):
    lease = lock.acquire(space_id, "refresh")
    lock.request_follow_up(space_id)

    assert lock.release(lease) is True
    assert lock.peek(space_id) is None


def test_release_after_takeover_leaves_new_holder(lock, clock, space_id):
    lease = lock.acquire(space_id, "refresh")
    clock.advance(LEASE_SECONDS + 1)
    successor = lock.acquire(space_id, "delete")

    assert lock.release(lease) is False
    assert lock.peek(space_id).run_id == successor.record.run_id


def test_release_store_error_is_logged_not_raised(store, clock, space_id, caplog):
    lock = make_lock(store, clock)
    lease = lock.acquire(space_id, "refresh")
    lock._store = MagicMock()
    lock._store.read_json.side_effect = ConditionalStoreError("down")

    assert lock.release(lease) is False
    assert "space_lock.release_failed" in caplog.text


def test_request_stop_sets_flag_and_names_operation(lock, space_id):
    lock.acquire(space_id, "overview")

    assert lock.request_stop(space_id) == "overview"
    assert lock.peek(space_id).stop_requested is True


def test_request_stop_on_free_space_returns_none(lock, space_id):
    assert lock.request_stop(space_id) is None


def test_request_stop_on_expired_lease_returns_none(lock, clock, space_id):
    lock.acquire(space_id, "refresh")
    clock.advance(LEASE_SECONDS + 1)

    assert lock.request_stop(space_id) is None


def test_request_follow_up_sets_flag(lock, space_id):
    assert lock.request_follow_up(space_id) is False
    lock.acquire(space_id, "settings")

    assert lock.request_follow_up(space_id) is True
    assert lock.peek(space_id).follow_up_requested is True


def test_mark_checkpoint_sets_flag_for_holder(lock, space_id):
    lease = lock.acquire(space_id, "refresh")

    marked = lock.mark_checkpoint(lease)

    assert marked.record.checkpoint is True
    assert lock.peek(space_id).checkpoint is True


def test_mark_checkpoint_after_takeover_raises_lock_lost(lock, clock, space_id):
    lease = lock.acquire(space_id, "refresh")
    clock.advance(LEASE_SECONDS + 1)
    lock.acquire(space_id, "delete")

    with pytest.raises(LockLost):
        lock.mark_checkpoint(lease)


def test_flag_update_retries_after_lost_etag_race(lock, store, space_id):
    lock.acquire(space_id, "refresh")
    real_replace = store.replace_json
    attempts = []

    def replace_after_a_competing_write(key, body, etag):
        attempts.append(etag)
        if len(attempts) == 1:
            real_replace(key, body, etag)
        return real_replace(key, body, etag)

    lock._store = MagicMock(wraps=store)
    lock._store.replace_json.side_effect = replace_after_a_competing_write

    assert lock.request_stop(space_id) == "refresh"
    assert len(attempts) == 2


def test_unknown_schema_version_reads_as_held_and_is_not_rewritten(lock, store, clock, space_id):
    key = f"spaces/{space_id}/lock.json"
    store.create_json(key, {"schema_version": 99, "operation": "refresh"})
    clock.advance(10 * LEASE_SECONDS)

    with pytest.raises(SpaceBusyError) as refused:
        lock.acquire(space_id, "delete")
    assert refused.value.operation == "refresh"
    assert lock.request_stop(space_id) is None
    assert store.read_json(key)[0] == {"schema_version": 99, "operation": "refresh"}


def test_unreadable_record_refuses_with_unavailable(lock, store, space_id):
    store.create_json(f"spaces/{space_id}/lock.json", {"schema_version": 1})

    with pytest.raises(SpaceLockUnavailableError):
        lock.acquire(space_id, "delete")


def test_store_error_on_acquire_raises_unavailable(clock, space_id):
    broken_store = MagicMock()
    broken_store.create_json.side_effect = ConditionalStoreError("S3 down")

    with pytest.raises(SpaceLockUnavailableError) as unavailable:
        make_lock(broken_store, clock).acquire(space_id, "refresh")

    assert unavailable.value.status_code == 503


def test_unknown_operation_is_a_programming_error(lock, space_id):
    with pytest.raises(ValueError):
        lock.acquire(space_id, "reindex")


def test_record_has_no_identity_fields(lock, store, space_id):
    lock.acquire(space_id, "refresh")

    body, _ = store.read_json(f"spaces/{space_id}/lock.json")

    assert set(body) == {
        "schema_version",
        "operation",
        "holder",
        "acquired_at",
        "renewed_at",
        "expires_at",
        "stop_requested",
        "follow_up_requested",
        "checkpoint",
    }
    assert set(body["holder"]) == {"replica_id", "run_id"}


def test_record_round_trips_through_json(lock, space_id):
    record = lock.acquire(space_id, "refresh").record

    assert LockRecord.from_json(record.to_json()) == record


def test_lease_not_more_than_twice_renew_is_rejected(store, clock):
    with pytest.raises(ConfigurationError):
        make_lock(store, clock, lease_seconds=60, renew_seconds=30)


def test_replica_id_is_stable_and_bounded():
    assert current_replica_id() == current_replica_id()
    assert len(current_replica_id()) <= 128


def started_keeper(lock, space_id, operation="refresh") -> tuple[LockLease, LeaseKeeper]:
    lease = lock.acquire(space_id, operation)
    return lease, LeaseKeeper(lock, lease)


def test_keeper_renew_once_updates_its_lease(lock, clock, space_id):
    lease, keeper = started_keeper(lock, space_id)
    clock.advance(RENEW_SECONDS)

    assert keeper.renew_once() is True
    assert keeper.lease.record.renewed_at == clock.now
    assert keeper.lease.etag != lease.etag


def test_keeper_marks_lost_when_taken_over(lock, clock, space_id):
    _, keeper = started_keeper(lock, space_id)
    clock.advance(LEASE_SECONDS + 1)
    lock.acquire(space_id, "delete")

    assert keeper.renew_once() is False
    assert keeper.lost.is_set()


def test_keeper_tolerates_store_error_until_the_lease_runs_out(lock, clock, space_id):
    _, keeper = started_keeper(lock, space_id)
    lock._store = MagicMock()
    lock._store.read_json.side_effect = ConditionalStoreError("blip")

    clock.advance(RENEW_SECONDS)
    assert keeper.renew_once() is True
    assert not keeper.lost.is_set()

    clock.advance(LEASE_SECONDS)
    assert keeper.renew_once() is False
    assert keeper.lost.is_set()


def test_keeper_thread_stops_promptly(lock, space_id):
    _, keeper = started_keeper(lock, space_id)
    keeper.start()

    keeper.stop()

    assert not keeper.is_alive()


def test_hold_keeps_the_lock_for_the_block_and_releases_after(lock, space_id):
    with lock.hold(space_id, "refresh") as lease:
        assert lock.peek(space_id).run_id == lease.record.run_id
        with pytest.raises(SpaceBusyError):
            lock.acquire(space_id, "delete")

    assert lock.peek(space_id) is None


def test_hold_releases_when_the_block_raises(lock, space_id):
    with pytest.raises(RuntimeError):
        with lock.hold(space_id, "refresh"):
            raise RuntimeError("pipeline failed")

    assert lock.peek(space_id) is None


def run_control(lock, space_id, poll_seconds=0) -> RunControl:
    lease, keeper = started_keeper(lock, space_id)
    return RunControl(lock, lease, keeper, poll_seconds=poll_seconds)


def test_request_stop_sets_flag_and_runcontrol_raises(lock, space_id):
    control = run_control(lock, space_id)
    control.checkpoint("parse")

    lock.request_stop(space_id)

    with pytest.raises(RunStopped) as stopped:
        control.checkpoint("summarize")
    assert stopped.value.safe_point == "summarize"


def test_runcontrol_raises_lock_lost_when_keeper_lost(lock, clock, space_id):
    control = run_control(lock, space_id)
    clock.advance(LEASE_SECONDS + 1)
    lock.acquire(space_id, "delete")
    control._keeper.renew_once()

    with pytest.raises(LockLost):
        control.checkpoint("parse")


def test_runcontrol_raises_lock_lost_when_lock_changed_hands(lock, clock, space_id):
    control = run_control(lock, space_id)
    clock.advance(LEASE_SECONDS + 1)
    lock.acquire(space_id, "delete")

    with pytest.raises(LockLost):
        control.checkpoint("parse")


def test_runcontrol_reads_lock_at_most_every_poll_interval(lock, space_id):
    control = run_control(lock, space_id, poll_seconds=3600)
    control.checkpoint("first")
    lock.request_stop(space_id)

    control.checkpoint("second")


def test_runcontrol_ignores_store_errors_while_polling(lock, space_id):
    control = run_control(lock, space_id)
    lock._store = MagicMock()
    lock._store.read_json.side_effect = ConditionalStoreError("blip")

    control.checkpoint("parse")


def test_runcontrol_lease_follows_the_keeper(lock, clock, space_id):
    control = run_control(lock, space_id)
    clock.advance(RENEW_SECONDS)
    control._keeper.renew_once()

    assert control.lease.record.renewed_at == clock.now
