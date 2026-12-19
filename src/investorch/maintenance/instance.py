"""Instance lifecycle. Never bootstrap storage during discovery or lookup."""

from __future__ import annotations

import os
import sqlite3
import tempfile
from contextlib import closing, suppress
from pathlib import Path

import tomlkit

from investorch.config import (
    FILENAME,
    FORMAT_VERSION,
    ConfigError,
    CoreConfig,
    InstanceError,
    parse_toml,
    read_bytes,
    resolve_root,
    write_private,
)
from investorch.maintenance.database import inspect_database, uses_wal
from investorch.maintenance.lock import maintenance_lock
from investorch.portfolio import LATEST_SCHEMA_VERSION, PortfolioSchemaError, init_portfolio_storage
from investorch.portfolio.schema import schema_version, validate_schema

LEGACY_CONFIG = "investorch.toml"
DEFAULT_JOB_DIR = ".investorch-processes"


def _legacy_projection(root: Path, source: bytes | None, workspace: str | None, state: str | None) -> CoreConfig:
    if source is None:
        if workspace is None or state is None:
            raise InstanceError("Missing investorch.toml. Confirm both --workspace and --state before adopting data.")
        projected = {"paths": {"workspace": workspace, "state": state}}
    else:
        if workspace is not None or state is not None:
            raise ConfigError("Use the paths declared in investorch.toml. Explicit paths require a missing file.")
        raw = parse_toml(source)
        projected = {k: raw[k] for k in ("paths", "portfolio_tools", "backtest", "cnequity") if k in raw}
        if isinstance(projected.get("cnequity"), dict):
            projected["cnequity"].pop("mcp_cache_tools_list", None)
        # Preserve only a checked relative exclusion. No other execution,
        # connection or credential setting belongs in the new document.
        execution = raw.get("execution", {})
        if not isinstance(execution, dict):
            raise ConfigError("Cannot establish the legacy background directory.")
        jobs = execution.get("background_job_dir", DEFAULT_JOB_DIR)
        if jobs != DEFAULT_JOB_DIR:
            projected["archive_exclusions"] = [jobs]
    return _from_projection(root, projected)


def _from_projection(root: Path, data: dict) -> CoreConfig:
    try:
        encoded = tomlkit.dumps({"format_version": FORMAT_VERSION, **data}).encode("utf-8")
    except (ValueError, TypeError, OverflowError):
        raise ConfigError("Cannot encode the projected business settings.") from None
    return CoreConfig.from_bytes(root, encoded)


def _database_paths(root: Path) -> set[Path]:
    """Count distinct ledger targets without descending into linked directories."""

    def raise_error(error):
        raise error

    result = set()
    for current, directories, names in os.walk(root, followlinks=False, onerror=raise_error):
        if "portfolio.db" in names or "portfolio.db" in directories:
            result.add((Path(current) / "portfolio.db").resolve())
    return result


def _require_files(config: CoreConfig) -> Path:
    db = config.portfolio_db
    if not db.is_file():
        raise InstanceError(
            f"Missing or unsafe database at {db}. Restore a verified backup. Initialization cannot replace it."
        )
    if not config.workspace_dir.is_dir():
        raise InstanceError(
            f"Missing workspace at {config.workspace_dir}. Check the configured paths before continuing."
        )
    # SQLite sidecars live beside the actual ledger.
    return db.resolve()


def open_instance(root: str | Path | None = None) -> CoreConfig:
    config = CoreConfig.load(root)
    if config._source is None:
        if config.root.exists() and any(config.root.iterdir()):
            raise InstanceError("Existing files found. Inspect them with investorch migrate instance --dry-run.")
        raise InstanceError("Instance is not initialized. Run investorch init.")
    path = _require_files(config)
    # A read-only URI cannot turn a mistyped path into a second ledger.
    with inspect_database(path) as db:
        version = schema_version(db)
        if version != LATEST_SCHEMA_VERSION:
            raise InstanceError(f"Portfolio schema v{version} needs investorch migrate portfolio --dry-run.")
        validate_schema(db, version)
    return config


