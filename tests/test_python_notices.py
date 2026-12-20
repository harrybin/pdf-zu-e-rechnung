"""Synthetic tests for package-time Python dependency notices."""

import runpy
from pathlib import Path
from zipfile import ZipFile

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "create_python_notices.py"


def _distribution(site, name, version, license_text, requires=()):
    stem = f"{name}-{version}.dist-info"
    info = site / stem
    licenses = info / "licenses"
    licenses.mkdir(parents=True)
    metadata = (
        "Metadata-Version: 2.4\n"
        f"Name: {name}\n"
        f"Version: {version}\n"
        f"License: {license_text}\n"
        + "".join(f"Requires-Dist: {item}\n" for item in requires)
    )
    (info / "METADATA").write_text(metadata, encoding="utf-8")
    (licenses / "LICENSE.txt").write_text(f"{name} license", encoding="utf-8")
    files = [f"{stem}/METADATA", f"{stem}/licenses/LICENSE.txt"]
    (info / "RECORD").write_text(
        "".join(f"{path},,\n" for path in files), encoding="utf-8"
    )


def test_collects_runtime_dependency_notices_and_skips_unrelated_packages(tmp_path):
    module = runpy.run_path(str(SCRIPT))
    site = tmp_path / "site-packages"
    site.mkdir()
    _distribution(site, "alpha", "1.0", "MIT", ['beta>=1; python_version >= "3.13"'])
    _distribution(site, "beta", "2.0", "BSD-3-Clause")
    _distribution(site, "pytest", "9.0", "MIT")
    project = tmp_path / "project"
    project.mkdir()
    (project / "pyproject.toml").write_text(
        '[project]\ndependencies = ["alpha==1.0"]\n', encoding="utf-8"
    )
    installed = list(module["metadata"].distributions(path=[str(site)]))
    first, second = tmp_path / "first.zip", tmp_path / "second.zip"
    module["collect_notices"](project, first, installed)
    module["collect_notices"](project, second, installed)
    assert first.read_bytes() == second.read_bytes()
    with ZipFile(first) as archive:
        names = set(archive.namelist())
        assert "python/alpha/1.0/alpha-1.0.dist-info/licenses/LICENSE.txt" in names
        assert "python/beta/2.0/beta-2.0.dist-info/METADATA" in names
        assert not any("pytest" in name for name in names)
        assert b"python/beta/2.0" in archive.read("INDEX.txt")


def test_fails_when_a_runtime_distribution_is_not_installed(tmp_path):
    module = runpy.run_path(str(SCRIPT))
    project = tmp_path / "project"
    project.mkdir()
    (project / "pyproject.toml").write_text(
        '[project]\ndependencies = ["missing-package==1.0"]\n', encoding="utf-8"
    )
    with pytest.raises(ValueError, match="Runtime dependency is not installed"):
        module["runtime_distributions"](project, [])
