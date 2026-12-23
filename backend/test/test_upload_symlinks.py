"""An uploaded zip with link members: analysed once, reported, and archived without unsafe links."""

import os
import stat
import zipfile
from unittest.mock import MagicMock

import pytest

from src.service.source_acquisition import SourceAcquisition
from src.service.source_archive import extract_source_archive
from test import codekb_service_characterization_support as support


isolated_vector_store = pytest.fixture(autouse=True)(support.isolate_vector_store)
source_cache_cleanup = pytest.fixture(autouse=True)(
    support.discard_source_cache_entries_created_by_the_test
)
service = pytest.fixture(support.get_service)


def test_upload_with_link_members_is_analysed_and_reports_them(service, mock_s3, tmp_path):
    archive = tmp_path / "source.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("repo/app.py", "def greet():\n    return 1\n")
        for name, target in (("repo/alias.py", "app.py"), ("repo/leak.py", "/etc/passwd")):
            info = zipfile.ZipInfo(name)
            info.create_system = 3
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(info, target)
    upload = service.generate_upload_url("linked-upload")
    mock_s3.put_object(Bucket=support.BUCKET, Key=upload["s3_key"], Body=archive.read_bytes())

    service.start_upload_analysis(upload["space_id"], "linked-upload", summarize=False)
    status = support.wait_for_terminal_status(service, upload["space_id"])

    assert status["status"] == "READY"
    assert status["skipped_link_count"] == 2
    metadata = service.kb_manager.import_knowledge_base(upload["space_id"]).analysis_metadata
    assert [(link["path"], link["reason"]) for link in metadata["skipped_links"]] == [
        ("alias.py", "alias"),
        ("leak.py", "outside_root"),
    ]


def test_creation_source_archive_leaves_out_unsafe_links(tmp_path):
    source_dir = tmp_path / "clone"
    source_dir.mkdir()
    (source_dir / "app.py").write_text("x = 1\n")
    os.symlink("/etc/passwd", source_dir / "leak.py")
    os.symlink("app.py", source_dir / "alias.py")
    kb_manager = MagicMock()

    SourceAcquisition(MagicMock(), kb_manager)._upload_source_archive("space", source_dir)

    archive = tmp_path / "source.tar.gz"
    archive.write_bytes(kb_manager.s3_client.put_object.call_args.kwargs["Body"])
    extract_source_archive(archive, tmp_path / "restored")
    assert sorted(path.name for path in (tmp_path / "restored").iterdir()) == ["alias.py", "app.py"]
