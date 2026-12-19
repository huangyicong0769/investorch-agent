"""Verify the two local release archives against their source checkout."""

from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import io
import tarfile
import tomllib
import zipfile
from pathlib import Path

LICENSES = {"LICENSE", "NOTICE", "THIRD_PARTY_NOTICES.md"}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", nargs="?", type=Path, default=Path("dist"))
    folder = parser.parse_args().directory
    project = tomllib.loads(Path("pyproject.toml").read_text())["project"]
    assert project["name"] == "investorch"
    stem = "investorch-" + project["version"]
    (wheel,) = folder.glob("*.whl")
    (source,) = folder.glob("*.tar.gz")
    assert wheel.name == stem + "-py3-none-any.whl" and source.name == stem + ".tar.gz"
    modules = {p.relative_to("src").as_posix(): p.read_bytes() for p in Path("src/investorch").rglob("*.py")}
    assert "investorch/api.py" in modules
    meta = stem + ".dist-info/"
    with zipfile.ZipFile(wheel) as archive:
        names = [entry.filename for entry in archive.infolist() if not entry.is_dir()]
        metadata = {meta + path for path in ("WHEEL", "RECORD", "entry_points.txt", "METADATA")}
        assert len(names) == len(set(names))
        assert set(names) == modules.keys() | metadata | {meta + "licenses/" + name for name in LICENSES}
        for path, body in modules.items():
            assert archive.read(path) == body, path
        for path in LICENSES:
            assert archive.read(meta + "licenses/" + path) == Path(path).read_bytes()
        records = list(csv.reader(io.StringIO(archive.read(meta + "RECORD").decode())))
        assert len(records) == len(names) and {name for name, _, _ in records} == set(names)
        for name, digest, size in records:
            if name == meta + "RECORD":
                assert not digest and not size
                continue
            payload = archive.read(name)
            calculated = base64.urlsafe_b64encode(hashlib.sha256(payload).digest()).decode().rstrip("=")
            assert digest == "sha256=" + calculated and size == str(len(payload)), name
    with tarfile.open(source, "r:gz") as archive:
        files = {member.name.removeprefix(stem + "/"): member for member in archive if member.isfile()}
        assert all((m.isfile() or m.isdir()) and (m.name == stem or m.name.startswith(stem + "/")) for m in archive)
        assert sum(m.isfile() for m in archive) == len(files)
        assert files.keys() == {"src/" + p for p in modules} | LICENSES | {
            "PKG-INFO",
            "pyproject.toml",
            "pyproject.toml.orig",
            "README.md",
        }
        for path, body in modules.items():
            assert archive.extractfile(files["src/" + path]).read() == body, path
        for path in LICENSES | {"README.md"}:
            assert archive.extractfile(files[path]).read() == Path(path).read_bytes()
    for path in (wheel, source):
        print(hashlib.sha256(path.read_bytes()).hexdigest(), path.name)


if __name__ == "__main__":
    main()
