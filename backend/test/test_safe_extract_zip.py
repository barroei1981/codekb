"""Tests for safe_extract_zip and the upload-size cap it derives from.

safe_extract_zip takes an explicit ``max_extract_bytes`` limit. The zip-bomb
guard rejects an archive whose declared uncompressed total exceeds that limit
before any bytes are written, so a rejected archive leaves no partial
extraction behind. The limit itself is derived by the service from the
configured compressed-upload cap (fail-closed if unconfigured).
"""

import stat
import zipfile
from unittest.mock import patch

import pytest

from src.service.codekb_service import CodeKBService, safe_extract_zip
from src.service.upload_intake import UploadIntake
from src.service.zip_extraction import extract_zip_flattening_single_root

_10_MIB = 10 * 1024 * 1024


def _make_zip(path, entries):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries:
            zf.writestr(name, data)
    return path


class TestSafeExtractZip:
    def test_extracts_normal_archive(self, tmp_path):
        src = _make_zip(tmp_path / "ok.zip", [("a.txt", b"hello"), ("dir/b.txt", b"world")])
        dest = tmp_path / "out"
        with zipfile.ZipFile(src) as zf:
            safe_extract_zip(zf, dest, _10_MIB)
        assert (dest / "a.txt").read_bytes() == b"hello"
        assert (dest / "dir" / "b.txt").read_bytes() == b"world"

    def test_rejects_path_traversal(self, tmp_path):
        src = _make_zip(tmp_path / "evil.zip", [("../escape.txt", b"x")])
        dest = tmp_path / "out"
        with zipfile.ZipFile(src) as zf:
            with pytest.raises(ValueError, match="path traversal|absolute path"):
                safe_extract_zip(zf, dest, _10_MIB)

    def test_rejects_zip_bomb_over_size_cap(self, tmp_path):
        # 2 MiB uncompressed but highly compressible: tiny on disk, large expanded.
        src = _make_zip(tmp_path / "bomb.zip", [("big.bin", b"\0" * (2 * 1024 * 1024))])
        dest = tmp_path / "out"
        with zipfile.ZipFile(src) as zf:
            with pytest.raises(ValueError, match="exceeding the .* extraction limit"):
                safe_extract_zip(zf, dest, 1 * 1024 * 1024)  # 1 MiB cap
        # No partial extraction: dest may exist (mkdir) but must be empty.
        assert not dest.exists() or not any(dest.iterdir())

    def test_allows_archive_within_cap(self, tmp_path):
        src = _make_zip(tmp_path / "ok.zip", [("small.bin", b"\0" * 1024)])
        dest = tmp_path / "out"
        with zipfile.ZipFile(src) as zf:
            safe_extract_zip(zf, dest, 1 * 1024 * 1024)
        assert (dest / "small.bin").stat().st_size == 1024

    def test_non_positive_cap_disables_check(self, tmp_path):
        src = _make_zip(tmp_path / "big.zip", [("big.bin", b"\0" * (2 * 1024 * 1024))])
        dest = tmp_path / "out"
        with zipfile.ZipFile(src) as zf:
            safe_extract_zip(zf, dest, 0)  # 0 disables the size check
        assert (dest / "big.bin").stat().st_size == 2 * 1024 * 1024


class TestMaxUploadBytes:
    def test_reads_configured_cap(self):
        codekb_service = object.__new__(CodeKBService)
        codekb_service.upload_intake = UploadIntake(codekb_service, None)
        with patch("src.service.upload_intake.get_config", return_value=500):
            assert codekb_service._max_upload_bytes() == 500 * 1024 * 1024

    def test_fails_closed_when_unconfigured(self):
        codekb_service = object.__new__(CodeKBService)
        codekb_service.upload_intake = UploadIntake(codekb_service, None)
        with patch("src.service.upload_intake.get_config", return_value=None):
            with pytest.raises(RuntimeError, match="max_upload_size_mb is not configured"):
                codekb_service._max_upload_bytes()

    def test_extract_cap_derives_from_upload_cap_and_ratio(self):
        codekb_service = object.__new__(CodeKBService)
        codekb_service.upload_intake = UploadIntake(codekb_service, None)
        with patch("src.service.upload_intake.get_config", return_value=500):
            expected = 500 * 1024 * 1024 * CodeKBService._MAX_DECOMPRESSION_RATIO
            assert codekb_service._max_extract_bytes() == expected


