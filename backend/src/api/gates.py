"""Route authorization gates. Sync deps (run in the threadpool); no-op when off."""

from __future__ import annotations

import logging
from collections.abc import Callable

from fastapi import Request

from ..authz import repo_access
from ..authz.deployment_permissions import ALL_PERMISSIONS, has_permission
from ..authz.errors import AuthzError, PermissionDenied, ReadDenied, RepoReadDenied, WriteDenied
from ..authz.repo_key import repo_key
from ..authz.startup import require_authorization
from ..gitcreds.providers import get_provider
from ..service.audit_log import current_request_id
from ..service.codekb_service import (
    CodeKBService,
    lookup_repo_visibility,
    validate_git_url,
)
from .audit_changes import actor_from_request
from .auth import current_auth_context, require_current_user

logger = logging.getLogger("codekb.api.gates")

# Audit action of every route guarded by gate_write, by route name. A test fails for a
# route without an entry; the fallback only keeps an unmapped denial audited.
UNMAPPED_ROUTE_ACTION = "space.change"
ROUTE_ACTIONS: dict[str, str] = {
    "refresh_space": "space.refresh",
    "delete_space": "space.delete",
    "generate_overview": "space.overview",
    "stop_run": "space.stop",
    "set_schedule": "space.schedule.set",
    "remove_schedule": "space.schedule.remove",
    "put_ignore_patterns": "space.settings.ignore_patterns",
    "put_language_patterns": "space.settings.language_patterns",
    "put_space_settings": "space.settings.model",
    "rotate_webhook": "space.webhook.rotate",
}


def audit_denied(
    request: Request, action: str, object_type: str, object_id: str, exc: AuthzError
) -> None:
    """Write the ``denied`` entry for a refused change; the caller re-raises the refusal."""
    try:
        CodeKBService.instance().audit.record_completion(
            actor_from_request(request),
            action,
            object_type,
            object_id,
            "denied",
            {"reason": exc.code},
            request_id=current_request_id(),
        )
    except Exception:
        # The caller is told it was refused whatever happens to the entry about it.
        logger.exception("audit of a refused change failed")


def gate_read(space_id: str, request: Request) -> None:
    """Require READ. A missing space reads as denied (never confirms it exists)."""
    if not require_authorization():
        return
    ctx = current_auth_context(request)
    record = CodeKBService.instance().read_status(space_id)
    if record is None:
        raise ReadDenied()
    repo_access.can_read(ctx, record)


def gate_write(space_id: str, request: Request) -> None:
    """Require WRITE (checks READ first). A refusal is audited."""
    if not require_authorization():
        return
    try:
        ctx = current_auth_context(request)
        record = CodeKBService.instance().read_status(space_id)
        if record is None:
            raise ReadDenied()
        repo_access.can_write(ctx, record)
    except (ReadDenied, WriteDenied) as error:
        action = ROUTE_ACTIONS.get(request.scope["route"].name, UNMAPPED_ROUTE_ACTION)
        audit_denied(request, action, "space", space_id, error)
        raise


def can_write_space(space_id: str, request: Request) -> bool:
    """Whether the caller may change the space; never raises and audits nothing (a UI hint)."""
    if not require_authorization():
        return True
    record = CodeKBService.instance().read_status(space_id)
    if record is None:
        return False
    try:
        repo_access.can_write(current_auth_context(request), record)
    except AuthzError:
        return False
    return True


def gate_repo_read(request: Request, git_url: str) -> str | None:
    """Create path: require READ on the repo. Classifies visibility once and
    returns it for the caller to reuse. None when off."""
    if not require_authorization():
        return None
    # SSRF guard: enforce the host allowlist before the probe calls out. This gate
    # runs before start_analysis, so it's the only check in front of the probe.
    git_url = validate_git_url(git_url)
    ctx = current_auth_context(request)
    visibility = lookup_repo_visibility(git_url, ctx.sub)
    record = {
        "git_url": git_url,
        "visibility": visibility,
        "provider": get_provider(git_url),
        "repo_key": repo_key(git_url),
    }
    try:
        repo_access.can_read(ctx, record)
    except ReadDenied as e:
        raise RepoReadDenied() from e
    return visibility


def gate_permission(permission: str) -> Callable[[Request], None]:
    """Dependency for a deployment permission. Applies whether or not space
    authorization is on: deny by default holds for deployment-wide data."""
    if permission not in ALL_PERMISSIONS:
        raise ValueError(f"Unknown deployment permission: {permission!r}")

    def require_deployment_permission(request: Request) -> None:
        if not has_permission(require_current_user(request), permission):
            logger.warning(
                "permission denied", extra={"permission": permission, "path": request.url.path}
            )
            raise PermissionDenied()

    return require_deployment_permission
