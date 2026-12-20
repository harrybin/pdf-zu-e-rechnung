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
        Path("licenses") / "verapdf-1.30.4-sources.zip",
        Path("licenses") / "python-package-notices.zip",
        Path("licenses") / "graalvm-ce-25.0.1-LICENSE.txt",
        Path("licenses") / "saxonche-13.1.1-source.zip",
        Path("licenses") / "qtbase-6.10.1-attributions.zip",
        Path("licenses") / "qtsvg-6.10.1-attributions.zip",
        Path("licenses") / "qtimageformats-6.10.1-attributions.zip",
        Path("licenses") / "pyside-setup-6.10.1-attributions.zip",
    ):
        if not (bundle / relative).is_file():
            raise RuntimeError("Bundled license text is missing")
    with ZipFile(bundle / "licenses" / "verapdf-notices.zip") as notices:
        if not {"META-INF/LICENSE.txt", "META-INF/NOTICE.txt"}.issubset(notices.namelist()):
            raise RuntimeError("Bundled veraPDF notices are incomplete")
        if notices.testzip() is not None:
            raise RuntimeError("Bundled veraPDF notices are corrupt")
    with ZipFile(bundle / "licenses" / "verapdf-1.30.4-sources.zip") as sources:
        required_sources = {
            "SOURCE-INDEX.txt",
            "sources/org/verapdf/core/1.30.4/core-1.30.4-sources.jar",
            "sources/org/verapdf/apps/cli/1.30.4/cli-1.30.4-sources.jar",
        }
        if not required_sources.issubset(sources.namelist()):
            raise RuntimeError("Bundled veraPDF source evidence is incomplete")
        if sources.testzip() is not None:
            raise RuntimeError("Bundled veraPDF source evidence is corrupt")
    with ZipFile(bundle / "licenses" / "saxonche-13.1.1-source.zip") as sources:
        required_sources = {
            "SOURCE-INDEX.txt",
            "GraalVM/25.0.1/LICENSE",
            "Saxon-HE/source/saxon13-1source.zip",
            "Saxon-HE/notices/LICENSE.txt",
            "SaxonC-Python-Windows/saxonc/saxonc.cpp",
            "SaxonC-Python-macOS-ARM64/saxonc/saxonc.cpp",
            "SaxonC-HE-13.1.1-Windows-x86_64/src/lib/SaxonProcessor.cpp",
            "SaxonC-HE-13.1.1-macOS-ARM64/src/lib/SaxonProcessor.cpp",
        }
        if not required_sources.issubset(sources.namelist()):
            raise RuntimeError("Bundled SaxonC source evidence is incomplete")
        if sources.testzip() is not None:
            raise RuntimeError("Bundled SaxonC source evidence is corrupt")
    with ZipFile(bundle / "licenses" / "python-package-notices.zip") as notices:
        required_metadata = {
            "python/lxml/6.1.1/lxml-6.1.1.dist-info/METADATA",
            "python/pypdfium2/5.15.2/pypdfium2-5.15.2.dist-info/METADATA",
            "python/saxonche/13.1.1/saxonche-13.1.1.dist-info/METADATA",
            "INDEX.txt",
        }
        if not required_metadata.issubset(notices.namelist()):
            raise RuntimeError("Bundled Python dependency notices are incomplete")
        if notices.testzip() is not None:
            raise RuntimeError("Bundled Python dependency notices are corrupt")
    for component, attribution in (
        ("qtbase", "src/3rdparty/harfbuzz-ng/qt_attribution.json"),
        ("qtsvg", "src/svg/qt_attribution.json"),
        ("qtimageformats", "src/3rdparty/libwebp/qt_attribution.json"),
        ("pyside-setup", "sources/shiboken6/libshiboken/qt_attribution.json"),
    ):
        with ZipFile(bundle / "licenses" / f"{component}-6.10.1-attributions.zip") as archive:
            if attribution not in archive.namelist() or archive.testzip() is not None:
                raise RuntimeError("Bundled Qt source attributions are incomplete or corrupt")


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
