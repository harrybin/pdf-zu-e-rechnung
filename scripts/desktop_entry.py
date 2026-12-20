"""Entrypoint used by the frozen desktop application."""

import sys
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile

from e_rechnung.cii import manifest
from e_rechnung.qt_desktop import main
from e_rechnung.runtime import runtime


def check_license_texts(bundle: Path) -> None:
    for relative in (
        Path("LICENSE"), Path("THIRD-PARTY.md"),
        Path("licenses") / "GPL-3.0.txt",
        Path("licenses") / "LGPL-3.0.txt",
        Path("licenses") / "Apache-2.0.txt",
        Path("licenses") / "MPL-2.0.txt",
        Path("licenses") / "EUPL-1.2.txt",
        Path("licenses") / "copilot-sdk-MIT.txt",
        Path("licenses") / "iso4217.txt",
        Path("licenses") / "verapdf-notices.zip",
        Path("licenses") / "bundle-inventory.zip",
        Path("licenses") / "qtbase-6.10.1-attributions.zip",
    ):
        if not (bundle / relative).is_file():
            raise RuntimeError("Bundled license text is missing")
    with ZipFile(bundle / "licenses" / "verapdf-notices.zip") as notices:
        if not {"META-INF/LICENSE.txt", "META-INF/NOTICE.txt"}.issubset(notices.namelist()):
            raise RuntimeError("Bundled veraPDF notices are incomplete")
        if notices.testzip() is not None:
            raise RuntimeError("Bundled veraPDF notices are corrupt")
    with ZipFile(bundle / "licenses" / "bundle-inventory.zip") as inventory:
        if "inventory.json" not in inventory.namelist() or inventory.testzip() is not None:
            raise RuntimeError("Bundled license inventory is incomplete or corrupt")
    with ZipFile(bundle / "licenses" / "qtbase-6.10.1-attributions.zip") as attributions:
        required = {
            "LICENSES/LGPL-3.0-only.txt",
            "src/3rdparty/harfbuzz-ng/qt_attribution.json",
        }
        if not required.issubset(attributions.namelist()):
            raise RuntimeError("Bundled Qt Base attributions are incomplete")
        if attributions.testzip() is not None:
            raise RuntimeError("Bundled Qt Base attributions are corrupt")


def smoke_test() -> None:
    """Check bundled resources, native dependencies and Qt widgets."""
    from importlib.resources import files

    import pypdfium2
    from copilot import CopilotClient, RuntimeConnection
    from PIL import Image
    from PySide6.QtWidgets import QApplication, QWidget
    from saxonche import PySaxonProcessor

    check_license_texts(Path(sys._MEIPASS))
    for _, relative, expected in manifest()["assets"].values():
        if sha256((runtime() / relative).read_bytes()).hexdigest() != expected:
            raise RuntimeError("Bundled validation resource hash mismatch")
    verapdf = manifest()["tools"]["veraPDF"]
    if sha256((runtime() / verapdf["local_path"]).read_bytes()).hexdigest() != verapdf["sha256"]:
        raise RuntimeError("Bundled veraPDF resource hash mismatch")
    with files("e_rechnung").joinpath("app-icon.png").open("rb") as stream:
        with Image.open(stream) as image:
            image.verify()
    with pypdfium2.PdfDocument.new() as document:
        if len(document) != 0:
            raise RuntimeError("PDFium self-test failed")
    with PySaxonProcessor(license=False) as processor:
        if not processor.version:
            raise RuntimeError("Saxon self-test failed")
    if not callable(CopilotClient) or not callable(RuntimeConnection):
        raise RuntimeError("Copilot SDK self-test failed")
    app = QApplication.instance() or QApplication([])
    window = QWidget()
    window.ensurePolished()
    app.processEvents()
    window.close()


if __name__ == "__main__":
    if sys.argv[1:] == ["--packaging-smoke-test"]:
        smoke_test()
    else:
        main()
