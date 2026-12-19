"""Inspect a Portfolio database without creating SQLite sidecars in the instance."""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
from contextlib import closing, contextmanager, nullcontext
from pathlib import Path

from investorch.config import InstanceError


def uses_wal(path: Path) -> bool:
    with path.open("rb") as stream:
        header = stream.read(20)
    return header[18:20] == b"\x02\x02" or path.with_name(path.name + "-wal").exists()


def file_state(path: Path) -> tuple[int, int, int, int]:
    stat = path.lstat()
    return stat.st_size, stat.st_mtime_ns, stat.st_ino, stat.st_ctime_ns


def sidecars(path: Path) -> dict[Path, tuple[int, int, int, int]]:
    result = {}
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = path.with_name(path.name + suffix)
        if sidecar.is_symlink() or (sidecar.exists() and not sidecar.is_file()):
            raise InstanceError("Unsafe SQLite sidecar")
        if sidecar.is_file():
            if suffix == "-journal" and sidecar.stat().st_size:
                raise InstanceError("Unresolved SQLite journal. Check the database offline.")
            result[sidecar] = file_state(sidecar)
    return result


def copy_pair(path: Path, directory: Path) -> Path:
    """Copy an offline database and committed WAL together, checking for source changes."""
    before = {path: file_state(path), **sidecars(path)}
    destination = directory / "source.db"
    shutil.copyfile(path, destination)
    wal = path.with_name(path.name + "-wal")
    if wal in before:
        shutil.copyfile(wal, directory / "source.db-wal")
    if before != {path: file_state(path), **sidecars(path)}:
        raise InstanceError("SQLite state changed during inspection. Stop all writers and retry.")
    return destination


@contextmanager
def inspect_database(path: Path):
    # mode=ro may create SHM on a WAL source. immutable=1 alone ignores
    # committed WAL frames, so only read a checked private copy in this case.
    use_copy = uses_wal(path)
    if not use_copy:
        sidecars(path)
    with tempfile.TemporaryDirectory(prefix="investorch-read-") if use_copy else nullcontext() as directory:
        source = copy_pair(path, Path(directory).resolve()) if directory else path
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as connection:
            connection.execute("BEGIN")
            yield connection
