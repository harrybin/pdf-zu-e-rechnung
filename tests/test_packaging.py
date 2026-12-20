"""Synthetic checks for bundling the pinned local PDF/A validator."""

import os
import runpy
import sys
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import pytest


def test_packaging_smoke_check_rejects_missing_license(tmp_path):
    path = Path(__file__).resolve().parents[1] / "scripts" / "desktop_entry.py"
    check = runpy.run_path(str(path))["check_license_texts"]
    for relative in (
        Path("LICENSE"), Path("THIRD-PARTY.md"), Path("licenses") / "GPL-3.0.txt",
        Path("licenses") / "LGPL-3.0.txt", Path("licenses") / "Apache-2.0.txt",
        Path("licenses") / "MPL-2.0.txt",
        Path("licenses") / "EUPL-1.2.txt", Path("licenses") / "copilot-sdk-MIT.txt",
        Path("licenses") / "iso4217.txt",
    ):
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("synthetic license", encoding="utf-8")
    notices = tmp_path / "licenses" / "verapdf-notices.zip"
    notices.write_bytes(_zip({
        "META-INF/LICENSE.txt": b"synthetic license",
        "META-INF/NOTICE.txt": b"synthetic notice",
    }))
    (tmp_path / "licenses" / "bundle-inventory.zip").write_bytes(
        _zip({"inventory.json": b"{}"})
    )
    (tmp_path / "licenses" / "qtbase-6.10.1-attributions.zip").write_bytes(
        _zip({
            "LICENSES/LGPL-3.0-only.txt": b"synthetic",
            "src/3rdparty/harfbuzz-ng/qt_attribution.json": b"{}",
        })
    )
    check(tmp_path)
    notices.write_bytes(_zip({"META-INF/LICENSE.txt": b"synthetic license"}))
    with pytest.raises(RuntimeError, match="notices are incomplete"):
        check(tmp_path)
    notices.unlink()
    (tmp_path / "licenses" / "MPL-2.0.txt").unlink()
    with pytest.raises(RuntimeError, match="license text is missing"):
        check(tmp_path)


def _zip(entries):
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def test_extract_verapdf_checks_nested_jar_without_running_installer():
    path = Path(__file__).resolve().parents[1] / "scripts" / "install_validation.py"
    extract_verapdf = runpy.run_path(str(path))["extract_verapdf"]
    jar = _zip({"META-INF/MANIFEST.MF": b"synthetic"})
    installer = _zip({"resources/packs/pack-veraPDF CLI": jar + b"installer metadata"})
    archive = _zip({"verapdf-greenfield-1.30.4/verapdf-izpack-installer-1.30.4.jar": installer})
    assert extract_verapdf(archive, "1.30.4", sha256(jar).hexdigest()) == jar
    with pytest.raises(SystemExit, match="hash mismatch"):
        extract_verapdf(archive, "1.30.4", "0" * 64)


@pytest.mark.parametrize("valid", [True, False])
@pytest.mark.parametrize(("platform", "resources"), [
    ("win32", Path("PDF-zu-E-Rechnung") / "_internal"),
    ("darwin", Path("PDF-zu-E-Rechnung.app") / "Contents" / "Resources"),
])
def test_packaging_requires_and_includes_verified_verapdf(
    monkeypatch, tmp_path, valid, platform, resources
):
    from e_rechnung import cii

    relative = "verapdf/bin/cli-1.30.4.jar"
    jar = tmp_path / relative
    jar.parent.mkdir(parents=True)
    jar_bytes = _zip({
        "META-INF/LICENSE.txt": b"synthetic license",
        "META-INF/NOTICE.txt": b"synthetic notice",
        "org/example/notices/third-party.txt": b"synthetic third party notice",
        "META-INF/maven/example/pom.properties": b"artifactId=synthetic",
        "org/example/LicenseException.class": b"not a notice",
    })
    jar.write_bytes(jar_bytes if valid else b"altered validator")
    monkeypatch.setattr(cii, "manifest", lambda: {
        "assets": {},
        "tools": {"veraPDF": {
            "local_path": relative,
            "sha256": sha256(jar_bytes).hexdigest(),
        }},
    })
    monkeypatch.setattr(sys, "argv", ["package_app.py", "--resources", str(tmp_path)])
    monkeypatch.setattr(sys, "platform", platform)
    commands = []
    captured_notices = []
    copied_inventory = []

    def run(command, **kwargs):
        commands.append(command)
        if "inventory_bundle.py" in command[1]:
            Path(command[-1]).write_bytes(_zip({"inventory.json": b"{}"}))
        elif valid:
            entry = next(arg for arg in command if "verapdf-notices.zip" in arg)
            with ZipFile(Path(entry.rsplit(os.pathsep, 1)[0])) as archive:
                captured_notices.append({name: archive.read(name) for name in archive.namelist()})

    monkeypatch.setattr("subprocess.run", run)
    monkeypatch.setattr(
        "shutil.copyfile",
        lambda source, target: copied_inventory.append((source.read_bytes(), target)),
    )
    path = Path(__file__).resolve().parents[1] / "scripts" / "package_app.py"
    if not valid:
        with pytest.raises(SystemExit, match="hash mismatch"):
            runpy.run_path(str(path), run_name="__main__")
        assert not commands
        return
    runpy.run_path(str(path), run_name="__main__")
    assert f"{path.parents[1] / 'LICENSE'}{os.pathsep}." in commands[0]
    assert f"{path.parents[1] / 'licenses'}{os.pathsep}licenses" in commands[0]
    assert f"{jar.resolve()}{os.pathsep}{Path('.runtime') / 'verapdf' / 'bin'}" in commands[0]
    assert captured_notices == [{
        "META-INF/LICENSE.txt": b"synthetic license",
        "META-INF/NOTICE.txt": b"synthetic notice",
        "org/example/notices/third-party.txt": b"synthetic third party notice",
        "META-INF/maven/example/pom.properties": b"artifactId=synthetic",
    }]
    assert copied_inventory[0][1] == (
        path.parents[1] / "dist" / resources / "licenses" / "bundle-inventory.zip"
    )
    with ZipFile(BytesIO(copied_inventory[0][0])) as inventory:
        assert inventory.read("inventory.json") == b"{}"


@pytest.mark.parametrize("entries", [
    {"META-INF/LICENSE.txt": b"license"},
    {
        "META-INF/LICENSE.txt": b"license",
        "META-INF/NOTICE.txt": b"notice",
        "notices/../outside.txt": b"unsafe",
    },
])
def test_packaging_rejects_missing_or_unsafe_verapdf_notices(tmp_path, entries):
    collect = runpy.run_path(
        str(Path(__file__).resolve().parents[1] / "scripts" / "package_app.py")
    )["collect_verapdf_notices"]
    jar = tmp_path / "validator.jar"
    jar.write_bytes(_zip(entries))
    with pytest.raises(ValueError):
        collect(jar, tmp_path / "notices.zip")
