"""What a Git provider's push webhook says, and whether it was signed with the space's secret.

Header names are lower case, as the web framework presents them.
"""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

_BRANCH_REF_PREFIX = "refs/heads/"


@dataclass(frozen=True)
class PushEvent:
    is_push: bool
    branches: tuple[str, ...]
    default_branch: str | None


def _is_null_commit(commit_id: Any) -> bool:
    """A branch deletion is reported as a push to the all-zero commit id."""
    return isinstance(commit_id, str) and bool(commit_id) and set(commit_id) == {"0"}


def _hmac_signature(secret: str, raw_body: bytes) -> bytes:
    return b"sha256=" + hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest().encode()


def verify_signature(
    provider: str, headers: Mapping[str, str], raw_body: bytes, secret: str
) -> bool:
    """True when the request carries ``secret`` as the provider defines it; compared in constant time."""
    if provider == "gitlab":
        presented = headers.get("x-gitlab-token")
        return presented is not None and hmac.compare_digest(presented.encode(), secret.encode())
    header = {"github": "x-hub-signature-256", "bitbucket": "x-hub-signature"}.get(provider)
    presented = headers.get(header) if header else None
    return presented is not None and hmac.compare_digest(
        presented.encode(), _hmac_signature(secret, raw_body)
    )


def _dig(payload: Any, *path: str) -> Any:
    for key in path:
        if not isinstance(payload, dict):
            return None
        payload = payload.get(key)
    return payload


def _branch_of_ref(ref: Any) -> tuple[str, ...]:
    if isinstance(ref, str) and ref.startswith(_BRANCH_REF_PREFIX):
        return (ref.removeprefix(_BRANCH_REF_PREFIX),)
    return ()


def _bitbucket_branches(payload: dict[str, Any]) -> tuple[str, ...]:
    changes = _dig(payload, "push", "changes")
    names = [
        _dig(change, "new", "name")
        for change in (changes if isinstance(changes, list) else [])
        if _dig(change, "new", "type") == "branch"
    ]
    return tuple(name for name in names if isinstance(name, str))


def parse_push(provider: str, headers: Mapping[str, str], payload: dict[str, Any]) -> PushEvent:
    """The branches a push updated. Not a push, a tag push and a branch deletion update none."""
    if provider == "github":
        is_push = headers.get("x-github-event") == "push"
        branches = () if payload.get("deleted") else _branch_of_ref(payload.get("ref"))
        default_branch = _dig(payload, "repository", "default_branch")
    elif provider == "gitlab":
        is_push = headers.get("x-gitlab-event") == "Push Hook"
        branches = (
            () if _is_null_commit(payload.get("after")) else _branch_of_ref(payload.get("ref"))
        )
        default_branch = _dig(payload, "project", "default_branch")
    else:
        is_push = headers.get("x-event-key") == "repo:push"
        branches = _bitbucket_branches(payload)
        default_branch = _dig(payload, "repository", "mainbranch", "name")
    return PushEvent(
        is_push,
        branches if is_push else (),
        default_branch if isinstance(default_branch, str) else None,
    )
