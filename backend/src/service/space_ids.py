"""Space id generation: readable slugs with a random suffix, and a collision-free picker."""

from __future__ import annotations

import re
import secrets
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

from .errors import ServiceError


def generate_space_id(git_url: str) -> str:
    """Derive a human-readable space ID from a git URL with a random suffix.

    Examples:
        https://github.com/org/my-repo.git  -> my-repo-a3f2
        git@github.com:org/My_Cool_App.git  -> my-cool-app-9b1e
    """
    # Extract repo name from URL
    parsed = urlparse(git_url)
    path = parsed.path if parsed.path else git_url
    # Handle SSH-style URLs (git@host:org/repo.git)
    if ":" in path and not path.startswith("/"):
        path = path.split(":")[-1]
    repo_name = Path(path).stem  # strips .git

    return _slugify_to_space_id(repo_name)


def generate_space_id_from_name(name: str) -> str:
    """Derive a human-readable space ID from a user-supplied name.

    Examples:
        My Cool Project  -> my-cool-project-a3f2
        payment-service  -> payment-service-9b1e
    """
    return _slugify_to_space_id(name)


def _slugify_to_space_id(raw: str) -> str:
    """Slugify a raw string into a space ID with a random suffix."""
    slug = re.sub(r"[^a-z0-9]+", "-", raw.lower()).strip("-")
    slug = slug[:54]  # leave room for dash + 8-char suffix (max 63 total)
    suffix = secrets.token_hex(4)  # 8 hex chars (32 bits)
    return f"{slug}-{suffix}"


def generate_unique_space_id(
    raw: str,
    exists: Callable[[str], bool],
    from_git_url: bool = False,
    max_attempts: int = 5,
) -> str:
    """Generate a space ID that doesn't collide with an existing space.

    Retries with a fresh random suffix up to max_attempts times.
    """
    id_fn = generate_space_id if from_git_url else generate_space_id_from_name
    for _ in range(max_attempts):
        candidate = id_fn(raw)
        if not exists(candidate):
            return candidate
    raise ServiceError(
        f"Could not generate a unique space ID for '{raw}' after {max_attempts} attempts"
    )
