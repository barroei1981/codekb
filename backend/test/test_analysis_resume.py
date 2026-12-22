"""First-analysis resume (LLD-62): what an uninterrupted analysis leaves behind, and how an interrupted one continues."""

import io
import tarfile
from pathlib import Path
from typing import Any

import pytest

from src.service.codekb_service import CodeKBService
from src.service.source_archive import extract_source_archive
from test import codekb_service_characterization_support as support
from test.codekb_service_characterization_support import (
    BUCKET,
    GIT_URL,
    assert_case,
    commit_placeholders,
    wait_for_terminal_status,
)

isolated_vector_store = pytest.fixture(autouse=True)(support.isolate_vector_store)
source_cache_cleanup = pytest.fixture(autouse=True)(
    support.discard_source_cache_entries_created_by_the_test
)
describing_bedrock = pytest.fixture(autouse=True)(support.describe_components_with_fake_bedrock)
service = pytest.fixture(support.get_service)
git_remote = pytest.fixture(support.serve_git_url_from_local_repository)


def list_space_keys(service: CodeKBService, space_id: str) -> list[str]:
    pages = service.kb_manager.s3_client.get_paginator("list_objects_v2").paginate(
        Bucket=BUCKET, Prefix=f"spaces/{space_id}/"
    )
    return sorted(entry["Key"] for page in pages for entry in page.get("Contents", []))


def describe_vectors(vectors_store: dict[str, Any], space_id: str) -> dict[str, str]:
    return {
        key: entry["metadata"].get("description", "")
        for key, entry in sorted(vectors_store.items())
        if key.startswith(f"{space_id}::")
    }


def test_uninterrupted_analysis_object_set_unchanged(service, git_remote, isolated_vector_store):
    started = service.start_analysis(GIT_URL, branch="main", visibility="public", summarize=True)
    space_id = started["space_id"]
    final_status = wait_for_terminal_status(service, space_id)

    assert final_status["status"] == "READY", final_status
    assert_case(
        "analysis_resume_uninterrupted",
        "CodeKBService.start_analysis(summarize=True)+get_analysis_status",
        {
            "final_status": final_status,
            "space_keys": list_space_keys(service, space_id),
            "vectors": describe_vectors(isolated_vector_store, space_id),
        },
        {space_id: "<space-id>", **commit_placeholders(git_remote)},
    )


def write_tarball(path: Path, members: dict[str, bytes]) -> None:
    with tarfile.open(path, "w:gz") as archive:
        for name, content in members.items():
            member = tarfile.TarInfo(name)
            member.size = len(content)
            archive.addfile(member, io.BytesIO(content))


class TestExtractSourceArchive:
    def test_extracts_the_tree_and_returns_the_size_of_its_files(self, tmp_path):
        archive = tmp_path / "source.tar.gz"
        write_tarball(archive, {"src/main.py": b"print(1)\n", "README.md": b"hello"})
        destination = tmp_path / "tree"
        destination.mkdir()

        extracted_bytes = extract_source_archive(archive, destination)

        assert extracted_bytes == len(b"print(1)\n") + len(b"hello")
        assert (destination / "src" / "main.py").read_bytes() == b"print(1)\n"

    def test_refuses_a_member_that_escapes_the_destination(self, tmp_path):
        archive = tmp_path / "source.tar.gz"
        write_tarball(archive, {"../escaped.txt": b"outside"})
        destination = tmp_path / "tree"
        destination.mkdir()

        with pytest.raises(tarfile.FilterError):
            extract_source_archive(archive, destination)

        assert not (tmp_path / "escaped.txt").exists()
