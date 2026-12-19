"""Instance lifecycle. Never bootstrap storage during discovery or lookup."""

from __future__ import annotations

import os
import sqlite3
import tempfile
from contextlib import closing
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


def _database_paths(root: Path) -> list[Path]:
    """Find possible old databases without choosing a winner or following links."""

    def raise_error(error):
        raise error

    result = []
    for current, directories, names in os.walk(root, followlinks=False, onerror=raise_error):
        if "portfolio.db" in names or "portfolio.db" in directories:
            result.append(Path(current) / "portfolio.db")
    return result


def _require_files(config: CoreConfig) -> Path:
    db = config.portfolio_db
    if not db.is_file() or db.is_symlink():
        raise InstanceError(
            f"Missing or unsafe database at {db}. Restore a verified backup. Initialization cannot replace it."
        )
    if not config.workspace_dir.is_dir():
        raise InstanceError(
            f"Missing workspace at {config.workspace_dir}. Check the configured paths before continuing."
        )
    return db


def open_instance(root: str | Path | None = None) -> CoreConfig:
    config = CoreConfig.load(root)
    if config._source is None:
        if config.root.exists() and any(config.root.iterdir()):
            raise InstanceError("Existing files found. Inspect them with investorch migrate instance --dry-run.")
        raise InstanceError("Instance is not initialized. Run investorch init.")
    path = _require_files(config)
    # A read-only URI cannot turn a mistyped path into a second ledger.
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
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
        if read_bytes(root / FILENAME) is not None:
            config = CoreConfig.load(root)
            if (workspace is not None and workspace != config["paths.workspace"]) or (
                state is not None and state != config["paths.state"]
            ):
                raise ConfigError("Existing instance uses different paths. Initialization cannot move data.")
            db = _require_files(config)
            with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
                previous = schema_version(conn)
                if previous == 0:
                    raise PortfolioSchemaError("Existing empty database cannot be treated as a new instance.")
            if previous != LATEST_SCHEMA_VERSION:
                init_portfolio_storage(db)
            return open_instance(root)
        contents = {p.name for p in root.iterdir()}
        if from_config_only:
            if contents != {LEGACY_CONFIG}:
                raise InstanceError("Use --from-config-only only when the sole existing file is investorch.toml.")
            config = _legacy_projection(root, read_bytes(root / LEGACY_CONFIG), workspace, state)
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
            config.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            config.workspace_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.link(prepared, config.portfolio_db)
            try:
                write_private(config.root_config_path, config._source)
            except BaseException:
                if config.portfolio_db.samefile(prepared):
                    config.portfolio_db.unlink()
                raise
        return config
