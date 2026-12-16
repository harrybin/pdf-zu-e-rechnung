"""Verify that the selected Python installation has a working Tcl/Tk runtime."""

import sys
import tkinter as tk
from pathlib import Path
from tkinter import ttk


def main() -> int:
    if sys.platform == "win32":
        tcl = Path(sys.base_prefix) / "tcl"
        required = (
            tcl / f"tcl{tk.TclVersion:.1f}" / "auto.tcl",
            tcl / f"tcl{tk.TclVersion:.1f}" / "init.tcl",
            tcl / f"tk{tk.TkVersion:.1f}" / "tk.tcl",
            tcl / f"tk{tk.TkVersion:.1f}" / "ttk" / "classicTheme.tcl",
            tcl / f"tk{tk.TkVersion:.1f}" / "ttk" / "vistaTheme.tcl",
        )
        missing = [path for path in required if not path.is_file()]
        if missing:
            print(
                "Tcl/Tk-Dateien der aktiven Python-Installation fehlen:\n"
                + "\n".join(f"  {path}" for path in missing)
                + "\nPython-Setup aendern und die Komponente 'Tcl/Tk and IDLE' aktivieren.",
                file=sys.stderr,
            )
            return 1

    root = None
    try:
        root = tk.Tk()
        root.withdraw()
        style = ttk.Style(root)
        for theme in ("classic", "vista"):
            if theme in style.theme_names():
                style.theme_use(theme)
        tk.PhotoImage(master=root, width=1, height=1)
        root.update()
    except tk.TclError as exc:
        print(
            f"Tk konnte mit {sys.executable} nicht gestartet werden: {exc}\n"
            "Python-Setup aendern und die Komponente 'Tcl/Tk and IDLE' aktivieren.",
            file=sys.stderr,
        )
        return 1
    finally:
        if root is not None:
            root.destroy()

    print("Tcl/Tk-Installation ist vollstaendig und startfaehig.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
