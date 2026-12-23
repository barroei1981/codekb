"""Symbolic links in a scanned tree: followed once inside the root, skipped and reported otherwise."""

import builtins
import io
import os
import tarfile
from pathlib import Path
from unittest.mock import patch

import pytest

from src.analysis.code_analyzer import CodeAnalyzer
from src.catalog.component_catalog import ComponentCatalog
from src.analysis.repo_business_context_extractor import RepoBusinessContextExtractor
from src.core.file_utils import FileScanner
from src.core.link_resolver import LinkResolver, is_unsafe_link_member, skip_metadata
from src.service.source_archive import extract_source_archive

_SOURCE = "def greet():\n    return 1\n"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    source_root = tmp_path / "repo"
    (source_root / "app").mkdir(parents=True)
    (source_root / "app" / "main.py").write_text(_SOURCE)
    return source_root


@pytest.fixture
def outside_file(tmp_path: Path) -> Path:
    secret = tmp_path / "secret.py"
    secret.write_text("def secret():\n    return 'do not read'\n")
    return secret


def _scan(source_root: Path, patterns: list[str] | None = None) -> tuple[set[str], dict[str, str]]:
    scanner = FileScanner(exclude_patterns=patterns or [])
    scanner.set_available_languages({"python"})
    files = {p.relative_to(source_root).as_posix() for p in scanner.scan_directory(source_root)}
    return files, {link.path: link.reason for link in scanner.skipped_links}


def test_link_outside_root_skipped_and_not_opened(root, outside_file):
    os.symlink(os.path.relpath(outside_file, root / "app"), root / "app" / "leak.py")
    opened: list[str] = []
    real_open = io.open

    def recording_open(file, *args, **kwargs):
        opened.append(os.path.realpath(file) if not isinstance(file, int) else "")
        return real_open(file, *args, **kwargs)

    with patch.object(builtins, "open", recording_open), patch.object(io, "open", recording_open):
        knowledge_base = CodeAnalyzer(ComponentCatalog(), exclude_patterns=[]).analyze_directory(
            root, "space"
        )

    assert os.path.realpath(root / "app" / "main.py") in opened
    assert os.path.realpath(outside_file) not in opened
    [component] = knowledge_base.components
    assert component.name.endswith(".greet")
    assert knowledge_base.analysis_metadata["skipped_link_count"] == 1
    assert knowledge_base.analysis_metadata["skipped_links"][0]["reason"] == "outside_root"
    assert knowledge_base.analysis_metadata["skipped_links"][0]["path"] == "app/leak.py"


def test_absolute_link_skipped(root, outside_file):
    os.symlink(outside_file, root / "leak.py")
    files, links = _scan(root)
    assert files == {"app/main.py"}
    assert links == {"leak.py": "outside_root"}


def test_loop_reported(root):
    os.symlink("b.py", root / "a.py")
    os.symlink("a.py", root / "b.py")
    os.symlink("..", root / "app" / "up")
    files, links = _scan(root)
    assert files == {"app/main.py"}
    assert links == {"a.py": "loop", "b.py": "loop", "app/up": "loop"}


def test_broken_link_reported(root):
    os.symlink("missing.py", root / "gone.py")
    assert _scan(root)[1] == {"gone.py": "broken"}


def test_inside_link_analysed_once(root):
    plain = CodeAnalyzer(ComponentCatalog(), exclude_patterns=[]).analyze_directory(root, "space")
    os.symlink("app/main.py", root / "alias.py")
    os.symlink("app", root / "package")
    linked = CodeAnalyzer(ComponentCatalog(), exclude_patterns=[]).analyze_directory(root, "space")

    assert [c.id for c in linked.components] == [c.id for c in plain.components]
    assert {
        (link["path"], link["reason"]) for link in linked.analysis_metadata["skipped_links"]
    } == {("alias.py", "alias"), ("package", "alias")}


def test_link_to_excluded_target_skipped(root):
    (root / "vendor").mkdir()
    (root / "vendor" / "lib.py").write_text(_SOURCE)
    os.symlink("vendor/lib.py", root / "lib.py")
    os.symlink("vendor", root / "third_party")
    files, links = _scan(root, ["vendor/"])
    assert files == {"app/main.py"}
    assert links == {"lib.py": "target_excluded", "third_party": "target_excluded"}


def test_excluded_link_is_not_reported(root, outside_file):
    os.symlink(outside_file, root / "leak.py")
    assert _scan(root, ["leak.py"])[1] == {}


def test_link_limit(root):
    for index in range(3):
        os.symlink("app/main.py", root / f"alias{index}.py")
    resolver = LinkResolver(root, max_links=2)
    decisions = [
        resolver.decide(root / f"alias{index}.py", will_walk=lambda rel: True)
        for index in range(3)
    ]
    assert [decision.reason for decision in decisions] == ["alias", "alias", "too_many_links"]


def test_reported_links_are_capped_but_all_counted(root):
    for index in range(1001):
        os.symlink("missing", root / f"gone{index}")
    scanner = FileScanner(exclude_patterns=[])
    scanner.scan_directory(root)
    metadata = skip_metadata(scanner)
    assert len(metadata["skipped_links"]) == 1000
    assert metadata["skipped_link_count"] == 1001


def test_repository_docs_do_not_follow_links_out(root, tmp_path):
    (tmp_path / "private.md").write_text("private words")
    os.symlink(tmp_path / "private.md", root / "README.md")
    (root / "app" / "README.md").write_text("public words")
    extractor = object.__new__(RepoBusinessContextExtractor)
    extractor._max_doc_chars = 1000
    docs = extractor._read_repo_docs(root)
    assert "public words" in docs
    assert "private words" not in docs


def test_source_archive_of_a_tree_with_outside_links_extracts(root, outside_file, tmp_path):
    os.symlink(outside_file, root / "absolute.py")
    os.symlink("../secret.py", root / "escape.py")
    os.symlink("app/main.py", root / "alias.py")
    archive = tmp_path / "source.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(
            root,
            arcname=".",
            filter=lambda member: None if is_unsafe_link_member(root, member) else member,
        )

    extract_source_archive(archive, tmp_path / "restored")

    restored = {path.name for path in (tmp_path / "restored").iterdir()}
    assert restored == {"app", "alias.py"}
