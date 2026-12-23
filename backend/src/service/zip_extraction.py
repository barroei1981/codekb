"""Safe extraction of an uploaded source zip."""

from __future__ import annotations

import ntpath
import os
import posixpath
import stat
import zipfile
from pathlib import Path

from ..core.config import require_config
from ..core.link_resolver import SkippedLink, skipped_link, zip_link_decision

_MAX_LINK_TEXT_BYTES = 1024


def safe_extract_zip(
    zf: zipfile.ZipFile, dest: Path, max_extract_bytes: int
) -> list[SkippedLink]:
    """Extract a zip archive into ``dest``, rejecting members that escape it.

    A substring check for ``".."`` is not sufficient: it misses drive-letter
    and UNC prefixes, and it says nothing about link members whose *target*
    points outside the destination. This validates the resolved path of every
    member instead:

    - symbolic link members are never created; they are reported as an alias of
      a member of the archive, or as skipped
    - members of any other unix file type besides regular file and directory
      (hardlink, device, fifo, socket) are rejected
    - absolute paths, including Windows drive and UNC forms, are rejected
    - ``realpath(dest / name)`` must land on ``realpath(dest)`` or below it

    All members are validated before anything is written, so an unsafe archive
    leaves no partial extraction behind. Because link members are not extracted,
    extraction cannot introduce a symlink that would invalidate the resolved
    paths computed here.

    Returns:
        One entry per link member, its path relative to ``dest``.

    Raises:
        ValueError: if any member is unsafe, or if the archive's total
            uncompressed size exceeds ``max_extract_bytes`` (a non-positive
            value disables that check). The message is suitable for surfacing
            to the uploader.
    """
    dest.mkdir(parents=True, exist_ok=True)
    dest_root = os.path.realpath(dest)
    prefix = dest_root.rstrip(os.sep) + os.sep

    total_uncompressed = 0
    link_members: list[zipfile.ZipInfo] = []
    file_members: list[zipfile.ZipInfo] = []
    for info in zf.infolist():
        name = info.filename
        total_uncompressed += info.file_size

        # The unix mode sits in the high 16 bits of external_attr and is only
        # populated by unix-built archives. When the file-type bits are absent
        # (Windows/DOS archives) there is nothing to check, so skip the test
        # rather than reject a legitimate upload.
        mode = info.external_attr >> 16
        file_type = stat.S_IFMT(mode)
        if file_type == stat.S_IFLNK:
            link_members.append(info)
        elif file_type and file_type not in (stat.S_IFREG, stat.S_IFDIR):
            raise ValueError(f"unsupported member type in zip: {name}")
        else:
            file_members.append(info)

        # Absolute paths: posix (/etc/...), Windows drive-relative (C:foo),
        # drive-absolute (C:\foo) and UNC (\\server\share\foo). ntpath covers
        # the Windows forms without misreading a colon elsewhere in the name.
        if (
            posixpath.isabs(name)
            or ntpath.isabs(name)
            or ntpath.splitdrive(name)[0]
            or name.startswith("\\")
        ):
            raise ValueError(f"absolute path in zip: {name}")

        resolved = os.path.realpath(os.path.join(dest_root, name))
        if resolved != dest_root and not resolved.startswith(prefix):
            raise ValueError(f"path traversal in zip: {name}")

    # Reject archives whose decompressed size would exhaust the task's
    # ephemeral storage (zip bomb): the compressed size does not bound
    # expansion. A non-positive ``max_extract_bytes`` disables the check.
    if max_extract_bytes > 0 and total_uncompressed > max_extract_bytes:
        raise ValueError(
            f"zip expands to {total_uncompressed} bytes, exceeding the "
            f"{max_extract_bytes}-byte extraction limit"
        )

    skipped_links = _skipped_zip_links(zf, link_members, file_members)
    for info in file_members:
        zf.extract(info, dest)
    return skipped_links


def _skipped_zip_links(
    zf: zipfile.ZipFile,
    link_members: list[zipfile.ZipInfo],
    file_members: list[zipfile.ZipInfo],
) -> list[SkippedLink]:
    """Report each link member; only the archive's own names decide what it points at."""
    if not link_members:
        return []
    member_paths: set[str] = set()
    for info in file_members:
        parts = posixpath.normpath(info.filename).split("/")
        member_paths.update("/".join(parts[:depth]) for depth in range(1, len(parts) + 1))

    max_links = require_config("analysis.max_symlinks")
    links: dict[str, str] = {}
    oversized: set[str] = set()
    for info in link_members[:max_links]:
        name = posixpath.normpath(info.filename)
        with zf.open(info) as member:
            content = member.read(_MAX_LINK_TEXT_BYTES + 1)
        links[name] = content.decode("utf-8", errors="replace")
        if len(content) > _MAX_LINK_TEXT_BYTES:
            oversized.add(name)

    skipped = []
    for position, info in enumerate(link_members):
        name = posixpath.normpath(info.filename)
        if position >= max_links:
            skipped.append(skipped_link(name, "", "too_many_links"))
            continue
        reason = "broken"
        if name not in oversized:
            reason = zip_link_decision(name, links, frozenset(member_paths)).reason or reason
        skipped.append(skipped_link(name, links[name], reason))
    return skipped


def extract_zip_flattening_single_root(
    zip_path: Path, dest: Path, max_extract_bytes: int
) -> list[SkippedLink]:
    """Extract ``zip_path`` into ``dest`` through ``safe_extract_zip``; a lone root folder is flattened.

    Raises:
        zipfile.BadZipFile, ValueError: as ``safe_extract_zip`` and ``zipfile.ZipFile`` do.
    """
    with zipfile.ZipFile(zip_path, "r") as zf:
        skipped_links = safe_extract_zip(zf, dest, max_extract_bytes)
    # Rename to a temp name first to avoid conflicts when a child has
    # the same name as the root dir (e.g. Foo/Foo/...).
    entries = list(dest.iterdir())
    if len(entries) == 1 and entries[0].is_dir():
        single_dir = entries[0]
        tmp = single_dir.with_name(single_dir.name + "__tmp")
        single_dir.rename(tmp)
        for item in tmp.iterdir():
            item.rename(dest / item.name)
        tmp.rmdir()
        root_prefix = f"{single_dir.name}/"
        skipped_links = [
            link._replace(path=link.path.removeprefix(root_prefix)) for link in skipped_links
        ]
    return skipped_links
