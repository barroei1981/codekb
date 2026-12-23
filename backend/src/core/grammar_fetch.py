"""Build-time fetch of grammar libraries from tree-sitter-language-pack, checked against a pin.

The image build runs this file on its own, so it imports nothing from the package. The service
never imports it: a running container does not download.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import platform
import shutil
import sys
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path

PLATFORMS = ("linux-x86_64", "linux-aarch64")
_LIBRARY_MODE = 0o644
_EXIT_FAILED = 1
_EXIT_UNKNOWN_PLATFORM = 2


class UnknownPlatformError(ValueError):
    """The build host is not one the grammar bundle is pinned for."""


class GrammarFetchError(RuntimeError):
    """The grammar could not be fetched and verified."""


def _build_platform() -> str:
    name = f"linux-{platform.machine()}"
    if name not in PLATFORMS:
        raise UnknownPlatformError(f"no pinned grammar bundle for {name}")
    return name


def _verify_bundle(cache_dir: Path, build_platform: str, expected_sha256: str | None) -> None:
    bundles = list(cache_dir.rglob(f"bundles/{build_platform}-*.tar.zst"))
    if len(bundles) != 1:
        raise GrammarFetchError(f"expected one bundle for {build_platform}, found {len(bundles)}")
    with bundles[0].open("rb") as bundle:
        actual_sha256 = hashlib.file_digest(bundle, "sha256").hexdigest()
    if actual_sha256 != expected_sha256:
        raise GrammarFetchError(f"bundle checksum mismatch for {build_platform}")


def _copy_library(cache_dir: Path, language: str, dest: Path) -> Path:
    library_name = f"libtree_sitter_{language}.so"
    found = next(cache_dir.rglob(f"libs/{library_name}"), None)
    if found is None:
        raise GrammarFetchError(f"grammar library {library_name} is missing from the bundle")
    copied = dest / library_name
    shutil.copyfile(found, copied)
    copied.chmod(_LIBRARY_MODE)
    return copied


def fetch(
    languages: Sequence[str],
    dest: Path,
    bundle_sha256: Mapping[str, str],
    manifest_url: str | None,
) -> list[Path]:
    """Download the platform bundle, verify it and copy the libraries of ``languages`` to ``dest``.

    Raises:
        UnknownPlatformError: no bundle is pinned for this machine.
        GrammarFetchError: the bundle does not match its pin or lacks a library.
    """
    build_platform = _build_platform()
    with tempfile.TemporaryDirectory() as scratch:
        cache_dir = Path(scratch)
        os.environ["TREE_SITTER_LANGUAGE_PACK_CACHE_DIR"] = scratch
        if manifest_url:
            os.environ["TREE_SITTER_LANGUAGE_PACK_MANIFEST_URL"] = manifest_url

        from tree_sitter_language_pack import PackConfig, pack_with_config

        pack = pack_with_config(PackConfig(cache_dir=scratch, languages=list(languages)))
        pack.download(list(languages))
        _verify_bundle(cache_dir, build_platform, bundle_sha256.get(build_platform))
        dest.mkdir(parents=True, exist_ok=True)
        return [_copy_library(cache_dir, language, dest) for language in languages]


def main(argv: list[str] | None = None) -> int:
    """Run the fetch; 0 on success, 2 on an unknown platform, 1 on any other failure."""
    parser = argparse.ArgumentParser(description="Fetch and verify tree-sitter grammar libraries.")
    parser.add_argument("--dest", type=Path, required=True)
    parser.add_argument("--languages", nargs="+", required=True)
    parser.add_argument(
        "--bundle-sha256", action="append", required=True, metavar="PLATFORM=SHA256"
    )
    parser.add_argument("--manifest-url")
    arguments = parser.parse_args(argv)
    try:
        pins = dict(pin.split("=", 1) for pin in arguments.bundle_sha256)
        libraries = fetch(arguments.languages, arguments.dest, pins, arguments.manifest_url)
    except UnknownPlatformError as error:
        print(f"grammar fetch failed: {error}", file=sys.stderr)
        return _EXIT_UNKNOWN_PLATFORM
    except Exception as error:
        # The build must fail on anything, never ship an image without the grammar silently.
        print(f"grammar fetch failed: {type(error).__name__}: {error}", file=sys.stderr)
        return _EXIT_FAILED
    for library in libraries:
        print(f"{library.name}: {library.stat().st_size} bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
