"""Extract Qt Base source attribution evidence from a verified upstream archive."""

import argparse
import json
import posixpath
from hashlib import sha256
from pathlib import Path, PurePosixPath
from tarfile import open as open_tar
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

QT_SOURCE_SHA256 = "5a6226f7e23db51fdc3223121eba53f3f5447cf0cc4d6cb82a3a2df7a65d265d"
QT_ROOT = "qtbase-everywhere-src-6.10.1"


def create_archive(source: Path, destination: Path) -> None:
    if sha256(source.read_bytes()).hexdigest() != QT_SOURCE_SHA256:
        raise ValueError("Qt Base source archive hash mismatch")
    with open_tar(source, "r:xz") as archive:
        files = {member.name: member for member in archive.getmembers() if member.isfile()}
        attributions = sorted(
            name for name in files
            if name.startswith(f"{QT_ROOT}/") and name.endswith("/qt_attribution.json")
        )
        if not attributions:
            raise ValueError("Qt Base source attributions are missing")
        selected = set(attributions)
        selected.update(name for name in files if name.startswith(f"{QT_ROOT}/LICENSES/"))
        for name in attributions:
            stream = archive.extractfile(files[name])
            if stream is None:
                raise ValueError("Qt Base attribution cannot be read")
            records = json.loads(stream.read(), strict=False)
            for record in records if isinstance(records, list) else [records]:
                references = record.get("LicenseFile", [])
                if isinstance(references, str):
                    references = [references]
                for reference in references:
                    target = posixpath.normpath(posixpath.join(posixpath.dirname(name), reference))
                    if not target.startswith(f"{QT_ROOT}/") or target not in files:
                        raise ValueError("Qt Base attribution references a missing license")
                    selected.add(target)

        with ZipFile(destination, "w", compression=ZIP_DEFLATED) as result:
            for name in sorted(selected):
                stream = archive.extractfile(files[name])
                if stream is None:
                    raise ValueError("Qt Base license evidence cannot be read")
                relative = str(PurePosixPath(name).relative_to(QT_ROOT))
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
