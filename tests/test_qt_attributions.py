"""Synthetic tests for Qt source license evidence extraction."""

import io
import json
import runpy
import tarfile
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile

import pytest


def source_archive(tmp_path, reference="COPYING"):
    path = tmp_path / "qtbase.tar.xz"
    root = "qtbase-everywhere-src-6.10.1"
    contents = {
        f"{root}/src/thirdparty/qt_attribution.json": json.dumps({
            "Name": "Synthetic component",
            "LicenseFile": reference,
        }).encode(),
        f"{root}/src/thirdparty/COPYING": b"synthetic component license",
        f"{root}/LICENSES/MIT.txt": b"synthetic license text",
    }
    with tarfile.open(path, "w:xz") as archive:
        for name, data in contents.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return path


def test_extracts_only_verified_source_attributions(tmp_path):
    module = runpy.run_path(
        str(Path(__file__).resolve().parents[1] / "scripts" / "create_qt_attributions.py")
    )
    create = module["create_archive"]
    source = source_archive(tmp_path)
    create.__globals__["QT_ARCHIVES"] = {
        sha256(source.read_bytes()).hexdigest(): "qtbase-everywhere-src-6.10.1"
    }
    first, second = tmp_path / "first.zip", tmp_path / "second.zip"
    create(source, first)
    create(source, second)
    assert first.read_bytes() == second.read_bytes()
    with ZipFile(first) as archive:
        assert archive.read("src/thirdparty/COPYING") == b"synthetic component license"
        assert archive.read("LICENSES/MIT.txt") == b"synthetic license text"
        assert "src/thirdparty/qt_attribution.json" in archive.namelist()


@pytest.mark.parametrize("reference", ["missing.txt", "../../../outside.txt"])
def test_rejects_missing_or_escaping_license(tmp_path, reference):
    module = runpy.run_path(
        str(Path(__file__).resolve().parents[1] / "scripts" / "create_qt_attributions.py")
    )
    create = module["create_archive"]
    source = source_archive(tmp_path, reference)
    create.__globals__["QT_ARCHIVES"] = {
        sha256(source.read_bytes()).hexdigest(): "qtbase-everywhere-src-6.10.1"
    }
    with pytest.raises(ValueError, match="missing license"):
        create(source, tmp_path / "result.zip")


def test_rejects_unverified_source(tmp_path):
    create = runpy.run_path(
        str(Path(__file__).resolve().parents[1] / "scripts" / "create_qt_attributions.py")
    )["create_archive"]
    with pytest.raises(ValueError, match="hash mismatch"):
        create(source_archive(tmp_path), tmp_path / "result.zip")
