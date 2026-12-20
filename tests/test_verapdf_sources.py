"""Synthetic tests for the pinned veraPDF Maven source archive."""

import runpy
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "create_verapdf_sources.py"


def test_verapdf_sources_are_hash_checked_and_archived_deterministically(tmp_path):
    module = runpy.run_path(str(SCRIPT))
    coordinate = "org.example:component:1.0"
    source = tmp_path / module["source_filename"](coordinate)
    with ZipFile(source, "w") as archive:
        archive.writestr("LICENSE", b"synthetic license")
        archive.writestr("src/Example.java", b"synthetic source")
    module["create_archive"].__globals__["SOURCE_HASHES"] = {
        coordinate: sha256(source.read_bytes()).hexdigest()
    }
    first, second = tmp_path / "first.zip", tmp_path / "second.zip"
    module["create_archive"](tmp_path, first)
    module["create_archive"](tmp_path, second)
    assert first.read_bytes() == second.read_bytes()
    with ZipFile(first) as archive:
        assert archive.read(
            "sources/org/example/component/1.0/component-1.0-sources.jar"
        ) == source.read_bytes()
        assert coordinate.encode() in archive.read("SOURCE-INDEX.txt")


def test_verapdf_source_archive_rejects_hash_mismatch(tmp_path):
    module = runpy.run_path(str(SCRIPT))
    coordinate = "org.example:component:1.0"
    source = tmp_path / module["source_filename"](coordinate)
    source.write_bytes(b"not a source jar")
    module["create_archive"].__globals__["SOURCE_HASHES"] = {coordinate: "0" * 64}
    with pytest.raises(ValueError, match="hash mismatch"):
        module["create_archive"](tmp_path, tmp_path / "result.zip")
