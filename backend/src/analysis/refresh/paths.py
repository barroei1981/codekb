"""Component id and path conventions shared by the refresh phases."""

from __future__ import annotations

import re
from pathlib import Path

DART_SUFFIX = ".dart"

# The V2 path-hash prefix produced by path_prefix(): `stem<012345678abc>`.
# Both forms carry the identical 12-hex digest; only the separator differs,
# so rewriting `<digest>` to `_digest` yields the legacy id for the same path.
# The digest sits in the file prefix, before the first address dot, so dotted
# file stems (e.g. `network.prod<hash>`) and dotted member/overload suffixes
# (`.parseArgs#0674`) are untouched. `<>` appears nowhere else in an id.
_PATH_HASH_RE = re.compile(r"<([0-9a-f]{12})>")


def legacy_prefix_id(local_id: str) -> str:
    """Rewrite the new `stem<digest>` prefix to the legacy `stem_digest` form.

    Rewrites only the first `<{12 hex}>` occurrence (the path-hash prefix).
    Ids without that pattern — V1 ids and ids already in legacy form — are
    returned unchanged.
    """
    return _PATH_HASH_RE.sub(r"_\1", local_id, count=1)


def repo_relative_path(file_path: Path, source_cache_root: Path) -> Path:
    """Recover the repo-relative form of a component's persisted file path.

    Analysis persists component paths as absolute paths under the source cache
    root: ``<source_cache_root>/<space-dir>/<repo-relative...>``. Space refresh
    needs the repo-relative portion in two places that must agree — comparing
    prior-KB paths against repo-relative git-diff paths (``_step_merge``) and
    re-resolving them against a fresh clone (``_step_rebuild_call_graph``). Both
    call this so a change to the convention can't make the two steps disagree.

    Relative paths (freshly parsed components, or legacy KBs) are returned
    unchanged. Absolute paths outside the cache root fall back to the basename.
    """
    if not file_path.is_absolute():
        return file_path

    try:
        under_root = file_path.relative_to(source_cache_root)
    except ValueError:
        # Not under the cache root — fall back to the basename so a lookup in
        # the refresh clone root can still be attempted.
        return Path(file_path.name)

    # under_root == <space-dir>/<repo-relative...>; drop the space-dir segment.
    if len(under_root.parts) > 1:
        return Path(*under_root.parts[1:])
    return under_root
