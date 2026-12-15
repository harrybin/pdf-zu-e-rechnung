"""Verify Windows icon sizes, subtle relief and taskbar identity."""

import ctypes
import sys
from importlib.resources import files
from types import SimpleNamespace

import pytest
from PIL import Image

from e_rechnung.desktop import _set_windows_app_id


def test_packaged_icon_and_relief():
    assets = files("e_rechnung")
    with assets.joinpath("app-icon.ico").open("rb") as stream, Image.open(stream) as icon:
        assert {(16, 16), (32, 32), (48, 48), (256, 256)} <= icon.ico.sizes()
    with assets.joinpath("app-relief.png").open("rb") as stream, Image.open(stream) as relief:
        low, high = relief.getchannel("A").getextrema()
        assert low == 0 and 0 < high <= 28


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
