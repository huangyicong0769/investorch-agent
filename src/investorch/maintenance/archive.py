"""Verify both offline ZIP generations and recover a separate instance."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
import tempfile
import zipfile
from contextlib import closing, nullcontext
from pathlib import Path, PurePosixPath

from investorch.config import FILENAME, ConfigError, CoreConfig
from investorch.filesystem import identity, within
from investorch.maintenance.instance import LEGACY_CONFIG
from investorch.maintenance.scope import (
    EXCLUSIONS_FILE,
    BackupError,
    exclusions,
    reservations,
    safe_path,
)
from investorch.portfolio import LATEST_SCHEMA_VERSION, PortfolioStorageError
from investorch.portfolio.schema import validate_schema


def _check_names(archive):
    names = set()
    for member in archive.infolist():
        name = identity(safe_path(member.filename))
        if member.orig_filename != member.filename or name in names:
            raise BackupError("Archive contains duplicate or ambiguous entry names")
        mode = member.external_attr >> 16
        if member.is_dir() or stat.S_IFMT(mode) not in (0, stat.S_IFREG):
            raise BackupError("Only regular files are supported in backups")
        names.add(name)
    if "manifest.json" not in archive.namelist():
        raise BackupError("Archive is missing manifest.json")
    for name in names:
        if any(str(parent) in names for parent in PurePosixPath(name).parents):
            raise BackupError("An archive file is also used as a directory")


def _layout(manifest: dict) -> tuple[dict, str]:
    version = manifest.get("format_version")
    if type(version) is not int or version not in (1, 2):
        raise BackupError("Unsupported or invalid backup manifest")
    if any(type(manifest.get(flag)) is not bool for flag in ("sensitive_config_included", "artifacts_excluded")):
        raise BackupError("Manifest configuration and artifact flags must be booleans")
    scope = manifest.get("scope")
    if version == 1:
        if "scope" in manifest:
            raise BackupError("A v1 archive cannot declare a backup scope")
        scope = "full"
    if scope not in ("core", "full") or (scope == "core" and manifest["sensitive_config_included"]):
        raise BackupError("Unknown or inconsistent backup scope")
    layout = manifest.get("layout")
    expected = {"workspace", "state", "portfolio_db"}
    if scope == "full":
        expected.update(("sessions_db", "journals"))
    if not isinstance(layout, dict) or set(layout) != expected:
        raise BackupError("Manifest recovery layout is invalid")
    for value in layout.values():
        safe_path(value)
    state, workspace = map(PurePosixPath, (layout["state"], layout["workspace"]))
    if within(workspace, state) or within(state, workspace):
        raise BackupError("Overlapping storage and workspace paths")
    if layout["portfolio_db"] != str(state / "portfolio.db") or (
        scope == "full"
        and (layout["sessions_db"] != str(state / "sessions.db") or layout["journals"] != str(state / "sessions"))
    ):
        raise BackupError("Inconsistent recovery paths")
    return layout, scope


def _validate_scope(manifest, archive, root: Path, layout, scope):
    """Confirm required members, config layout and known owner boundaries."""
    if manifest["format_version"] == 1:
        return
    required = {FILENAME, layout["portfolio_db"]}
    state = layout["state"]
    if scope == "full":
        required.update((LEGACY_CONFIG, layout["sessions_db"], state + "/skills.json"))
    names = set(archive.namelist())
    if not required <= names:
        raise BackupError("A required configuration, database or registry is missing")
    config = CoreConfig.from_bytes(root, archive.read(FILENAME))
    if config.workspace_dir != root / layout["workspace"] or config.state_dir != root / state:
        raise BackupError("Business configuration disagrees with the archive layout")
    allowed = required | {"manifest.json"}
    if scope == "full":
        allowed.update({state + "/harness.json", state + "/" + EXCLUSIONS_FILE})
        if manifest["sensitive_config_included"]:
            allowed.add("mcp.toml")
    saved = state + "/" + EXCLUSIONS_FILE
    jobs = reservations(config, archive.read(saved) if scope == "full" and saved in names else None)
    reserved = exclusions(config, jobs, full=scope == "full", exclude_artifacts=manifest["artifacts_excluded"])
    for name in names - allowed:
        path = root / name
        if scope == "full" and path.is_relative_to(root / layout["journals"]):
            continue
        if not path.is_relative_to(config.workspace_dir) or any(within(path, skip) for skip in reserved):
            raise BackupError("A file falls outside the declared scope")
    if not manifest["sensitive_config_included"] and scope == "full":
        from investorch.config import parse_toml

        if parse_toml(archive.read(LEGACY_CONFIG)).get("secrets"):
            raise BackupError("A redacted backup must not include model credentials")


def _verify_record(archive, record: dict, name: str, target: Path | None, *, database: bool):
    if type(record.get("size")) is not int or record["size"] < 0 or record["size"] != archive.getinfo(name).file_size:
        raise BackupError("Invalid file size in manifest")
    if target is not None:
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    digest = hashlib.sha256()
    header = b""
    size = 0
    with archive.open(name) as stream, target.open("xb") if target else nullcontext() as output:
        if target:
            target.chmod(0o600)
        while chunk := stream.read(1024 * 1024):
            if not header:
                header = chunk[:100]
            digest.update(chunk)
            size += len(chunk)
            if output is not None:
                output.write(chunk)
    if size != record["size"] or digest.hexdigest() != record.get("sha256"):
        raise BackupError("Archive size or SHA-256 mismatch")
    schema = record.get("sqlite_schema_version")
    if (database or "sqlite_schema_version" in record) and (
        type(schema) is not int
        or len(header) < 100
        or header[:16] != b"SQLite format 3\0"
        or int.from_bytes(header[60:64], "big") != schema
    ):
        raise BackupError("SQLite schema version does not match manifest")


def _read(path: Path, scratch: Path, *, restoring: bool) -> dict:
    """Hash the same bytes used for restoration, never extract an unchecked path."""
    try:
        with zipfile.ZipFile(path) as archive:
            _check_names(archive)
            manifest = json.loads(archive.read("manifest.json"))
            if not isinstance(manifest, dict) or not isinstance(manifest.get("files"), list):
                raise BackupError("Invalid backup manifest")
            layout, scope = _layout(manifest)
            _validate_scope(manifest, archive, scratch, layout, scope)
            names = set(archive.namelist())
            expected = {"manifest.json"}
            databases = {layout["portfolio_db"], layout.get("sessions_db")}
            for record in manifest["files"]:
                if not isinstance(record, dict):
                    raise BackupError("Invalid manifest record")
                name = safe_path(record.get("path"))
                if name in expected or name not in names:
                    raise BackupError("Duplicate or missing backup member")
                expected.add(name)
                check_db = manifest["format_version"] == 2 and name in databases
                target = scratch / name if restoring or check_db else None
                _verify_record(archive, record, name, target, database=check_db)
                if check_db:
                    with closing(sqlite3.connect(target.as_uri() + "?mode=ro&immutable=1", uri=True)) as connection:
                        if name == layout["portfolio_db"]:
                            if record["sqlite_schema_version"] != LATEST_SCHEMA_VERSION:
                                raise BackupError("Unexpected portfolio database schema")
                            validate_schema(connection, LATEST_SCHEMA_VERSION)
                        elif connection.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                            raise BackupError("Invalid session database")
            if names != expected:
                raise BackupError("Archive contains unlisted files")
            if restoring:
                for key in ("workspace", "state", "journals"):
                    if key in layout:
                        (scratch / layout[key]).mkdir(mode=0o700, parents=True, exist_ok=True)
            return manifest
    except (
        ConfigError,
        OSError,
        sqlite3.Error,
        PortfolioStorageError,
        zipfile.BadZipFile,
        json.JSONDecodeError,
        UnicodeDecodeError,
        RuntimeError,
        RecursionError,
        OverflowError,
    ) as exc:
        raise BackupError(f"Backup validation failed ({type(exc).__name__}).") from exc


def verify_backup(path: str | Path) -> dict:
    """Verify the layout, members, sizes, checksums and database headers offline."""
    with tempfile.TemporaryDirectory(prefix="investorch-verify-") as directory:
        return _read(Path(path), Path(directory).resolve(), restoring=False)


def restore_backup(path: str | Path, destination: str | Path) -> dict:
    """Restore into a new or empty directory, leaving the archive and original root alone."""
    dest = Path(destination).expanduser().absolute()
    if dest.is_symlink() or (dest.exists() and (not dest.is_dir() or any(dest.iterdir()))):
        raise BackupError("A new or empty destination directory is required")
    if not dest.parent.is_dir():
        raise BackupError("The destination parent must already exist")
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".investorch-restore-") as temp:
        staging = Path(temp).resolve() / "instance"
        staging.mkdir(mode=0o700)
        manifest = _read(Path(path), staging, restoring=True)
        if dest.is_symlink() or (dest.exists() and (not dest.is_dir() or any(dest.iterdir()))):
            raise BackupError("The restore destination changed")
        os.rename(staging, dest)
        return manifest
