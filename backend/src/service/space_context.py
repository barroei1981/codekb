"""Space context: the per-space cache of loaded knowledge bases, and the front door to a space's source tree."""

from __future__ import annotations

import time
from pathlib import Path
from typing import TYPE_CHECKING

from ..analysis.orchestrator import AnalysisContext
from ..core.logging_utils import get_logger
from .errors import SpaceNotFoundError
from .source_provider import WORK_DIR_REFRESH

if TYPE_CHECKING:
    from .codekb_service import CodeKBService

logger = get_logger(__name__)


class SpaceContext:
    """Caches loaded space contexts per space and hands out a space's source files."""

    def __init__(self, facade: "CodeKBService") -> None:
        self._facade = facade

    def _ensure_context_cached(self, space_id: str) -> None:
        """Load a space's context into memory if missing, so reading its source
        also keeps its KB + call graph resident.

        Best-effort — any error is swallowed so warming never fails the read (no KB
        yet, or an S3 hiccup). A real context load elsewhere still raises.
        """
        try:
            self._facade._load_context(space_id)
        except SpaceNotFoundError:
            pass
        except Exception as e:
            logger.debug(f"Could not warm context for '{space_id}': {e}")

    def _load_context(self, space_id: str) -> AnalysisContext:
        """Load space context (KB + catalog + flow analyzer), cached per space."""
        # Drop the cached context if the KB changed in S3 (TTL-gated).
        self._reconcile_version(space_id)
        with self._facade._context_cache_lock:
            cached = self._facade._context_cache.get(space_id)
            if cached is not None:
                self._facade._context_cache.move_to_end(space_id)  # now most recently used
                return cached

        # Loaded outside the lock on purpose: load_space reads S3 and can take
        # seconds. Holding the lock across it would make one slow space block cache
        # lookups for every other space.
        try:
            ctx = self._facade.orchestrator.load_space(space_id)
        except FileNotFoundError:
            raise SpaceNotFoundError(space_id)
        if ctx is None:
            raise SpaceNotFoundError(space_id)

        # Tag with the version it was built from (the provider compares it to the
        # on-disk tree to decide re-hydration).
        ctx.etag = self._read_kb_etag(space_id)
        ctx.checked_at = time.monotonic()

        with self._facade._context_cache_lock:
            # The lock was released during the load, so another thread may have
            # cached this same space meanwhile. Prefer the entry already there, so
            # callers share one object instead of accumulating duplicate copies.
            existing = self._facade._context_cache.get(space_id)
            if existing is not None:
                self._facade._context_cache.move_to_end(space_id)
                return existing
            self._facade._context_cache[space_id] = ctx

            while len(self._facade._context_cache) > self._facade._max_cached_spaces:
                evicted_id, _ = self._facade._context_cache.popitem(last=False)
                logger.debug(
                    f"Evicted coldest space context '{evicted_id}' "
                    f"(cache at limit {self._facade._max_cached_spaces})"
                )
        return ctx

    def _reconcile_version(self, space_id: str) -> None:
        """Drop the cached context if knowledge_base.json changed in S3.

        One HEAD per space per TTL. Never raises.
        """
        if self._facade._refresh_check_ttl_s <= 0:
            return
        now = time.monotonic()
        with self._facade._context_cache_lock:
            ctx = self._facade._context_cache.get(space_id)
            if ctx is None:
                return  # nothing cached → the load sets the baseline
            if (now - ctx.checked_at) < self._facade._refresh_check_ttl_s:
                return  # within TTL
            recorded = ctx.etag

        latest = self._read_kb_etag(space_id)  # HEAD outside the lock
        with self._facade._context_cache_lock:
            ctx = self._facade._context_cache.get(space_id)
            if ctx is None or latest is None:
                return  # gone, or HEAD failed (rare) → retry next call
            if recorded is not None and recorded != latest:
                logger.info(f"Space '{space_id}' knowledge base changed; dropping context")
                # Pop inline, not invalidate_context: we already hold the (non-reentrant) lock.
                self._facade._context_cache.pop(space_id, None)
            else:
                ctx.etag = latest
                ctx.checked_at = now

    def _read_kb_etag(self, space_id: str) -> str | None:
        """Current S3 ETag of a space's knowledge_base.json, via HEAD. None on a miss."""
        try:
            bucket = self._facade.kb_manager._get_s3_bucket()
            key = self._facade.kb_manager._get_s3_key(space_id)
            resp = self._facade.kb_manager.s3_client.head_object(Bucket=bucket, Key=key)
            etag = resp.get("ETag")
            return etag if isinstance(etag, str) else None
        except Exception as e:
            logger.debug(f"Could not read knowledge base ETag for '{space_id}': {e}")
            return None

    def _get_current_etag(self, space_id: str) -> str | None:
        """The ETag of the cached context, for the provider's disk-staleness check."""
        with self._facade._context_cache_lock:
            ctx = self._facade._context_cache.get(space_id)
            return ctx.etag if ctx else None

    def invalidate_context(self, space_id: str) -> None:
        """Remove a space from the context cache."""
        with self._facade._context_cache_lock:
            self._facade._context_cache.pop(space_id, None)

    def _source_s3_key(self, space_id: str) -> str:
        """S3 key for the archived source tarball."""
        return self._facade.source_provider.source_s3_key(space_id)

    def read_source(self, space_id: str, rel_path: str) -> str:
        """Read one file from a space's source.

        Front door: warms the context cache, then reads via the provider (hydrates
        from S3 on a miss, retries once if the tree is evicted mid-read).

        Args:
            space_id: Space to read from.
            rel_path: Path relative to the source root.

        Returns:
            File contents, with undecodable bytes replaced.

        Raises:
            ValueError: If rel_path escapes the source root.
            FileNotFoundError: If the file does not exist in the repository.
            SourceNotAvailableError: If the archive cannot be fetched from S3.
        """
        self._ensure_context_cached(space_id)
        return self._facade.source_provider.read_text(space_id, rel_path)

    def list_source(self, space_id: str, rel_path: str = "") -> list[tuple[str, bool]]:
        """List the visible children of a directory in a space's source.

        Front door: warms the context cache, then lists via the provider. See
        ``read_source`` for details.

        Args:
            space_id: Space to list from.
            rel_path: Directory relative to the source root. Empty for the root.

        Returns:
            ``(path relative to the source root, is a directory)`` pairs, sorted by
            name.

        Raises:
            ValueError: If rel_path escapes the source root.
            NotADirectoryError: If the path is not a directory in the repository.
            SourceNotAvailableError: If the archive cannot be fetched from S3.
        """
        self._ensure_context_cached(space_id)
        return self._facade.source_provider.list_dir(space_id, rel_path)

    def ensure_source_local(self, space_id: str) -> Path:
        """Ensure a space's source is local and return its root.

        Front door for callers that need the root path to walk themselves: warms
        the context cache, then hydrates from S3 on a miss.

        Prefer ``read_source`` / ``list_source`` for a single file or a listing —
        they retry once if the tree is evicted mid-read, which a bare path can't.

        Args:
            space_id: Space whose source is needed.

        Returns:
            Path to the extracted source root.

        Raises:
            SourceNotAvailableError: If the archive cannot be fetched from S3.
        """
        self._ensure_context_cached(space_id)
        return self._facade.source_provider.source_root(space_id)

    def source_subdir(self, space_id: str, rel_path: str = "") -> Path:
        """Safe absolute path to a subdirectory of a space's source.

        Front door for callers that walk a subtree themselves: warms the context
        cache, hydrates on a miss, and rejects a rel_path that escapes the root.

        Args:
            space_id: Space whose source is needed.
            rel_path: Directory relative to the source root. Empty for the root.

        Returns:
            The resolved absolute path (which may or may not exist yet).

        Raises:
            ValueError: If rel_path escapes the source root.
            SourceNotAvailableError: If the archive cannot be fetched from S3.
        """
        root = self._facade.ensure_source_local(space_id)
        return self._facade.source_provider.resolve_within(root, rel_path)

    def vector_file_path(self, space_id: str, file_path: Path) -> str:
        """The path creation stores. Refresh summarizes from its clone, which is deleted after."""
        clone_dir = self._facade.source_provider.work_path(space_id, WORK_DIR_REFRESH)
        try:
            relative = Path(file_path).relative_to(clone_dir)
        except ValueError:
            return str(file_path)
        return str(self._facade.source_provider.cache_path(space_id) / relative)
