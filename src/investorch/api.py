"""Supported Python entry points. Opening an instance never creates or migrates it."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from investorch.config import ConfigChangedError, ConfigError, CoreConfig, CoreSettings, InstanceError
from investorch.config_schema import (
    BacktestConfig,
    BacktestRuntimeConfig,
    CNEquityConfig,
    PathsConfig,
    PortfolioToolsConfig,
    resolve_under_root,
)
from investorch.maintenance.instance import initialize_instance, open_instance
from investorch.portfolio.migration import MigrationReport, migrate_portfolio


@dataclass(frozen=True, slots=True)
class Core:
    config: CoreConfig
    settings: CoreSettings


def open_core(*, root: str | Path | None = None) -> Core:
    """Resolve and validate an existing instance without starting a client."""
    config = open_instance(root)
    return Core(config, CoreSettings(config))


def init_core(
    *,
    root: str | Path | None = None,
    workspace: str | None = None,
    state: str | None = None,
    from_config_only: bool = False,
) -> Core:
    """Create a fresh instance or validate an existing one. Never replace a missing ledger."""
    config = initialize_instance(root, workspace=workspace, state=state, from_config_only=from_config_only)
    return Core(config, CoreSettings(config))


__all__ = [
    "BacktestConfig",
    "BacktestRuntimeConfig",
    "CNEquityConfig",
    "ConfigChangedError",
    "ConfigError",
    "Core",
    "CoreConfig",
    "CoreSettings",
    "InstanceError",
    "MigrationReport",
    "PathsConfig",
    "PortfolioToolsConfig",
    "init_core",
    "migrate_portfolio",
    "open_core",
    "resolve_under_root",
]
