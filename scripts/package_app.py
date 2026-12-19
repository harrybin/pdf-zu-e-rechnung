"""Build a native PyInstaller bundle with only verified public XML assets."""

import argparse
import os
import subprocess
import sys
from hashlib import sha256
from pathlib import Path

from e_rechnung.cii import manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--resources", type=Path, default=Path(".runtime"))
    parser.add_argument("--console", action="store_true", help="Show startup errors in a console")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    command = [
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
        "--console" if args.console else "--windowed",
        "--name", "PDF-zu-E-Rechnung",
        "--collect-data", "e_rechnung",
        "--collect-all", "pypdfium2_raw",
        "--collect-data", "iso4217",
        "--recursive-copy-metadata", "pdf-zu-e-rechnung",
        "--copy-metadata", "pyside6-essentials",
        "--copy-metadata", "shiboken6",
        "--add-data", f"{root / 'THIRD-PARTY.md'}{os.pathsep}.",
    ]
    icon = root / "src" / "e_rechnung" / "app-icon.ico"
    if sys.platform == "win32":
        command.extend(["--icon", str(icon)])
    elif sys.platform == "darwin":
        command.extend(["--icon", str(root / "src" / "e_rechnung" / "app-icon.png")])
    else:
        raise SystemExit("Native packaging is supported only on Windows and macOS.")
    for _, relative, expected in manifest()["assets"].values():
        source = (args.resources / relative).resolve(strict=True)
        if sha256(source.read_bytes()).hexdigest() != expected:
            raise SystemExit(f"Validation resource hash mismatch: {relative}")
        destination = Path(".runtime") / Path(relative).parent
        command.extend(["--add-data", f"{source}{os.pathsep}{destination}"])
    command.append(str(root / "scripts" / "desktop_entry.py"))
    subprocess.run(command, cwd=root, check=True)


if __name__ == "__main__":
    main()
