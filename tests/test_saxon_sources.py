"""Synthetic tests for the pinned SaxonC source archive."""

import runpy
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile

import pytest


def _write_zip(path, entries):
    with ZipFile(path, "w") as archive:
        for name, content in entries.items():
            archive.writestr(name, content)


def test_saxon_source_archive_contains_sources_and_notices(tmp_path):
    module = runpy.run_path(
        str(Path(__file__).resolve().parents[1] / "scripts" / "create_saxon_sources.py")
    )
    sources = {}
    for filename in module["SOURCE_HASHES"]:
        path = tmp_path / filename
        if filename == "saxon13-1source.zip":
            _write_zip(path, {"net/sf/saxon/Source.java": b"synthetic Saxon Java source"})
        elif filename == "saxon-resources-13.zip":
            _write_zip(path, {
                "notices/LICENSE.txt": b"MPL",
                "notices/ICU-J.txt": b"ICU",
                "notices/JLINE2.txt": b"JLine",
                "notices/XMLRESOLVER.txt": b"XML Resolver",
            })
        else:
            _write_zip(path, {
                "saxonc/saxonc.cpp": b"generated wrapper",
                "cpp/include/CythonExceptionHandler.h": b"synthetic header",
                "cpp/include/CythonUserFunctionHandler.h": b"synthetic header",
            })
        module["SOURCE_HASHES"][filename] = sha256(path.read_bytes()).hexdigest()
        sources[filename] = path

    create = module["create_archive"]
    first, second = tmp_path / "first.zip", tmp_path / "second.zip"
    create(sources, first)
    create(sources, second)
    assert first.read_bytes() == second.read_bytes()
    with ZipFile(first) as archive:
        with ZipFile(tmp_path / "saxon13-1source.zip") as source:
            assert source.read("net/sf/saxon/Source.java") == b"synthetic Saxon Java source"
        with ZipFile(archive.open("Saxon-HE/source/saxon13-1source.zip")) as source:
            assert source.read("net/sf/saxon/Source.java") == b"synthetic Saxon Java source"
        assert archive.read("Saxon-HE/notices/LICENSE.txt") == b"MPL"
        assert archive.read("SaxonC-Python-Windows/saxonc/saxonc.cpp") == b"generated wrapper"
        assert archive.read("SaxonC-Python-macOS-ARM64/cpp/include/CythonExceptionHandler.h")


def test_saxon_source_archive_rejects_unverified_input(tmp_path):
    module = runpy.run_path(
        str(Path(__file__).resolve().parents[1] / "scripts" / "create_saxon_sources.py")
    )
    path = tmp_path / "saxon13-1source.zip"
    path.write_bytes(b"unverified")
    with pytest.raises(ValueError, match="hash mismatch"):
        module["_verified_archive"](path)