def initialize_instance(
    root: str | Path | None = None,
    *,
    workspace: str | None = None,
    state: str | None = None,
    from_config_only: bool = False,
) -> CoreConfig:
    root = resolve_root(root)
    if from_config_only:
        if not root.is_dir():
            raise InstanceError("A configuration-only instance requires investorch.toml.")
    else:
        # Check the requested paths before creating even a parent directory.
        config = _from_projection(
            root, {"paths": {k: v for k, v in {"workspace": workspace, "state": state}.items() if v is not None}}
        )
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with maintenance_lock(root):
        contents = {p.name for p in root.iterdir()}
        if from_config_only and contents != {LEGACY_CONFIG}:
            raise InstanceError("Use --from-config-only only when the sole existing file is investorch.toml.")
        if read_bytes(root / FILENAME) is not None:
            config = CoreConfig.load(root)
            if (workspace is not None and workspace != config["paths.workspace"]) or (
                state is not None and state != config["paths.state"]
            ):
                raise ConfigError("Existing instance uses different paths. Initialization cannot move data.")
            db = _require_files(config)
            with inspect_database(db) as conn:
                previous = schema_version(conn)
                if previous == 0:
                    raise PortfolioSchemaError("Existing empty database cannot be treated as a new instance.")
            if previous != LATEST_SCHEMA_VERSION:
                init_portfolio_storage(db)
            return open_instance(root)
        legacy = read_bytes(root / LEGACY_CONFIG) if from_config_only else None
        if from_config_only:
            config = _legacy_projection(root, legacy, workspace, state)
        elif contents:
            raise InstanceError(
                "Root is not empty. Check investorch migrate instance --dry-run. No database was created."
            )
        # Prepare a private and fully validated database. Link it in place once
        # and publish the config last. Never remove a pre-existing directory.
        with tempfile.TemporaryDirectory(dir=root, prefix=".init-") as staging:
            prepared = Path(staging) / "portfolio.db"
            prepared.touch(mode=0o600)
            init_portfolio_storage(prepared)
            with closing(sqlite3.connect(prepared.as_uri() + "?mode=ro", uri=True)) as conn:
                validate_schema(conn, LATEST_SCHEMA_VERSION)
            _publish_new(config, prepared, legacy)
        return config


def _publish_new(config: CoreConfig, prepared: Path, legacy: bytes | None) -> None:
    """Roll back only our own empty directories if publication is interrupted."""
    created = {}
    target = config.portfolio_db
    linked = False
    try:
        for leaf in (config.state_dir, config.workspace_dir):
            directory = config.root
            for part in leaf.relative_to(config.root).parts:
                directory /= part
                if directory in created:
                    continue
                directory.mkdir(mode=0o700)
                created[directory] = directory.stat()
        if read_bytes(config.root / LEGACY_CONFIG) != legacy:
            raise ConfigError("Legacy configuration changed during initialization.")
        os.link(prepared, target)
        linked = True
        write_private(config.root_config_path, config._source)
    except BaseException:
        if linked:
            with suppress(OSError):
                if target.samefile(prepared):
                    target.unlink()
        for path, original in reversed(created.items()):
            with suppress(OSError):
                if os.path.samestat(original, path.lstat()):
                    path.rmdir()
        raise


