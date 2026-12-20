"""Collect licenses and metadata for pinned runtime Python distributions."""

import argparse
import tomllib
from hashlib import sha256
from importlib import metadata
from pathlib import Path, PurePosixPath
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name


def is_notice(path: PurePosixPath) -> bool:
    name = path.name.lower()
    parts = tuple(part.lower() for part in path.parts)
    return (
        name.startswith(("license", "licence", "copying", "notice", "copyright"))
        or name == "third-party.md"
        or (name == "metadata" and any(part.endswith(".dist-info") for part in parts))
        or "licenses" in parts
        or "notices" in parts
    )


def runtime_distributions(project_root: Path, installed=None):
    with (project_root / "pyproject.toml").open("rb") as stream:
        project = tomllib.load(stream)["project"]
    distributions = list(metadata.distributions() if installed is None else installed)
    by_name = {}
    for dist in distributions:
        name = dist.metadata.get("Name")
        if not name:
            continue
        key = canonicalize_name(name)
        if key in by_name:
            raise ValueError(f"Multiple installed versions of runtime distribution: {name}")
        by_name[key] = dist

    pending = []
    for specifier in project["dependencies"]:
        requirement = Requirement(specifier)
        pending.append((canonicalize_name(requirement.name), requirement.extras))
    selected = {}
    visited = set()
    while pending:
        name, extras = pending.pop()
        dist = by_name.get(name)
        if dist is None:
            raise ValueError(f"Runtime dependency is not installed: {name}")
        selected[name] = dist
        for extra in extras or {""}:
            key = (name, extra)
            if key in visited:
                continue
            visited.add(key)
            for specifier in dist.requires or ():
                requirement = Requirement(specifier)
                if requirement.marker and not requirement.marker.evaluate({"extra": extra}):
                    continue
                pending.append((
                    canonicalize_name(requirement.name),
                    requirement.extras,
                ))
    return selected


def collect_notices(project_root: Path, output: Path, installed=None) -> None:
    selected = runtime_distributions(project_root, installed)
    entries = {}
    index = []
    for name, dist in sorted(selected.items()):
        version = dist.version
        files = dist.files
        if files is None:
            raise ValueError(f"Installed file inventory is missing for {name}=={version}")
        root = Path(dist.locate_file("")).resolve(strict=True)
        found_metadata = False
        for file in files:
            relative = PurePosixPath(str(file))
            if relative.is_absolute() or ".." in relative.parts or not is_notice(relative):
                continue
            source = Path(dist.locate_file(file))
            if not source.is_file():
                continue
            resolved = source.resolve(strict=True)
            if not resolved.is_relative_to(root):
                raise ValueError(f"Runtime license path escapes its distribution: {relative}")
            archive_path = PurePosixPath(
                "python", name, version, *relative.parts
            ).as_posix()
            if archive_path in entries:
                raise ValueError(f"Duplicate runtime license path: {archive_path}")
            data = resolved.read_bytes()
            entries[archive_path] = data
            if relative.name.lower() == "metadata" and relative.parent.name.endswith(".dist-info"):
                found_metadata = True
            index.append(f"{archive_path}\t{sha256(data).hexdigest()}\n")
        if not found_metadata:
            raise ValueError(f"Runtime distribution metadata was not collected: {name}=={version}")

    if not entries:
        raise ValueError("No runtime Python license evidence was collected")
    entries["INDEX.txt"] = (
        "License files and installed distribution metadata for the resolved "
        "runtime dependency graph.\n"
        "Metadata records package-reported license fields; those fields are not "
        "a legal determination.\n\n"
        + "".join(index)
    ).encode("utf-8")
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
        for name, data in sorted(entries.items()):
            info = ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = ZIP_DEFLATED
            archive.writestr(info, data)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project_root", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    collect_notices(args.project_root.resolve(strict=True), args.output)


if __name__ == "__main__":
    main()
