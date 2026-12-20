"""Locate local normative resources for desktop entrypoints."""

import logging
import os
import sys
from pathlib import Path

logger = logging.getLogger(__name__)


def set_windows_app_id() -> None:
    """Keep the Windows taskbar from grouping the app under the Python launcher."""
    if sys.platform != "win32":
        return
    import ctypes

    try:
        set_app_id = ctypes.WinDLL("shell32").SetCurrentProcessExplicitAppUserModelID
        set_app_id.argtypes = [ctypes.c_wchar_p]
        set_app_id.restype = ctypes.c_long
        if set_app_id("harrybin.pdf_zu_e_rechnung.desktop") < 0:
            logger.warning("Windows-Anwendungskennung konnte nicht gesetzt werden.")
    except OSError:
        logger.warning("Windows-Anwendungskennung konnte nicht gesetzt werden.")


def runtime() -> Path:
    """Locate validation resources independently of the current working directory."""
    if configured := os.environ.get("ERECHNUNG_RESOURCES"):
        return Path(configured).resolve()
    candidates = (
        *((Path(sys._MEIPASS) / ".runtime",) if getattr(sys, "frozen", False) else ()),
        Path.cwd() / ".runtime",
        Path(__file__).resolve().parents[2] / ".runtime",
    )
    return next((path.resolve() for path in candidates if path.is_dir()), candidates[0].resolve())
