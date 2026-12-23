"""The build-time grammar fetch, with the pack's download replaced by a local fake."""

import hashlib
import stat
import sys
from pathlib import Path
from types import ModuleType

import pytest

from src.core import grammar_fetch

BUNDLE = b"a bundle of every grammar"
BUNDLE_SHA256 = hashlib.sha256(BUNDLE).hexdigest()


def fake_pack_module(libraries: list[str]) -> ModuleType:
    """A tree_sitter_language_pack whose download writes a bundle and ``libraries``."""

    class Pack:
        def __init__(self, cache_dir: str) -> None:
            self.version_dir = Path(cache_dir) / "tree-sitter-language-pack" / "v2.0.0"

        def download(self, languages: list[str]) -> None:
            bundles = self.version_dir / "bundles"
            libs = self.version_dir / "libs"
            bundles.mkdir(parents=True)
            libs.mkdir()
            (bundles / "linux-x86_64-all.tar.zst").write_bytes(BUNDLE)
            for language in libraries:
                (libs / f"libtree_sitter_{language}.so").write_bytes(language.encode())

    module = ModuleType("tree_sitter_language_pack")
    module.PackConfig = lambda cache_dir, languages: cache_dir
    module.pack_with_config = Pack
    return module


@pytest.fixture(autouse=True)
def linux_build_host(monkeypatch):
    monkeypatch.setattr(grammar_fetch.platform, "machine", lambda: "x86_64")
    # Set here so the values the fetch writes are undone after the test.
    monkeypatch.setenv("TREE_SITTER_LANGUAGE_PACK_CACHE_DIR", "")
    monkeypatch.setenv("TREE_SITTER_LANGUAGE_PACK_MANIFEST_URL", "")


def install(monkeypatch, libraries: list[str]) -> None:
    monkeypatch.setitem(sys.modules, "tree_sitter_language_pack", fake_pack_module(libraries))


def run(dest: Path, sha256: str = BUNDLE_SHA256) -> int:
    return grammar_fetch.main(
        ["--dest", str(dest), "--languages", "cobol", "--bundle-sha256", f"linux-x86_64={sha256}"]
    )


def test_only_requested_library_copied(tmp_path, monkeypatch, capsys):
    install(monkeypatch, ["cobol", "fortran"])

    assert run(tmp_path / "grammars") == 0

    [library] = (tmp_path / "grammars").iterdir()
    assert library.name == "libtree_sitter_cobol.so"
    assert stat.S_IMODE(library.stat().st_mode) == 0o644
    assert capsys.readouterr().out == "libtree_sitter_cobol.so: 5 bytes\n"


def test_checksum_mismatch_fails(tmp_path, monkeypatch, capsys):
    install(monkeypatch, ["cobol"])

    assert run(tmp_path / "grammars", sha256="0" * 64) == 1

    assert not (tmp_path / "grammars").exists()
    assert "bundle checksum mismatch for linux-x86_64" in capsys.readouterr().err


def test_unknown_platform_exits_2(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(grammar_fetch.platform, "machine", lambda: "riscv64")

    assert run(tmp_path) == 2

    assert "no pinned grammar bundle for linux-riscv64" in capsys.readouterr().err


def test_missing_library_fails(tmp_path, monkeypatch, capsys):
    install(monkeypatch, [])

    assert run(tmp_path) == 1

    assert "libtree_sitter_cobol.so is missing from the bundle" in capsys.readouterr().err


def test_a_failing_download_fails_the_build(tmp_path, monkeypatch, capsys):
    module = fake_pack_module([])
    module.pack_with_config = lambda config: (_ for _ in ()).throw(OSError("no route to host"))
    monkeypatch.setitem(sys.modules, "tree_sitter_language_pack", module)

    assert run(tmp_path) == 1

    assert "grammar fetch failed: OSError: no route to host" in capsys.readouterr().err
