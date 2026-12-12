"""Fetch public, pinned XML validation assets. Never run from invoice handling."""

import argparse
from hashlib import sha256
from io import BytesIO
from pathlib import Path, PurePosixPath
from urllib.request import urlopen
from zipfile import ZipFile

from e_rechnung.cii import manifest


def fetch(url: str, expected: str) -> bytes:
    """Fetch a public asset and enforce the expected SHA-256."""
    with urlopen(url, timeout=30) as response:
        data = response.read(8 * 1024 * 1024 + 1)
    if sha256(data).hexdigest() != expected:
        raise SystemExit(f"SHA-256 stimmt nicht: {url}")
    return data


def main() -> None:
    """Install exact public profile and CEN artifacts into a local destination."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", nargs="?", type=Path, default=Path(".runtime"))
    args = parser.parse_args()
    resources = manifest()
    cen = resources["sources"]["cen"]
    with ZipFile(BytesIO(fetch(cen["url"], cen["archive_sha256"]))) as archive:
        for key, (group, relative, digest) in resources["assets"].items():
            path = args.directory / relative
            remote = resources["sources"][group]["url"]
            if group == "cen":
                data = archive.read(relative.removeprefix("cen/"))
                if sha256(data).hexdigest() != digest:
                    raise SystemExit(f"CEN-Dateihash stimmt nicht: {relative}")
            else:
                data = fetch(remote + PurePosixPath(relative).name, digest)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            print(f"{key}: {relative}")


if __name__ == "__main__":
    main()
