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
        Path("licenses") / "graalvm-ce-25.0.1-LICENSE.txt",
    ):
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("synthetic license", encoding="utf-8")
    notices = tmp_path / "licenses" / "verapdf-notices.zip"
    notices.write_bytes(_zip({
        "META-INF/LICENSE.txt": b"synthetic license",
        "META-INF/NOTICE.txt": b"synthetic notice",
    }))
    verapdf_sources = tmp_path / "licenses" / "verapdf-1.30.4-sources.zip"
    verapdf_sources.write_bytes(_zip({
        "SOURCE-INDEX.txt": b"index",
        "sources/org/verapdf/core/1.30.4/core-1.30.4-sources.jar": b"source",
        "sources/org/verapdf/apps/cli/1.30.4/cli-1.30.4-sources.jar": b"source",
    }))
    package_notices = tmp_path / "licenses" / "python-package-notices.zip"
    package_notices.write_bytes(_zip({
        "INDEX.txt": b"index",
        "python/lxml/6.1.1/lxml-6.1.1.dist-info/METADATA": b"License: BSD",
        "python/pypdfium2/5.15.2/pypdfium2-5.15.2.dist-info/METADATA": b"License: BSD",
        "python/saxonche/13.1.1/saxonche-13.1.1.dist-info/METADATA": b"License: MPL",
    }))
    saxon_sources = tmp_path / "licenses" / "saxonche-13.1.1-source.zip"
    saxon_entries = {
        "SOURCE-INDEX.txt": b"source index",
        "Saxon-HE/source/saxon13-1source.zip": b"source",
        "Saxon-HE/notices/LICENSE.txt": b"license",
        "GraalVM/25.0.1/LICENSE": b"license",
        "SaxonC-Python-Windows/saxonc/saxonc.cpp": b"wrapper source",
        "SaxonC-Python-macOS-ARM64/saxonc/saxonc.cpp": b"wrapper source",
        "SaxonC-HE-13.1.1-Windows-x86_64/src/lib/SaxonProcessor.cpp": b"C++ source",
        "SaxonC-HE-13.1.1-macOS-ARM64/src/lib/SaxonProcessor.cpp": b"C++ source",
    }
    saxon_sources.write_bytes(_zip(saxon_entries))
    for component, attribution in (
        ("qtbase", "src/3rdparty/harfbuzz-ng/qt_attribution.json"),
        ("qtsvg", "src/svg/qt_attribution.json"),
        ("qtimageformats", "src/3rdparty/libwebp/qt_attribution.json"),
        ("pyside-setup", "sources/shiboken6/libshiboken/qt_attribution.json"),
    ):
        (tmp_path / "licenses" / f"{component}-6.10.1-attributions.zip").write_bytes(
            _zip({attribution: b"{}"})
        )
    check(tmp_path)
    verapdf_sources.write_bytes(_zip({"SOURCE-INDEX.txt": b"incomplete"}))
    with pytest.raises(RuntimeError, match="veraPDF source evidence is incomplete"):
        check(tmp_path)
    verapdf_sources.write_bytes(_zip({
        "SOURCE-INDEX.txt": b"index",
        "sources/org/verapdf/core/1.30.4/core-1.30.4-sources.jar": b"source",
        "sources/org/verapdf/apps/cli/1.30.4/cli-1.30.4-sources.jar": b"source",
    }))
    saxon_sources.write_bytes(_zip({"SOURCE-INDEX.txt": b"incomplete"}))
    with pytest.raises(RuntimeError, match="SaxonC source evidence is incomplete"):
        check(tmp_path)
    saxon_sources.write_bytes(_zip(saxon_entries))
    qt_attributions = tmp_path / "licenses" / "qtsvg-6.10.1-attributions.zip"
    qt_attributions.write_bytes(_zip({}))
    with pytest.raises(RuntimeError, match="Qt source attributions are incomplete"):
        check(tmp_path)
    qt_attributions.write_bytes(_zip({"src/svg/qt_attribution.json": b"{}"}))
    notices.write_bytes(_zip({"META-INF/LICENSE.txt": b"synthetic license"}))
    with pytest.raises(RuntimeError, match="notices are incomplete"):
        check(tmp_path)
    notices.write_bytes(_zip({
        "META-INF/LICENSE.txt": b"synthetic license",
        "META-INF/NOTICE.txt": b"synthetic notice",
    }))
    package_notices.write_bytes(_zip({"INDEX.txt": b"incomplete"}))
    with pytest.raises(RuntimeError, match="Python dependency notices are incomplete"):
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
@pytest.mark.parametrize("platform", ["win32", "darwin"])
def test_packaging_requires_and_includes_verified_verapdf(monkeypatch, tmp_path, valid, platform):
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
    captured_package_notices = []

    def run(command, **kwargs):
        commands.append(command)
        if valid:
            entry = next(arg for arg in command if "verapdf-notices.zip" in arg)
            with ZipFile(Path(entry.rsplit(os.pathsep, 1)[0])) as archive:
                captured_notices.append({name: archive.read(name) for name in archive.namelist()})
            package_entry = next(
                arg for arg in command if "python-package-notices.zip" in arg
            )
            with ZipFile(Path(package_entry.rsplit(os.pathsep, 1)[0])) as archive:
                captured_package_notices.append(set(archive.namelist()))

    monkeypatch.setattr("subprocess.run", run)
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
    assert {
        "python/lxml/6.1.1/lxml-6.1.1.dist-info/METADATA",
        "python/pypdfium2/5.15.2/pypdfium2-5.15.2.dist-info/METADATA",
        "python/saxonche/13.1.1/saxonche-13.1.1.dist-info/METADATA",
        "INDEX.txt",
    }.issubset(captured_package_notices[0])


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
