"""Synthetic tests for native bundle license evidence collection."""

import json
import runpy
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile

import pytest

inventory = runpy.run_path(
    str(Path(__file__).resolve().parents[1] / "scripts" / "inventory_bundle.py")
)["inventory"]


def test_inventory_collects_file_hashes_and_embedded_notices(tmp_path):
    bundle = tmp_path / "bundle"
    metadata = bundle / "component.dist-info" / "METADATA"
    metadata.parent.mkdir(parents=True)
    metadata.write_bytes(b"synthetic metadata")
    license_file = metadata.parent / "licenses" / "BUILD_LICENSES" / "dependency.txt"
    license_file.parent.mkdir(parents=True)
    license_file.write_bytes(b"synthetic dependency license")
    bundled_license = bundle / "licenses" / "example.txt"
    bundled_license.parent.mkdir()
    bundled_license.write_bytes(b"synthetic bundled license")
    jar = bundle / "cli-1.30.4.jar"
    with ZipFile(jar, "w") as archive:
        archive.writestr("META-INF/LICENSE", b"synthetic notice")
        archive.writestr("META-INF/maven/example/pom.properties", b"artifactId=synthetic")
        archive.writestr("net/example/LicenseException.class", b"not a notice")
    output = tmp_path / "inventory.zip"
    inventory(bundle, output)
    with ZipFile(output) as report:
        data = json.loads(report.read("inventory.json"))
        hashes = {item["path"]: item["sha256"] for item in data["files"]}
        assert hashes["component.dist-info/METADATA"] == sha256(b"synthetic metadata").hexdigest()
        notices = {item["path"]: report.read(item["archive_path"]) for item in data["notices"]}
        assert notices["component.dist-info/METADATA"] == b"synthetic metadata"
        assert notices["component.dist-info/licenses/BUILD_LICENSES/dependency.txt"] == (
            b"synthetic dependency license"
        )
        assert notices["licenses/example.txt"] == b"synthetic bundled license"
        assert notices["cli-1.30.4.jar!/META-INF/LICENSE"] == b"synthetic notice"
        assert notices["cli-1.30.4.jar!/META-INF/maven/example/pom.properties"] == (
            b"artifactId=synthetic"
        )
        assert "cli-1.30.4.jar!/net/example/LicenseException.class" not in notices
        assert b"cli-1.30.4.jar!/META-INF/LICENSE" in report.read("INDEX.txt")


def test_inventory_rejects_output_inside_bundle(tmp_path):
    with pytest.raises(ValueError, match="outside"):
        inventory(tmp_path, tmp_path / "report.zip")


def test_inventory_rejects_bundle_without_validator(tmp_path):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    (bundle / "application.exe").write_bytes(b"synthetic executable")
    with pytest.raises(ValueError, match="veraPDF"):
        inventory(bundle, tmp_path / "report.zip")


def test_inventory_rejects_link_outside_bundle(tmp_path):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"synthetic")
    try:
        (bundle / "link").symlink_to(outside)
    except OSError:
        pytest.skip("Symlink creation unavailable")
    with pytest.raises(ValueError, match="escapes"):
        inventory(bundle, tmp_path / "report.zip")


def test_inventory_records_internal_link(tmp_path):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    with ZipFile(bundle / "cli-1.30.4.jar", "w") as archive:
        archive.writestr("META-INF/LICENSE", b"synthetic notice")
    (bundle / "library").write_bytes(b"synthetic")
    try:
        (bundle / "link").symlink_to("library")
    except OSError:
        pytest.skip("Symlink creation unavailable")
    output = tmp_path / "report.zip"
    inventory(bundle, output)
    with ZipFile(output) as report:
        data = json.loads(report.read("inventory.json"))
    assert data["links"] == [{"path": "link", "target": "library"}]
