"""Helpers for tests that let the lease sweeper find a run an earlier test left interrupted."""

from typing import Any

from src.service.codekb_service import CodeKBService
from src.service.run_recovery import SweepReport, lease_sweeper_for
from src.service.space_lock import LEASE_MARKER_PREFIX, lease_marker_key
from test.codekb_service_characterization_support import wait_for


def sweep_only(service: CodeKBService, space_id: str) -> SweepReport:
    """One sweep over the lease of ``space_id`` alone; the bucket also holds other tests' leases."""
    store = service.space_lock.store
    for key in store.list_keys(LEASE_MARKER_PREFIX):
        if key != lease_marker_key(space_id):
            store.delete(key)
    return lease_sweeper_for(service).sweep_once()


def wait_for_status(service: CodeKBService, space_id: str, expected: str) -> dict[str, Any]:
    """Wait until the space reports ``expected`` and its run has ended."""
    return wait_for(
        service, space_id, lambda status: status["status"] == expected, what=f"status {expected}"
    )
