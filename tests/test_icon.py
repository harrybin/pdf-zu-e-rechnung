"""Verify Windows icon sizes, subtle relief and taskbar identity."""

import ctypes
import runpy
import sys
from importlib.resources import files
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from e_rechnung.desktop import _runtime, _set_windows_app_id


def test_packaged_icon_and_relief():
    assets = files("e_rechnung")
    with assets.joinpath("app-icon.ico").open("rb") as stream, Image.open(stream) as icon:
        assert {(16, 16), (32, 32), (48, 48), (256, 256)} <= icon.ico.sizes()
    with assets.joinpath("app-relief.png").open("rb") as stream, Image.open(stream) as relief:
        low, high = relief.getchannel("A").getextrema()
        assert low == 0 and 0 < high <= 28


def test_frozen_resources_are_independent_of_working_directory(monkeypatch, tmp_path):
    bundle = tmp_path / "bundle"
    resources = bundle / ".runtime"
    resources.mkdir(parents=True)
    monkeypatch.delenv("ERECHNUNG_RESOURCES", raising=False)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle), raising=False)
    monkeypatch.chdir(tmp_path)
    assert _runtime() == resources
    override = tmp_path / "custom"
    monkeypatch.setenv("ERECHNUNG_RESOURCES", str(override))
    assert _runtime() == override


def test_packaging_rejects_modified_validation_asset(monkeypatch, tmp_path):
    from e_rechnung.cii import manifest
    _, relative, _ = next(iter(manifest()["assets"].values()))
    asset = tmp_path / relative
    asset.parent.mkdir(parents=True)
    asset.write_bytes(b"invalid")
    monkeypatch.setattr(sys, "argv", ["package_app.py", "--resources", str(tmp_path)])
    with pytest.raises(SystemExit, match="hash mismatch"):
        runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts" / "package_app.py"),
                       run_name="__main__")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows taskbar integration")
def test_windows_app_id_is_registered_and_failure_is_reported(monkeypatch, caplog):
    seen = []

    def set_app_id(value):
        seen.append(value)
        return -1

    monkeypatch.setattr(ctypes, "WinDLL", lambda _name: SimpleNamespace(
        SetCurrentProcessExplicitAppUserModelID=set_app_id,
    ))
    _set_windows_app_id()
    assert seen == ["harrybin.pdf_zu_e_rechnung.desktop"]
    assert "Windows-Anwendungskennung konnte nicht gesetzt werden." in caplog.text
