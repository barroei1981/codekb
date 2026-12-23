"""Decides what happens to every symbolic link in a source tree or a source zip.

Nothing outside the source root is ever opened. A link whose target is analysed at its own
path is an alias; every other link is skipped and reported.
"""

from __future__ import annotations

import errno
import ntpath
import os
import posixpath
import tarfile
from pathlib import Path
from typing import Any, Callable, Literal, Mapping, NamedTuple

from .logging_utils import get_logger

logger = get_logger(__name__)

MAX_REPORTED_LINKS = 1000
_MAX_TARGET_CHARS = 256
# The kernel's own limit on links followed in one path lookup.
_MAX_LINK_HOPS = 40


class LinkDecision(NamedTuple):
    """What to do with one path: analyse it, treat it as an alias, or skip it."""

    action: Literal["regular", "alias", "skip"]
    real_path: Path | None
    reason: str | None


class SkippedLink(NamedTuple):
    """One link that was not analysed at its own path; ``target`` is the link text."""

    path: str
    target: str
    reason: str


def skipped_link(path: str, link_text: str, reason: str) -> SkippedLink:
    """A report entry that is safe to serialise, whatever bytes the names hold."""

    def printable(text: str) -> str:
        return text.encode("utf-8", "replace").decode("utf-8")

    return SkippedLink(printable(path), printable(link_text[:_MAX_TARGET_CHARS]), reason)


class LinkResolver:
    """Resolves the links of one scan of ``root`` and remembers what it did not analyse."""

    def __init__(self, root: Path, *, max_links: int = 10_000) -> None:
        self._root = root
        self._real_root = Path(os.path.realpath(root))
        self._max_links = max_links
        self._links_seen = 0
        self._skipped: list[SkippedLink] = []

    @property
    def skipped(self) -> list[SkippedLink]:
        return list(self._skipped)

    def decide(self, path: Path, *, will_walk: Callable[[str], bool]) -> LinkDecision:
        """Classify ``path``; ``will_walk`` tells whether a target inside the root is analysed."""
        if not os.path.islink(path):
            return LinkDecision("regular", Path(os.path.realpath(path)), None)
        self._links_seen += 1
        if self._links_seen > self._max_links:
            return self._record(path, "skip", None, "too_many_links")
        try:
            real_path = Path(os.path.realpath(path, strict=True))
        except OSError as error:
            return self._record(
                path, "skip", None, "loop" if error.errno == errno.ELOOP else "broken"
            )
        except RuntimeError:
            return self._record(path, "skip", None, "loop")
        if not self._is_under_root(real_path):
            return self._record(path, "skip", None, "outside_root")
        parent = Path(os.path.realpath(path.parent))
        if real_path == parent or real_path in parent.parents:
            return self._record(path, "skip", None, "loop")
        if not will_walk(real_path.relative_to(self._real_root).as_posix()):
            return self._record(path, "skip", real_path, "target_excluded")
        return self._record(path, "alias", real_path, "alias")

    def is_regular_inside_root(self, path: Path) -> bool:
        """True when ``path`` is no link itself and does not lead outside the root."""
        return not os.path.islink(path) and self.is_inside_root(path)

    def is_inside_root(self, path: Path) -> bool:
        return self._is_under_root(Path(os.path.realpath(path)))

    def log_summary(self) -> None:
        if not self._skipped:
            return
        aliases = sum(1 for link in self._skipped if link.reason == "alias")
        logger.info("links resolved: aliases=%d skipped=%d", aliases, len(self._skipped) - aliases)

    def _is_under_root(self, real_path: Path) -> bool:
        return real_path == self._real_root or self._real_root in real_path.parents

    def _record(
        self,
        path: Path,
        action: Literal["alias", "skip"],
        real_path: Path | None,
        reason: str,
    ) -> LinkDecision:
        entry = skipped_link(path.relative_to(self._root).as_posix(), os.readlink(path), reason)
        self._skipped.append(entry)
        logger.debug("link %s: path=%s target=%s", reason, entry.path, entry.target)
        return LinkDecision(action, real_path, reason)


def zip_link_decision(
    member_name: str, links: Mapping[str, str], member_paths: frozenset[str]
) -> LinkDecision:
    """Follow a zip link member through the archive's own names; nothing is read from disk.

    Args:
        member_name: Normalised name of the link member.
        links: Normalised name to link text of every link member.
        member_paths: Every other member and each of its parent directories.
    """

    def skip(reason: str) -> LinkDecision:
        return LinkDecision("skip", None, reason)

    resolved = member_name.split("/")[:-1]
    pending: list[str] = []
    link_text: str | None = links[member_name]
    hops = 0
    while link_text is not None or pending:
        if link_text is not None:
            if posixpath.isabs(link_text) or ntpath.isabs(link_text) or ntpath.splitdrive(link_text)[0]:
                return skip("outside_root")
            pending[:0] = link_text.split("/")
            link_text = None
            continue
        part = pending.pop(0)
        if part in ("", "."):
            continue
        if part == "..":
            if not resolved:
                return skip("outside_root")
            resolved.pop()
            continue
        resolved.append(part)
        candidate = "/".join(resolved)
        if candidate in links:
            hops += 1
            if candidate == member_name or hops > _MAX_LINK_HOPS:
                return skip("loop")
            link_text = links[candidate]
            resolved.pop()
    target = "/".join(resolved)
    if not target or member_name.startswith(f"{target}/"):
        return skip("loop")
    if target not in member_paths:
        return skip("broken")
    return LinkDecision("alias", Path(target), "alias")


def is_unsafe_link_member(source_root: Path, member: tarfile.TarInfo) -> bool:
    """True for a link the source archive must not hold: extracting it would refuse the archive."""
    return member.issym() and (
        os.path.isabs(member.linkname)
        or not LinkResolver(source_root).is_inside_root(source_root / member.name)
    )


def skip_metadata(scanner: Any) -> dict[str, Any]:
    """The knowledge base metadata that records what a scan left out."""
    skipped_files = dict(getattr(scanner, "skipped_files", {}) or {})
    links = list(getattr(scanner, "skipped_links", []) or [])
    return {
        "skipped_files": skipped_files,
        "skipped_file_count": sum(skipped_files.values()),
        "skipped_links": [link._asdict() for link in links[:MAX_REPORTED_LINKS]],
        "skipped_link_count": len(links),
    }
