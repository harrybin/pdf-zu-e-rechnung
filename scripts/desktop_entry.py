"""Entrypoint used by the frozen desktop application."""

import sys
from hashlib import sha256

from e_rechnung.cii import manifest
from e_rechnung.desktop import _runtime, main


def smoke_test() -> None:
    """Check bundled resources, native dependencies and Tk drag-and-drop."""
    from importlib.resources import files

    import pypdfium2
    from copilot import CopilotClient, RuntimeConnection
    from PIL import Image
    from saxonche import PySaxonProcessor
    from tkinterdnd2 import TkinterDnD

    for _, relative, expected in manifest()["assets"].values():
        if sha256((_runtime() / relative).read_bytes()).hexdigest() != expected:
            raise RuntimeError("Bundled validation resource hash mismatch")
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
    root = TkinterDnD.Tk()
    root.withdraw()
    root.update()
    root.destroy()


if __name__ == "__main__":
    if sys.argv[1:] == ["--packaging-smoke-test"]:
        smoke_test()
    else:
        main()
