"""Create offline business or full-instance archives without starting any client."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import zipfile
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path

import tomlkit

from investorch.config import CoreConfig, InstanceError, read_bytes
from investorch.filesystem import within
from investorch.maintenance.archive import verify_backup
from investorch.maintenance.database import copy_pair, file_state, sidecars
from investorch.maintenance.instance import LEGACY_CONFIG
from investorch.maintenance.scope import EXCLUSIONS_FILE, BackupError, exclusions, reservations, safe_path


@dataclass(frozen=True, slots=True)
class HostBackup:
    """The client supplies its own redacted TOML and current job path."""

    safe_config: bytes = field(repr=False)
    background_job_dir: Path
    version: str


def _relative(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        raise BackupError("Backup source escapes the configured root") from None


def _offline_preflight(root: Path) -> list[str]:
    warnings = [
        "This archive is unencrypted; Workspace and Journal content may contain private data or credentials.",
        "Consistency requires all InvestOrch clients and other writers to remain stopped throughout backup.",
    ]
    executable = shutil.which("lsof")
    if executable is None:
        warnings.append("Open-file checks are unavailable on this platform; confirm that all writers are stopped.")
        return warnings
    try:
        result = subprocess.run(
            [executable, "-nP", "-F", "pfan", "+D", str(root)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise BackupError("Cannot check active writers; stop writers and retry the offline backup") from exc
    if result.returncode not in (0, 1):
        raise BackupError("Open-file inspection failed; cannot establish the offline backup precondition")
    process = None
    writable = False
    for line in result.stdout.splitlines():
        if line.startswith("p"):
            process = line[1:]
        elif line.startswith("f"):
            writable = False
        elif line.startswith("a"):
            writable = line[1:] in ("w", "u")
        elif line.startswith("n") and writable and process != str(os.getpid()):
            raise BackupError(f"Process {process} has a writable file open under the root; stop writers before backup")
    if result.stderr.strip():
        warnings.append(
            "Open-file inspection reported incomplete visibility; independently confirm all writers are stopped."
        )
    return warnings


def _snapshot_database(path: Path, scratch: Path) -> tuple[Path, int]:
    # Copy the offline DB/WAL pair first: SQLite mode=ro can still create SHM.
    # All SQLite side effects therefore stay in private scratch, never user state.
    directory = scratch / path.stem
    directory.mkdir()
    source_path = copy_pair(path, directory)
    snapshot = directory / "snapshot.db"
    with (
        closing(sqlite3.connect(source_path.as_uri() + "?mode=ro", uri=True)) as source,
        closing(sqlite3.connect(snapshot)) as destination,
    ):
        source.backup(destination)
        if destination.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise BackupError(f"SQLite integrity check failed: {path.name}")
        schema = destination.execute("PRAGMA user_version").fetchone()[0]
    return snapshot, schema


def _write_entry(archive: zipfile.ZipFile, path: Path, name: str) -> dict:
    safe_path(name)
    info = zipfile.ZipInfo(name)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o100600 << 16
    digest = hashlib.sha256()
    size = 0
    before = file_state(path)
    with path.open("rb") as source, archive.open(info, "w", force_zip64=True) as destination:
        while chunk := source.read(1024 * 1024):
            destination.write(chunk)
            digest.update(chunk)
            size += len(chunk)
    if before != file_state(path):
        raise BackupError(f"Source changed during backup: {name}")
    return dict(path=name, size=size, sha256=digest.hexdigest())


def _inventory(config: CoreConfig, excluded: dict[Path, str], *, full: bool, sensitive: bool):
    """Record source metadata for a second pass before publishing the verified archive."""
    state, root = config.state_dir, config.root
    sources, ignored = {}, {}

    def add(path: Path, *, optional=False, redacted=False) -> None:
        if (path.is_symlink() and not redacted) or (path.exists() and not path.is_file()):
            raise BackupError(f"Required a regular file for {_relative(path, root)}")
        if path.is_file():
            sources[path] = file_state(path.resolve() if redacted else path)
        elif not optional:
            raise BackupError(f"Missing required file {_relative(path, root)}")

    def database(path):
        add(path)
        ignored.update(sidecars(path))

    def visit(directory: Path):
        if directory.is_symlink() or not directory.is_dir():
            raise BackupError("Missing or unsafe archive directory")
        for path in sorted(directory.iterdir()):
            if any(within(path, skip) for skip in excluded):
                continue
            if path.is_symlink():
                ignored[path] = "symlink_not_followed"
            elif path.is_dir():
                visit(path)
            elif path.is_file():
                add(path)
            else:
                ignored[path] = "not_regular"

    add(config.root_config_path)
    database(config.portfolio_db)
    visit(config.workspace_dir)
    if full:
        database(state / "sessions.db")
        add(state / "skills.json")
        add(state / "harness.json", optional=True)
        add(state / EXCLUSIONS_FILE, optional=True)
        add(root / LEGACY_CONFIG, redacted=not sensitive)
        if sensitive:
            add(root / "mcp.toml", optional=True)
        journals = state / "sessions"
        if journals.exists() or journals.is_symlink():
            visit(journals)
    return sources, ignored


def _archive_config(config: CoreConfig, scratch: Path) -> Path:
    """Save included directories where they will be found after a link-free restore."""
    workspace = config.workspace_dir
    document = None
    for key, parent, target in (
        ("paths.workspace", config.root, workspace),
        ("paths.state", config.root, config.state_dir),
        ("backtest.artifact_dir", workspace, config.backtest_artifact_dir),
    ):
        if Path(os.path.abspath(parent / config[key])) == target:
            continue
        if document is None:
            document = tomlkit.parse(config._source.decode("utf-8"))
        section, field = key.split(".")
        if section not in document:
            document[section] = tomlkit.table()
        document[section][field] = _relative(target, parent)
    if document is None:
        return config.root_config_path
    copy = scratch / config.root_config_path.name
    copy.write_text(tomlkit.dumps(document), encoding="utf-8")
    return copy


def _create(
    config: CoreConfig, output: Path, host: HostBackup | None, sensitive: bool, exclude_artifacts: bool
) -> dict:
    root = config.root
    if output.exists() or output.is_symlink():
        raise BackupError("Backup output already exists. Choose a new path.")
    if within(output.resolve(), root):
        raise BackupError("Backup output must be outside the instance root")
    if not root.is_dir() or not output.parent.is_dir():
        raise BackupError("Backup root and output parent must already exist")
    if not config.root_config_path.is_file():
        raise BackupError("Adopt or initialize core.toml before creating a backup")
    full = host is not None
    if sensitive and not full:
        raise BackupError("Only investorch-agent backup create can include private host configuration")
    config.check_current()
    warnings = _offline_preflight(root)
    if sensitive:
        warnings.append("Raw configuration credentials are included in this unencrypted local archive.")
    if not full:
        warnings.insert(
            0, "Core only. Use investorch-agent backup create for sessions, skills, memory and host settings."
        )
    state = config.state_dir
    saved = state / EXCLUSIONS_FILE
    previous = read_bytes(saved, follow_links=False)
    jobs = reservations(config, previous)
    layout = dict(
        state=_relative(state, root),
        workspace=_relative(config.workspace_dir, root),
        portfolio_db=_relative(config.portfolio_db, root),
    )
    databases = {config.portfolio_db}
    if host is not None:
        jobs.add(_relative(host.background_job_dir, config.workspace_dir))
        databases.add(state / "sessions.db")
        layout.update(sessions_db=_relative(state / "sessions.db", root), journals=_relative(state / "sessions", root))
    skip = exclusions(config, jobs, full=full, exclude_artifacts=exclude_artifacts)
    sources, ignored = _inventory(config, skip, full=full, sensitive=sensitive)
    excluded = [dict(path=_relative(path, root), reason=reason) for path, reason in sorted(skip.items())]
    excluded.extend(
        dict(path=_relative(path, root), reason=reason)
        for path, reason in sorted(ignored.items())
        if isinstance(reason, str)
    )
    if not sensitive:
        excluded.append(dict(path="mcp.toml", reason="raw_mcp_config"))
        if full:
            excluded.append(dict(path="investorch.toml:secrets", reason="raw_secrets"))
    manifest = dict(
        format_version=2,
        scope="full" if full else "core",
        application_version=version("investorch"),
        created_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        sensitive_config_included=sensitive,
        artifacts_excluded=exclude_artifacts,
        layout=layout,
        warnings=warnings,
        excluded=excluded,
        files=[],
    )
    if host is not None:
        manifest["harness_version"] = host.version
    with tempfile.TemporaryDirectory(prefix=".investorch-backup-", dir=output.parent) as directory:
        scratch = Path(directory).resolve()
        temporary = scratch / "archive.zip"
        temporary.touch(mode=0o600)
        with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for path in sources:
                source, schema = path, None
                if path in databases:
                    source, schema = _snapshot_database(path, scratch)
                elif path == config.root_config_path:
                    source = _archive_config(config, scratch)
                elif host is not None and path == root / LEGACY_CONFIG and not sensitive:
                    source = scratch / LEGACY_CONFIG
                    source.write_bytes(host.safe_config)
                record = _write_entry(archive, source, _relative(path, root))
                if schema is not None:
                    record["sqlite_schema_version"] = schema
                manifest["files"].append(record)
            archive.writestr("manifest.json", json.dumps(manifest, indent=2) + "\n")
        verify_backup(temporary)
        config.check_current()
        if previous != read_bytes(saved, follow_links=False) or (sources, ignored) != _inventory(
            config, skip, full=full, sensitive=sensitive
        ):
            raise BackupError("Sources changed during backup. Stop writers and retry.")
        with temporary.open("rb") as file:
            os.fsync(file.fileno())
        # Link only the completed private archive, refusing a racing creator.
        os.link(temporary, output)
    return dict(path=str(output), manifest=manifest)


def create_backup(
    config: CoreConfig,
    output: str | Path,
    *,
    host: HostBackup | None = None,
    include_sensitive_config: bool = False,
    exclude_artifacts: bool = False,
) -> dict:
    """Create and verify an offline archive outside the instance, refusing to replace files."""
    try:
        return _create(config, Path(output).expanduser().absolute(), host, include_sensitive_config, exclude_artifacts)
    except InstanceError as exc:
        raise BackupError(str(exc)) from exc
    except (OSError, sqlite3.Error, zipfile.BadZipFile, RecursionError) as exc:
        raise BackupError(f"Backup creation failed ({type(exc).__name__}).") from exc
