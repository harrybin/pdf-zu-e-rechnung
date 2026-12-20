"""Fetch public, pinned validation assets. Never run from invoice handling."""

import argparse
from hashlib import sha256
from io import BytesIO
from pathlib import Path, PurePosixPath
from urllib.request import urlopen
from zipfile import ZipFile

from e_rechnung.cii import manifest


def fetch(url: str, expected: str, limit: int = 8 * 1024 * 1024) -> bytes:
    """Fetch a public asset and enforce the expected SHA-256."""
    with urlopen(url, timeout=30) as response:
        data = response.read(limit + 1)
    if sha256(data).hexdigest() != expected:
        raise SystemExit(f"SHA-256 stimmt nicht: {url}")
    return data


def extract_verapdf(archive_bytes: bytes, version: str, expected: str) -> bytes:
    """Extract the checksum-pinned CLI JAR without running the vendor installer."""
    installer_name = (
        f"verapdf-greenfield-{version}/verapdf-izpack-installer-{version}.jar"
    )
    with ZipFile(BytesIO(archive_bytes)) as archive:
        info = archive.getinfo(installer_name)
        if info.file_size > 64 * 1024 * 1024:
            raise SystemExit("veraPDF installer payload too large")
        installer = archive.read(info)
    with ZipFile(BytesIO(installer)) as archive:
        info = archive.getinfo("resources/packs/pack-veraPDF CLI")
        if info.file_size > 64 * 1024 * 1024:
            raise SystemExit("veraPDF CLI payload too large")
        packed = archive.read(info)
    offset = 0
    while (offset := packed.find(b"PK\x05\x06", offset)) >= 0:
        if offset + 22 <= len(packed):
            end = offset + 22 + int.from_bytes(packed[offset + 20:offset + 22], "little")
            candidate = packed[:end]
            if end <= len(packed) and sha256(candidate).hexdigest() == expected:
                return candidate
        offset += 1
    raise SystemExit("veraPDF CLI JAR hash mismatch")


def main() -> None:
    """Install exact public XML rules and veraPDF CLI into a local destination."""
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
    tool = resources["tools"]["veraPDF"]
    archive = fetch(tool["url"], tool["archive_sha256"], limit=64 * 1024 * 1024)
    jar = extract_verapdf(archive, tool["version"], tool["sha256"])
    destination = args.directory / tool["local_path"]
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(jar)
    print(f"veraPDF: {tool['local_path']}")


if __name__ == "__main__":
    main()
