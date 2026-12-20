"""Build a source archive for the pinned veraPDF CLI and Maven components."""

import argparse
from hashlib import sha256
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

SOURCE_HASHES = {
    "com.fasterxml.jackson.core:jackson-annotations:2.22":
        "f5375c756ee3c585808f9937eb087d074743fd3f05f6aeff9b183cf19230c9f7",
    "com.fasterxml.jackson.core:jackson-core:2.22.3":
        "547caff8197f49beccdcbab1b0178e1aba628aa3c4269302b0067f529101e0e4",
    "com.fasterxml.jackson.core:jackson-databind:2.22.3":
        "e6237bfb27df92e14edb4555ebb7b32f325b66d956e213644b720b65cb273fbb",
    "com.sun.istack:istack-commons-runtime:3.0.5":
        "92235ba19d5776456a89b469100de2033e838aaeffc69ad98044603b8e8f0ea1",
    "com.sun.xml.bind:jaxb-core:2.3.0.1":
        "d628f0d4d24e5a89842a81533da9f5eb4dd7c9bd5e2321c3ded3785e3f28a65f",
    "com.sun.xml.bind:jaxb-impl:2.3.2":
        "f9b79e69b82e52160fea14388eedc895109f56199e4bb4bedfb21adb273a86d8",
    "javax.activation:javax.activation-api:1.2.0":
        "d7411fb29089cafa4b77493f10bfb52832cd1976948903d0b039e12b0bd70334",
    "javax.xml.bind:jaxb-api:2.3.1":
        "d69dc2c28833df5fb6e916efae01477ae936326b342d479a43539b0131c96b9d",
    "org.glassfish.jaxb:jaxb-core:2.3.0.1":
        "c3b2ac8a47dc81dbb99818283c23e83e63fc6dccb01ee3062437b46614f4e11f",
    "org.glassfish.jaxb:jaxb-runtime:2.3.2":
        "b85c2e314e6565e7dc4fb7e00ec8688c1c0fe9c9f7275125fb8dee43898f3743",
    "org.glassfish.jaxb:txw2:2.3.0.1":
        "7815dad139de674d13fa73af7ae70dfee1db3b4d631f2d2596416ff2ba883cd3",
    "org.verapdf:core:1.30.4":
        "e805babcca0a129cfecc4220faf84dc697c7b7207feeebfac69124992010b0aa",
    "org.verapdf:feature-reporting:1.30.4":
        "e9151a396360038ca22c717d384704401d57215c604957c0f4b83f3b550c3cfa",
    "org.verapdf:metadata-fixer:1.30.4":
        "70dcfdff67e2069d37fd424df10914e553010071198171a639c1c5b5d8c5bab8",
    "org.verapdf:parser:1.30.4":
        "79ca3e4dd4b71770ffb65b781cffcae36332ec515fd73cf556755251a0c88b8a",
    "org.verapdf:pdf-model:1.30.4":
        "b90c66938cb51f9519eed39b6af9a6007d142c2a4003d43e0547e33ce52e3f33",
    "org.verapdf:validation-model:1.30.4":
        "a53ff3da76a5c8c460eb7d0fea9673fbb693e53a1f4506b46dfedaec15b79b3d",
    "org.verapdf:verapdf-xmp-core:1.30.4":
        "46846f014e870c7097477ca6cafe30db74fe6d22df3542ca6a65cbf84ac49f73",
    "org.verapdf.apps:apps:1.30.4":
        "6f31aeb72784c4ec145363d339ddd1ad0adf80b1c22a55c8a412b32a2413481b",
    "org.verapdf.apps:cli:1.30.4":
        "c807ead0e7252ed95626ef333f811ae2b9ee6f2ad1b5926321701c843eac50f6",
}


def source_filename(coordinate: str) -> str:
    group, artifact, version = coordinate.split(":")
    return f"{group.replace('.', '_')}--{artifact}-{version}-sources.jar"


def create_archive(source_dir: Path, destination: Path) -> None:
    entries = {}
    index = [
        "veraPDF 1.30.4 source artifacts identified from the Maven coordinates "
        "embedded in the pinned CLI JAR.\n",
        "Each nested source JAR is SHA-256 verified against the digest below.\n\n",
    ]
    for coordinate, expected in sorted(SOURCE_HASHES.items()):
        filename = source_filename(coordinate)
        path = source_dir / filename
        data = path.read_bytes()
        if sha256(data).hexdigest() != expected:
            raise ValueError(f"veraPDF source JAR hash mismatch: {coordinate}")
        with ZipFile(path) as source:
            if source.testzip() is not None:
                raise ValueError(f"Corrupt veraPDF source JAR: {coordinate}")
        group, artifact, version = coordinate.split(":")
        archive_path = (
            f"sources/{group.replace('.', '/')}/{artifact}/{version}/{artifact}-{version}-sources.jar"
        )
        entries[archive_path] = data
        index.append(f"{coordinate}\t{expected}\t{archive_path}\n")

    entries["SOURCE-INDEX.txt"] = "".join(index).encode("utf-8")
    with ZipFile(destination, "w", compression=ZIP_DEFLATED) as result:
        for name, data in sorted(entries.items()):
            info = ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = ZIP_DEFLATED
            result.writestr(info, data)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source_dir", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    create_archive(args.source_dir, args.destination)


if __name__ == "__main__":
    main()
