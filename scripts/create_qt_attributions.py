"""Extract Qt source attribution evidence from a verified upstream archive."""

import argparse
import json
import posixpath
from hashlib import sha256
from pathlib import Path, PurePosixPath
from tarfile import open as open_tar
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

QT_ARCHIVES = {
    "5a6226f7e23db51fdc3223121eba53f3f5447cf0cc4d6cb82a3a2df7a65d265d":
        "qtbase-everywhere-src-6.10.1",
    "c02f355a58f3bbcf404a628bf488b6aeb2d84a94c269afdb86f6e529343ab01f":
        "qtsvg-everywhere-src-6.10.1",
    "498eabdf2381db96f808942b3e3c765f6360fe6c0e9961f0a45ff7a4c68d7a72":
        "qtimageformats-everywhere-src-6.10.1",
    "fd54f40853d61dfd845dbb40d4f89fbd63df5ed341b3d9a2c77bb5c947a0a838":
        "pyside-setup-everywhere-src-6.10.1",
}


def create_archive(source: Path, destination: Path) -> None:
    root = QT_ARCHIVES.get(sha256(source.read_bytes()).hexdigest())
    if root is None:
        raise ValueError("Qt source archive hash mismatch")
    with open_tar(source, "r:xz") as archive:
        files = {member.name: member for member in archive.getmembers() if member.isfile()}
        attributions = sorted(
            name for name in files
            if name.startswith(f"{root}/") and name.endswith("/qt_attribution.json")
        )
        if not attributions:
            raise ValueError("Qt source attributions are missing")
        selected = set(attributions)
        selected.update(name for name in files if name.startswith(f"{root}/LICENSES/"))
        for name in attributions:
            stream = archive.extractfile(files[name])
            if stream is None:
                raise ValueError("Qt attribution cannot be read")
            records = json.loads(stream.read(), strict=False)
            for record in records if isinstance(records, list) else [records]:
                references = record.get("LicenseFile", [])
                if isinstance(references, str):
                    references = [references]
                for reference in references:
                    target = posixpath.normpath(posixpath.join(posixpath.dirname(name), reference))
                    if not target.startswith(f"{root}/") or target not in files:
                        raise ValueError("Qt attribution references a missing license")
                    selected.add(target)

        with ZipFile(destination, "w", compression=ZIP_DEFLATED) as result:
            for name in sorted(selected):
                stream = archive.extractfile(files[name])
                if stream is None:
                    raise ValueError("Qt license evidence cannot be read")
                relative = str(PurePosixPath(name).relative_to(root))
                info = ZipInfo(relative, date_time=(1980, 1, 1, 0, 0, 0))
                info.compress_type = ZIP_DEFLATED
                result.writestr(info, stream.read())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    create_archive(args.source, args.destination)


if __name__ == "__main__":
    main()
