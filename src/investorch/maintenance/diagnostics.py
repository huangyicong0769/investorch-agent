"""Offline business checks. Never start, migrate or repair an instance here."""

import importlib.util
import os
import platform
import sqlite3
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from investorch.config import ConfigError, CoreConfig, resolve_root
from investorch.maintenance.database import uses_wal
from investorch.portfolio import LATEST_SCHEMA_VERSION, PortfolioStorageError
from investorch.portfolio.migration import migrate_portfolio


def doctor_exit_code(checks: list[dict]) -> int:
    if any(check["status"] == "error" for check in checks):
        return 2
    return int(any(check["status"] in ("warning", "unknown") for check in checks))


def doctor_checks(root: str | Path | None = None, upgrade: bool = False) -> list[dict]:
    checks = []
    now = datetime.now(UTC).isoformat()

    def add(code, status, summary, detail="", remediation="", **metrics):
        checks.append(
            dict(
                code=code,
                status=status,
                summary=summary,
                detail=detail,
                remediation=remediation,
                checked_at=now,
                **metrics,
            )
        )

    try:
        release = version("investorch")
    except PackageNotFoundError:
        release = "unknown"
    add(
        "package",
        "ok" if release != "unknown" else "warning",
        f"InvestOrch {release}",
        f"Python {platform.python_version()}",
    )
    try:
        directory = resolve_root(root)
        config = CoreConfig.load(directory)
        new = not directory.exists() or not any(directory.iterdir())
        if config._source is None:
            add(
                "config",
                "warning" if new else "error",
                "Empty instance" if new else "Existing files without a Core configuration",
                remediation="Run investorch init."
                if new
                else "Inspect investorch migrate instance --dry-run or restore core.toml.",
            )
            config = None
        else:
            add("config", "ok", "Business settings are valid", path=str(config.root_config_path))
    except (OSError, ConfigError, RuntimeError, ValueError):
        add(
            "config",
            "error",
            "Invalid instance path or core.toml",
            remediation="Check path containment and the business configuration schema.",
        )
        config = None
    if config is None:
        for name in ("filesystem", "portfolio_schema", "rqalpha", "cnequity"):
            add(name, "unknown", "Business paths are unavailable")
    else:
        bad = [
            name
            for name, path in (("root", directory), ("workspace", config.workspace_dir), ("state", config.state_dir))
            if not path.is_dir() or not os.access(path, os.R_OK | os.W_OK | os.X_OK)
        ]
        add("filesystem", "error" if bad else "ok", "Local directory accessibility", inaccessible=bad)
        _portfolio(config.portfolio_db, add)
        _dependencies(config, add)
    if upgrade:
        status = doctor_exit_code(checks)
        add(
            "upgrade",
            ("ok", "warning", "error")[status],
            ("Local checks passed", "Review warnings before upgrading", "Upgrade blocked by errors")[status],
            "No state was changed or remote connections tested.",
            "Stop all writers and verify a separate backup before switching versions.",
        )
    return checks


def _portfolio(path, add):
    if not path.is_file():
        add(
            "portfolio_schema",
            "error",
            "Missing or unsafe portfolio.db",
            remediation="Restore the verified ledger. Do not reinitialize.",
            path=str(path),
        )
        return
    try:
        path = path.resolve()
        if uses_wal(path):
            add(
                "portfolio_schema",
                "unknown",
                "WAL database check skipped",
                "Opening SQLite may change sidecars.",
                remediation="Inspect a consistent offline snapshot.",
            )
            return
        report = migrate_portfolio(path, dry_run=True)
        source = report.source_schema_version
        safe = report.safe and source != 0
        add(
            "portfolio_schema",
            "error" if not safe else "ok" if source == LATEST_SCHEMA_VERSION else "warning",
            f"Portfolio schema v{source}" if safe else "Portfolio migration blocked",
            report.reason or report.validation_summary,
            "Stop legacy deployments or restore a verified copy."
            if not safe
            else "Back up offline and run investorch migrate portfolio."
            if source != LATEST_SCHEMA_VERSION
            else "",
            source_schema_version=source,
            target_schema_version=report.target_schema_version,
            safe=safe,
            portfolio_count=report.portfolio_count,
            ledger_entry_count=report.ledger_entry_count,
        )
    except (PortfolioStorageError, OSError, sqlite3.Error, ValueError):
        add(
            "portfolio_schema",
            "error",
            "Cannot validate portfolio.db",
            remediation="Preserve the source and inspect a verified offline copy.",
        )


def _dependencies(config, add):
    available = importlib.util.find_spec("rqalpha") is not None
    bundle = config.rqalpha_bundle_dir
    try:
        present = bundle.is_dir() and any(bundle.iterdir())
        add(
            "rqalpha",
            "unknown" if available and present else "warning",
            "RQAlpha and local bundle present" if available and present else "RQAlpha dependency or bundle is missing",
            "Bundle existence only. Market coverage has not been validated.",
            "Use investorch backtest inspect to check local bars."
            if present
            else "Prepare a supported local bundle before running a backtest.",
            dependency_available=available,
            bundle_present=present,
        )
    except OSError:
        add("rqalpha", "error", "RQAlpha bundle cannot be read", remediation="Check directory permissions.")
    if not config["backtest.use_cnequity"]:
        add("cnequity", "disabled", "CNEquity is disabled")
    else:
        available = importlib.util.find_spec("cnequity") is not None
        present = config.cnequity_config_path.is_file()
        add(
            "cnequity",
            "unknown" if available and present else "warning",
            "CNEquity configured. Connectivity untested."
            if available and present
            else "CNEquity dependency or configuration is missing",
            dependency_available=available,
            config_present=present,
        )
