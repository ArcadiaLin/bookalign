"""Check file inputs and destinations before a build or a billable request."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

type PathArg = str | Path | None


def _identity(path: Path):
    try:
        stat = path.stat()
    except FileNotFoundError:
        return path
    # A different name can be a hard link to the same input file.
    return (stat.st_dev, stat.st_ino) if stat.st_ino else path


def check_outputs(
    inputs: Iterable[PathArg], outputs: Iterable[PathArg], *, directories: Iterable[PathArg] = (),
) -> None:
    """Reject aliases and file/directory conflicts without creating any artifacts."""
    files = {Path(p).resolve() for p in inputs if p is not None}
    used = {_identity(p) for p in files}
    folders = {Path(p).resolve() for p in directories if p is not None}
    for output in outputs:
        if output is None:
            continue
        path = Path(output).resolve()
        if path.is_dir():
            raise ValueError("An output file points to an existing directory")
        identity = _identity(path)
        if identity in used:
            raise ValueError("All output files must be distinct and must not overwrite inputs")
        used.add(identity)
        files.add(path)
        folders.add(path.parent)
    for folder in folders:
        for parent in (folder, *folder.parents):
            if parent in files or parent.is_file():
                raise ValueError("An output directory conflicts with a file")
            if parent.is_dir():
                break
