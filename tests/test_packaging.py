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
    ):
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("synthetic license", encoding="utf-8")
    check(tmp_path)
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
def test_packaging_requires_and_includes_verified_verapdf(monkeypatch, tmp_path, valid):
    from e_rechnung import cii

    relative = "verapdf/bin/cli-1.30.4.jar"
    jar = tmp_path / relative
    jar.parent.mkdir(parents=True)
    jar.write_bytes(b"synthetic validator" if valid else b"altered validator")
    monkeypatch.setattr(cii, "manifest", lambda: {
        "assets": {},
        "tools": {"veraPDF": {
            "local_path": relative,
            "sha256": sha256(b"synthetic validator").hexdigest(),
        }},
    })
    monkeypatch.setattr(sys, "argv", ["package_app.py", "--resources", str(tmp_path)])
    monkeypatch.setattr(sys, "platform", "win32")
    commands = []
    monkeypatch.setattr("subprocess.run", lambda command, **kwargs: commands.append(command))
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
