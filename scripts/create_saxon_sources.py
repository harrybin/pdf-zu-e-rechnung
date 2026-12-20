"""Build a source and notice archive from verified SaxonC releases."""

import argparse
from hashlib import sha256
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

SOURCE_HASHES = {
    "saxon13-1source.zip":
        "2c9ff507ec9ec8b7864d3e0cdb6d60eb5d48bd7aa772153b0594063b744bc00d",
    "saxon-resources-13.zip":
        "688db7101493f6ca0e211a42067219238bbe005e33e9b75d7f516ac6c442f30f",
    "saxonche-13.1.1-win-amd64.whl":
        "577c6bba1d4633ac8bc4b960329f42c5e28ee38e9ed7216712c941e36586790c",
    "saxonche-13.1.1-macos-arm64.whl":
        "1882728633e9c7961d8459d506baaa56d5b9ff2fdcdc42442b7a05d36c7b3698",
}

SOURCE_INDEX = """SaxonC-HE source and notices

Primary license: Mozilla Public License 2.0
https://www.mozilla.org/MPL/2.0/

Saxon Java source, Saxon-HE 13.1 release:
https://github.com/Saxonica/Saxon-HE/releases/download/SaxonHE13-1/saxon13-1source.zip
SHA-256: 2c9ff507ec9ec8b7864d3e0cdb6d60eb5d48bd7aa772153b0594063b744bc00d

Saxon component notices, Saxon-HE 13.1 release:
https://github.com/Saxonica/Saxon-HE/releases/download/SaxonHE13-1/saxon-resources-13.zip
SHA-256: 688db7101493f6ca0e211a42067219238bbe005e33e9b75d7f516ac6c442f30f

The official Saxon-HE 13.1 release publishes Saxon Java sources and Saxon
notices; the exact public asset URLs and SHA-256 digests are recorded in
THIRD-PARTY.md. This archive also contains the generated C++ wrapper sources
and headers extracted from the official SaxonC-HE 13.1.1 Windows and macOS
ARM64 wheels. Wheel files and SHA-256 digests are:
Windows: saxonche-13.1.1-cp313-cp313-win_amd64.whl
577c6bba1d4633ac8bc4b960329f42c5e28ee38e9ed7216712c941e36586790c
macOS ARM64: saxonche-13.1.1-cp313-cp313-macosx_11_0_arm64.whl
1882728633e9c7961d8459d506baaa56d5b9ff2fdcdc42442b7a05d36c7b3698
Files are available from https://pypi.org/project/saxonche/13.1.1/.
The original Cython .pyx/.pxd files are not included in those wheels.
Saxonica identifies GraalVM Community Edition 25.0.1 as a build input; its
source is available at https://github.com/oracle/graal/tree/vm-25.0.1.

This archive does not claim that the available sources reproduce every
platform's native SaxonC library or that all native-image components and
notices have been accounted for. See THIRD-PARTY.md for the evidence limits.
"""

WHEEL_SOURCE_PREFIXES = ("cpp/", "saxonc/")
REQUIRED_SOURCES = {
    "saxonc/saxonc.cpp",
    "cpp/include/CythonExceptionHandler.h",
    "cpp/include/CythonUserFunctionHandler.h",
}
REQUIRED_NOTICES = {
    "notices/LICENSE.txt",
    "notices/ICU-J.txt",
    "notices/JLINE2.txt",
    "notices/XMLRESOLVER.txt",
}


def _verified_archive(path: Path) -> ZipFile:
    if path.name not in SOURCE_HASHES:
        raise ValueError(f"Unrecognized Saxon source archive: {path.name}")
    if sha256(path.read_bytes()).hexdigest() != SOURCE_HASHES[path.name]:
        raise ValueError(f"Saxon source archive hash mismatch: {path.name}")
    return ZipFile(path)


def create_archive(sources: dict[str, Path], destination: Path) -> None:
    if set(sources) != set(SOURCE_HASHES):
        raise ValueError("All four version-pinned Saxon source archives are required")

    entries: dict[str, bytes] = {
        "SOURCE-INDEX.txt": SOURCE_INDEX.encode("utf-8"),
    }
    with _verified_archive(sources["saxon13-1source.zip"]):
        entries["Saxon-HE/source/saxon13-1source.zip"] = sources[
            "saxon13-1source.zip"
        ].read_bytes()

    with _verified_archive(sources["saxon-resources-13.zip"]) as archive:
        for name in archive.namelist():
            if name.startswith("notices/") and not name.endswith("/"):
                entries[f"Saxon-HE/notices/{name.removeprefix('notices/')}"] = archive.read(name)
    if not REQUIRED_NOTICES.issubset(
        {f"notices/{Path(name).name}" for name in entries if name.startswith("Saxon-HE/notices/")}
    ):
        raise ValueError("Required Saxon third-party notices are missing")

    for label, filename in (
        ("Windows", "saxonche-13.1.1-win-amd64.whl"),
        ("macOS-ARM64", "saxonche-13.1.1-macos-arm64.whl"),
    ):
        with _verified_archive(sources[filename]) as archive:
            found = set()
            for name in archive.namelist():
                if name.startswith(WHEEL_SOURCE_PREFIXES) and name.lower().endswith(
                    (".cpp", ".h", ".hpp")
                ):
                    safe_name = Path(name)
                    if safe_name.is_absolute() or ".." in safe_name.parts or "\\" in name:
                        raise ValueError("Unsafe path in SaxonC wheel")
                    found.add(name)
                    entries[f"SaxonC-Python-{label}/{name}"] = archive.read(name)
            if not REQUIRED_SOURCES.issubset(found):
                raise ValueError(f"SaxonC {label} wrapper sources are incomplete")

    with ZipFile(destination, "w", compression=ZIP_DEFLATED) as result:
        for name, data in sorted(entries.items()):
            info = ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = ZIP_DEFLATED
            result.writestr(info, data)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("saxon_java_source", type=Path)
    parser.add_argument("saxon_resources", type=Path)
    parser.add_argument("windows_wheel", type=Path)
    parser.add_argument("macos_arm64_wheel", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    create_archive({
        "saxon13-1source.zip": args.saxon_java_source,
        "saxon-resources-13.zip": args.saxon_resources,
        "saxonche-13.1.1-win-amd64.whl": args.windows_wheel,
        "saxonche-13.1.1-macos-arm64.whl": args.macos_arm64_wheel,
    }, args.destination)


if __name__ == "__main__":
    main()
