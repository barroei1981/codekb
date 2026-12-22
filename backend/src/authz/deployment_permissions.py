"""Deployment-level permissions, held by the administrators named in configuration (ADR-9).

Repository rights follow the git host (``ladder.py``). These rights belong to the
deployment itself and are separate from them: an empty configuration means nobody holds them.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from ..core.config import get_config
from ..core.logging_utils import ConfigurationError

if TYPE_CHECKING:
    from ..api.auth import UserIdentity

AUDIT_READ: Final = "audit:read"
USERS_PURGE: Final = "users:purge"
ALL_PERMISSIONS: Final = frozenset({AUDIT_READ, USERS_PURGE})


def _configured_names(key: str) -> frozenset[str]:
    raw = get_config(key, [])
    if not isinstance(raw, list) or not all(isinstance(entry, str) for entry in raw):
        raise ConfigurationError(f"{key} must be a list of strings")
    return frozenset(entry.strip() for entry in raw if entry.strip())


def admin_subjects() -> frozenset[str]:
    return _configured_names("authz.admin_subjects")


def admin_groups() -> frozenset[str]:
    return _configured_names("authz.admin_groups")


def _is_administrator(identity: UserIdentity | None) -> bool:
    if identity is None:
        return False
    if identity.sub and identity.sub in admin_subjects():
        return True
    return not admin_groups().isdisjoint(identity.groups)


def has_permission(identity: UserIdentity | None, permission: str) -> bool:
    return permission in ALL_PERMISSIONS and _is_administrator(identity)


def permissions_for(identity: UserIdentity | None) -> list[str]:
    return sorted(ALL_PERMISSIONS) if _is_administrator(identity) else []