def _inventory(config: CoreConfig) -> dict:
    """Inspect evidence, never opening a WAL database on the source during preflight."""
    from investorch.filesystem import resolve_workspace_path
    from investorch.portfolio.migration import migrate_portfolio

    path = _require_files(config)
    if _database_paths(config.root) != {path}:
        raise InstanceError("More than one possible portfolio.db. Isolate the verified instance before adoption.")
    artifacts = config.backtest_artifact_dir
    workspace = config.workspace_dir
    evidence = {
        "root": str(config.root),
        "config_path": str(config.root_config_path),
        "workspace_dir": str(workspace),
        "state_dir": str(config.state_dir),
        "portfolio_db": str(path),
        "backtest_artifact_dir": str(artifacts),
        "saved_runs": sum(
            1 for p in artifacts.iterdir() if not p.is_symlink() and p.is_dir() and (p / "request.json").is_file()
        )
        if artifacts.is_dir()
        else 0,
        "host_files": {"skills": (workspace / "skills").is_dir(), "memory": (workspace / "MEMORY.md").is_file()},
        "excluded": ["models", "agents", "secrets", "mcp", "sessions", "skills", "execution"],
        "archive_exclusions": list(config.archive_exclusions),
        "settings": config.public(),
    }
    if uses_wal(path):
        return {
            **evidence,
            "safe": False,
            "source_schema_version": None,
            "status": "unknown",
            "reason": "A WAL database cannot be inspected without side effects. Checkpoint offline with its owner and switch to journal_mode=DELETE before adoption.",
        }
    report = migrate_portfolio(path, dry_run=True)
    if report.source_schema_version == 0:
        raise InstanceError("Cannot adopt an uninitialized database.")
    bindings = []
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as connection:
        for portfolio, source in connection.execute(
            "SELECT portfolio_id,strategy_source_path FROM portfolios WHERE strategy_source_path IS NOT NULL ORDER BY portfolio_id"
        ):
            try:
                present = resolve_workspace_path(workspace, source).is_file()
            except (OSError, RuntimeError, ValueError):
                present = False
            bindings.append({"portfolio_id": portfolio, "source_available": present})
    return {
        **evidence,
        "safe": report.safe,
        "reason": report.reason,
        "status": "ready" if report.safe else "blocked",
        "source_schema_version": report.source_schema_version,
        "portfolio_count": report.portfolio_count,
        "ledger_entry_count": report.ledger_entry_count,
        "requires_database_migration": report.source_schema_version != LATEST_SCHEMA_VERSION,
        "bindings": bindings,
    }


def migrate_instance(
    *, root: str | Path | None = None, dry_run: bool = False, workspace: str | None = None, state: str | None = None
) -> dict:
    """Adopt an offline 0.3.x root by publishing only its business settings."""
    directory = resolve_root(root)
    if not directory.is_dir():
        raise InstanceError("No legacy root. For a new instance use investorch init.")
    legacy = directory / LEGACY_CONFIG
    source = read_bytes(legacy)
    if source is not None and set(directory.iterdir()) == {legacy}:
        raise InstanceError(
            "Only investorch.toml is present. Restore missing data or use init --from-config-only for a confirmed new installation."
        )
    proposed = _legacy_projection(directory, source, workspace, state)
    with maintenance_lock(directory):
        if read_bytes(legacy) != source:
            raise ConfigError("Legacy configuration changed. Stop all writers and repeat the preflight.")
        existing = CoreConfig.load(directory)
        if existing._source is not None:
            diff = [
                f"{k}.{name}"
                for k, group in proposed.public().items()
                for name, value in group.items()
                if existing[f"{k}.{name}"] != value
            ]
            if existing.archive_exclusions != proposed.archive_exclusions:
                diff.append("archive_exclusions")
            if diff:
                return {
                    "root": str(directory),
                    "status": "conflict",
                    "safe": False,
                    "diff": sorted(diff),
                    "dry_run": dry_run,
                    "reason": "Conflicting existing settings. Inspect core.toml and keep the current business data.",
                }
        report = _inventory(proposed)
        report.update(dry_run=dry_run, legacy_config=str(legacy) if source is not None else None)
        if not report["safe"]:
            return report
        if existing._source is not None:
            report["status"] = "already_adopted"
        elif not dry_run:
            if read_bytes(legacy) != source:
                raise ConfigError("Legacy configuration changed during preflight.")
            write_private(proposed.root_config_path, proposed._source)
            report["status"] = "adopted"
        return report
