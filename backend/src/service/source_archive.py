"""Extraction of a space's stored source tarball."""

from __future__ import annotations

import tarfile
from pathlib import Path


def extract_source_archive(archive_path: Path, dest: Path) -> int:
    """Extract a source tarball into ``dest`` and return the size of its files in bytes.

    The ``data`` filter refuses any member that would land outside ``dest``. The size comes from
    the archive's own member table, so the tree is not walked again.
    """
    with tarfile.open(archive_path, "r:gz") as tar:
        tar.extractall(path=dest, filter="data")
        return sum(member.size for member in tar.getmembers() if member.isreg())
