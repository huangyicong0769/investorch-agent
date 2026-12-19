"""Keep reserved host paths out of business archives without reading host settings."""

from __future__ import annotations

import json
import unicodedata
from pathlib import Path, PurePosixPath

from investorch.config import CoreConfig, read_bytes, write_private
from investorch.maintenance.instance import DEFAULT_JOB_DIR
from investorch.maintenance.lock import maintenance_lock

EXCLUSIONS_FILE = "workspace-exclusions.json"


class BackupError(ValueError):
    """A preflight, archive or recovery invariant failed."""


def safe_path(value: object) -> str:
    if (
        not isinstance(value, str)
        or not value
        or "\\" in value
        or ":" in value
        or "\0" in value
        or PurePosixPath(value).is_absolute()
        or any(part in ("", ".", "..") for part in value.split("/"))
    ):
        raise BackupError("Unsafe archive path")
    return value


def identity(value: str) -> str:
    """Compare conservatively across case and Unicode normalization conventions."""
    return unicodedata.normalize("NFC", value).casefold()


def within(path: Path, parent: Path) -> bool:
    return PurePosixPath(identity(str(path))).is_relative_to(identity(str(parent)))


def _overlap(a: Path, b: Path) -> bool:
    return within(a, b) or within(b, a)


def _validate(config: CoreConfig, value: str) -> Path:
    workspace = config.workspace_dir
    path = workspace / safe_path(value)
    if (
        not value.strip()
        or path.resolve() != path
        or (path.exists() and not path.is_dir())
        or any(
            _overlap(path, reserved)
            for reserved in (workspace / "skills", workspace / "MEMORY.md", config.backtest_artifact_dir)
        )
    ):
        raise BackupError("A background directory is unsafe or overlaps Skills, memory or backtest results.")
    return path


def reservations(config: CoreConfig, raw: bytes | None) -> set[str]:
    if raw is None:
        return set()
    try:
        values = json.loads(raw)
    except (ValueError, RecursionError) as error:
        raise BackupError("Invalid workspace exclusion list") from error
    if not isinstance(values, list):
        raise BackupError("Invalid workspace exclusion list")
    for value in values:
        _validate(config, value)
    return set(values)


def reserve_workspace_path(config: CoreConfig, value: str) -> None:
    """Remember a private job directory, including paths from earlier client settings."""
    _validate(config, value)
    with maintenance_lock(config.root):
        config.check_current()
        if not config.root_config_path.is_file() or not config.portfolio_db.is_file():
            raise BackupError("Initialize or adopt the business instance before reserving paths.")
        path = config.state_dir / EXCLUSIONS_FILE
        current = reservations(config, read_bytes(path))
        if value not in current and value != DEFAULT_JOB_DIR:
            write_private(path, (json.dumps(sorted(current | {value})) + "\n").encode(), replace=path.exists())


def exclusions(config: CoreConfig, jobs: set[str], *, full: bool, exclude_artifacts: bool) -> dict[Path, str]:
    """Derive the same path boundaries for creation and verification."""
    workspace, state = config.workspace_dir, config.state_dir
    artifacts = config.backtest_artifact_dir
    skills, memory = workspace / "skills", workspace / "MEMORY.md"
    sensitive = {
        config.rqalpha_bundle_dir: "downloaded_market_data",
        config.cnequity_config_path: "optional_data_configuration",
    }
    if any(_overlap(artifacts, path) for path in (skills, memory)) or any(
        within(workspace, path)
        or _overlap(path, artifacts)
        or _overlap(path, skills)
        or _overlap(path, memory)
        or _overlap(path, state)
        or any(_overlap(path, config.root / leaf) for leaf in ("core.toml", "investorch.toml", "mcp.toml"))
        for path in sensitive
    ):
        raise BackupError("Reserved data, storage or backtest paths overlap. Resolve the conflict before backup.")
    excluded = {
        **sensitive,
        state / "logs": "logs",
        state / "migration-archives": "retain_migration_archives_separately",
    }
    for value in {DEFAULT_JOB_DIR, *config.archive_exclusions, *jobs}:
        excluded[_validate(config, value)] = "transient_jobs"
    if exclude_artifacts:
        excluded[artifacts] = "artifacts_requested"
    if not full:
        for path in (
            skills,
            memory,
            state / "sessions.db",
            state / "sessions",
            state / "skills.json",
            state / "harness.json",
            state / EXCLUSIONS_FILE,
            config.root / "investorch.toml",
        ):
            excluded[path] = "host_state"
    return excluded
