"""Safe extraction of an uploaded source zip."""

from __future__ import annotations

import ntpath
import os
import posixpath
import stat
import zipfile
from pathlib import Path


def safe_extract_zip(zf: zipfile.ZipFile, dest: Path, max_extract_bytes: int) -> None:
    """Extract a zip archive into ``dest``, rejecting members that escape it.

    A substring check for ``".."`` is not sufficient: it misses drive-letter
    and UNC prefixes, and it says nothing about link members whose *target*
    points outside the destination. This validates the resolved path of every
    member instead:

    - members whose unix file type is anything other than a regular file or a
      directory (symlink, hardlink, device, fifo, socket) are rejected
    - absolute paths, including Windows drive and UNC forms, are rejected
    - ``realpath(dest / name)`` must land on ``realpath(dest)`` or below it

    All members are validated before anything is written, so an unsafe archive
    leaves no partial extraction behind. Because link members are rejected,
    extraction cannot introduce a symlink that would invalidate the resolved
    paths computed here.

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
    for info in zf.infolist():
        name = info.filename
        total_uncompressed += info.file_size

        # The unix mode sits in the high 16 bits of external_attr and is only
        # populated by unix-built archives. When the file-type bits are absent
        # (Windows/DOS archives) there is nothing to check, so skip the test
        # rather than reject a legitimate upload.
        mode = info.external_attr >> 16
        file_type = stat.S_IFMT(mode)
        if file_type and file_type not in (stat.S_IFREG, stat.S_IFDIR):
            raise ValueError(f"unsupported member type in zip: {name}")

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

    zf.extractall(dest)


def extract_zip_flattening_single_root(zip_path: Path, dest: Path, max_extract_bytes: int) -> None:
    """Extract ``zip_path`` into ``dest`` through ``safe_extract_zip``; a lone root folder is flattened.

    Raises:
        zipfile.BadZipFile, ValueError: as ``safe_extract_zip`` and ``zipfile.ZipFile`` do.
    """
    with zipfile.ZipFile(zip_path, "r") as zf:
        safe_extract_zip(zf, dest, max_extract_bytes)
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
