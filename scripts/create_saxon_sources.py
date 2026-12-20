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
    "SaxonCHE-windows-x86_64-13-1-1.zip":
        "626e71f98ccd96d86cc9626387fe37f8dff0188c6242183d4e8d79598dfcb230",
    "SaxonCHE-macos-arm64-13-1-1.zip":
        "8f164115c670a69176dab05d68bc27a1917a56e0e1da634693d7ef78a8630281",
    "graalvm-ce-25.0.1-LICENSE.txt":
        "38cf84d41117b11c7232e5a8d51bb5a42d2b03e85e51e36a5e1291e46033dc5a",
}

SOURCE_INDEX = """SaxonC-HE source and notices

Primary license: Mozilla Public License 2.0
https://www.mozilla.org/MPL/2.0/

Saxon Java source, Saxon-HE 13.1 release (the SaxonC 13.1.1 core is built
from SaxonJ 13.1):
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

The official SaxonC-HE 13.1.1 Windows and macOS ARM64 packages also provide
the C/C++ API source and notices. Windows package:
https://downloads.saxonica.com/SaxonC/HE/13/SaxonCHE-windows-x86_64-13-1-1.zip
SHA-256: 626e71f98ccd96d86cc9626387fe37f8dff0188c6242183d4e8d79598dfcb230
macOS ARM64 package:
https://downloads.saxonica.com/SaxonC/HE/13/SaxonCHE-macos-arm64-13-1-1.zip
SHA-256: 8f164115c670a69176dab05d68bc27a1917a56e0e1da634693d7ef78a8630281
Their README states that the C/C++ API sources are included, but the
GraalVM Native Image core is distributed as compiled libraries.

GraalVM Community Edition 25.0.1 license:
https://github.com/oracle/graal/blob/vm-25.0.1/LICENSE
SHA-256: 38cf84d41117b11c7232e5a8d51bb5a42d2b03e85e51e36a5e1291e46033dc5a
GraalVM source tag: https://github.com/oracle/graal/tree/vm-25.0.1.

Saxonica's 13.1.1 release notes say its native-image libraries were rebuilt
with updates removing the eMudhra root certificates; the 13.1 Java source
archive does not establish the corresponding patch-level native-image source.
This archive therefore does not claim to reproduce the SaxonC native core or
account for every component and notice embedded in it. See THIRD-PARTY.md for
the evidence limits.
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
PACKAGE_ROOTS = {
    "SaxonCHE-windows-x86_64-13-1-1.zip": "",
    "SaxonCHE-macos-arm64-13-1-1.zip": "SaxonCHE-macos-arm64-13-1-1/",
}
PACKAGE_CONTENTS = (
    "README.md",
    "python/README.md",
    "notices/",
    "src/",
    "SaxonCCoreHE/include/",
    "SaxonCCoreHE/lib/cmake/",
    "SaxonCHE/include/",
    "SaxonCHE/lib/cmake/",
)
REQUIRED_PACKAGE_FILES = {
    "README.md",
    "notices/LICENSE.txt",
    "src/lib/SaxonProcessor.cpp",
    "src/include/saxonc/SaxonProcessor.h",
    "SaxonCCoreHE/include/graal_isolate.h",
}


def _verified_archive(path: Path) -> ZipFile:
    if path.name not in SOURCE_HASHES or not path.name.endswith((".zip", ".whl")):
        raise ValueError(f"Unrecognized Saxon source archive: {path.name}")
    if sha256(path.read_bytes()).hexdigest() != SOURCE_HASHES[path.name]:
        raise ValueError(f"Saxon source archive hash mismatch: {path.name}")
    return ZipFile(path)


def _verified_license(path: Path) -> bytes:
    if path.name not in SOURCE_HASHES:
        raise ValueError(f"Unrecognized Saxon license file: {path.name}")
    data = path.read_bytes()
    if sha256(data).hexdigest() != SOURCE_HASHES[path.name]:
        raise ValueError(f"Saxon license file hash mismatch: {path.name}")
    return data


def create_archive(sources: dict[str, Path], destination: Path) -> None:
    if set(sources) != set(SOURCE_HASHES):
        raise ValueError("All four version-pinned Saxon source archives are required")

    entries: dict[str, bytes] = {
        "SOURCE-INDEX.txt": SOURCE_INDEX.encode("utf-8"),
        "GraalVM/25.0.1/LICENSE": _verified_license(
            sources["graalvm-ce-25.0.1-LICENSE.txt"]
        ),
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

    for filename, label in (
        ("SaxonCHE-windows-x86_64-13-1-1.zip", "Windows-x86_64"),
        ("SaxonCHE-macos-arm64-13-1-1.zip", "macOS-ARM64"),
    ):
        prefix = PACKAGE_ROOTS[filename]
        found = set()
        with _verified_archive(sources[filename]) as archive:
            for name in archive.namelist():
                relative = name.removeprefix(prefix)
                if not any(relative.startswith(part) for part in PACKAGE_CONTENTS):
                    continue
                safe_name = Path(relative)
                if safe_name.is_absolute() or ".." in safe_name.parts or "\\" in relative:
                    raise ValueError("Unsafe path in official SaxonC package")
                found.add(relative)
                entries[f"SaxonC-HE-13.1.1-{label}/{relative}"] = archive.read(name)
        if not REQUIRED_PACKAGE_FILES.issubset(found):
            raise ValueError(f"SaxonC {label} source package is incomplete")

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
    parser.add_argument("windows_source_package", type=Path)
    parser.add_argument("macos_arm64_source_package", type=Path)
    parser.add_argument("graalvm_license", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    create_archive({
        "saxon13-1source.zip": args.saxon_java_source,
        "saxon-resources-13.zip": args.saxon_resources,
        "saxonche-13.1.1-win-amd64.whl": args.windows_wheel,
        "saxonche-13.1.1-macos-arm64.whl": args.macos_arm64_wheel,
        "SaxonCHE-windows-x86_64-13-1-1.zip": args.windows_source_package,
        "SaxonCHE-macos-arm64-13-1-1.zip": args.macos_arm64_source_package,
        "graalvm-ce-25.0.1-LICENSE.txt": args.graalvm_license,
    }, args.destination)


if __name__ == "__main__":
    main()