def _make_link_zip(path, files, links, root=""):
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in files:
            zf.writestr(root + name, data)
        for name, target in links:
            info = zipfile.ZipInfo(root + name)
            info.create_system = 3
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(info, target)
    return path


def _extract(src, dest):
    with zipfile.ZipFile(src) as zf:
        return {link.path: link.reason for link in safe_extract_zip(zf, dest, _10_MIB)}


class TestZipLinkMembers:
    def test_zip_symlink_member_inside_archive_aliased(self, tmp_path):
        src = _make_link_zip(
            tmp_path / "in.zip",
            [("pkg/real.py", "x = 1\n")],
            [("alias.py", "pkg/real.py"), ("pkg/again.py", "../alias.py"), ("copy", "pkg")],
        )
        links = _extract(src, tmp_path / "out")
        assert links == {"alias.py": "alias", "pkg/again.py": "alias", "copy": "alias"}
        assert sorted(p.name for p in (tmp_path / "out").rglob("*")) == ["pkg", "real.py"]

    def test_zip_symlink_member_outside_skipped(self, tmp_path):
        src = _make_link_zip(
            tmp_path / "out.zip",
            [("a.py", "x = 1\n")],
            [
                ("absolute", "/etc/passwd"),
                ("escape", "../../secret"),
                ("through", "escape/x"),
                ("drive", "C:\\secret"),
                ("missing", "nowhere.py"),
                ("long", "a" * 2000),
                ("one", "two"),
                ("two", "one"),
                ("dir/up", ".."),
            ],
        )
        assert _extract(src, tmp_path / "out") == {
            "absolute": "outside_root",
            "escape": "outside_root",
            "through": "outside_root",
            "drive": "outside_root",
            "missing": "broken",
            "long": "broken",
            "one": "loop",
            "two": "loop",
            "dir/up": "loop",
        }

    def test_zip_link_never_materialised(self, tmp_path):
        src = _make_link_zip(
            tmp_path / "l.zip", [("a.py", "x")], [("b.py", "a.py"), ("c", "/etc")]
        )
        _extract(src, tmp_path / "out")
        assert [p.name for p in (tmp_path / "out").iterdir()] == ["a.py"]

    def test_zip_links_past_the_limit_are_reported(self, tmp_path, monkeypatch):
        monkeypatch.setattr("src.service.zip_extraction.require_config", lambda key: 1)
        src = _make_link_zip(tmp_path / "many.zip", [("a.py", "x")], [("b", "a.py"), ("c", "a.py")])
        assert _extract(src, tmp_path / "out") == {"b": "alias", "c": "too_many_links"}

    def test_special_member_still_rejected(self, tmp_path):
        info = zipfile.ZipInfo("pipe")
        info.external_attr = (stat.S_IFIFO | 0o666) << 16
        with zipfile.ZipFile(tmp_path / "pipe.zip", "w") as zf:
            zf.writestr(info, b"")
        with pytest.raises(ValueError, match="unsupported member type"):
            _extract(tmp_path / "pipe.zip", tmp_path / "out")

    def test_link_member_name_cannot_escape(self, tmp_path):
        src = _make_link_zip(tmp_path / "n.zip", [], [("../evil", "a")])
        with pytest.raises(ValueError, match="path traversal"):
            _extract(src, tmp_path / "out")

    def test_flattened_root_is_removed_from_link_paths(self, tmp_path):
        src = _make_link_zip(
            tmp_path / "r.zip", [("a.py", "x")], [("b.py", "a.py")], root="repo-main/"
        )
        links = extract_zip_flattening_single_root(src, tmp_path / "out", _10_MIB)
        assert [(link.path, link.target) for link in links] == [("b.py", "a.py")]
