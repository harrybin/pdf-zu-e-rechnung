"""Collect file hashes and license evidence from a built application bundle."""

import argparse
import hashlib
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from e_rechnung.cii import manifest


def is_notice(path: Path) -> bool:
    name = path.name.lower()
    parts = tuple(part.lower() for part in path.parts)
    if path.suffix.lower() == ".class":
        return False
    return (
        name.startswith(("license", "licence", "copying", "notice", "copyright"))
        or name == "third-party.md"
        or (name == "metadata" and path.parent.name.endswith(".dist-info"))
        or "licenses" in parts
        or "notices" in parts
        or ("maven" in parts and name in ("pom.xml", "pom.properties"))
    )


def inventory(bundle: Path, output: Path) -> None:
    bundle = bundle.resolve(strict=True)
    output = output.resolve()
    if not bundle.is_dir() or output.is_relative_to(bundle):
        raise ValueError("Bundle must be a directory and output must be outside it")

    files = []
    links = []
    notices = []
    validator_found = False
    validator_name = Path(manifest()["tools"]["veraPDF"]["local_path"]).name
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as report:
        for path in sorted(bundle.rglob("*")):
            relative = path.relative_to(bundle)
            if path.is_symlink():
                target = path.resolve(strict=True)
                if not target.is_relative_to(bundle):
                    raise ValueError(f"Bundle symlink escapes its root: {relative}")
                links.append({"path": relative.as_posix(), "target": path.readlink().as_posix()})
            if not path.is_file():
                continue
            with path.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            files.append({"path": relative.as_posix(), "sha256": digest})
            if is_notice(relative):
                name = f"notices/{len(notices):05d}"
                report.write(path, name)
                notices.append({"path": relative.as_posix(), "archive_path": name})
            if path.name == validator_name:
                validator_found = True
                with ZipFile(path) as jar:
                    for entry in jar.infolist():
                        if entry.is_dir() or not is_notice(Path(entry.filename)):
                            continue
                        name = f"notices/{len(notices):05d}"
                        report.writestr(name, jar.read(entry))
                        notices.append({
                            "path": f"{relative.as_posix()}!/{entry.filename}",
                            "archive_path": name,
                        })
        if not files:
            raise ValueError("Bundle contains no files")
        if not validator_found:
            raise ValueError("Expected bundled veraPDF JAR is missing")
        report.writestr(
            "inventory.json",
            json.dumps(
                {"files": files, "links": links, "notices": notices},
                indent=2,
                ensure_ascii=False,
            ),
        )
        report.writestr(
            "INDEX.txt",
            "Evidence only; this archive is not a complete license notice package.\n"
            "Each line maps an archive entry to its original location in the bundle or JAR.\n\n"
            + "".join(f"{item['archive_path']}\t{item['path']}\n" for item in notices),
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    inventory(args.bundle, args.output)


if __name__ == "__main__":
    main()
