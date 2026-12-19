"""Supported Python entry points. Opening an instance never creates or migrates it."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from investorch.application.backtests import BacktestOperations
from investorch.application.portfolios import (
    PortfolioAlreadyActiveError,
    PortfolioAlreadyArchivedError,
    PortfolioAlreadyInitializedError,
    PortfolioArchivedError,
    PortfolioCorrectionError,
    PortfolioMutationResult,
    PortfolioOperationError,
    PortfolioOperations,
    PortfolioSequenceRetryExhaustedError,
    PortfolioTransferCurrencyError,
)
from investorch.backtest.errors import BacktestDataError, BacktestStrategyError, unwrap_backtest_error
from investorch.backtest.parameters import BacktestOverrides
from investorch.config import ConfigChangedError, ConfigError, CoreConfig, CoreSettings, InstanceError
from investorch.config_schema import (
    BacktestConfig,
    BacktestRuntimeConfig,
    CNEquityConfig,
    PathsConfig,
    PortfolioToolsConfig,
    resolve_under_root,
)
from investorch.maintenance.archive import restore_backup, verify_backup
from investorch.maintenance.backup import HostBackup, create_backup
from investorch.maintenance.diagnostics import doctor_checks, doctor_exit_code
from investorch.maintenance.instance import initialize_instance, migrate_instance, open_instance
from investorch.maintenance.scope import BackupError, reserve_workspace_path
from investorch.portfolio import (
    LATEST_SCHEMA_VERSION,
    Broker,
    BrokerAccount,
    CashAdjustment,
    CashFlow,
    CashTransfer,
    CurrencyMismatchError,
    HoldingState,
    Income,
    InstrumentId,
    InsufficientPositionError,
    InvalidLedgerError,
    InvalidVoidError,
    LedgerEntry,
    LedgerEntryType,
    LegacyLiveDeploymentActiveError,
    LegacyPortfolioMigrationRequiredError,
    OpeningCash,
    OpeningPosition,
    Portfolio,
    PortfolioAccountState,
    PortfolioAlreadyExistsError,
    PortfolioConflictError,
    PortfolioDataError,
    PortfolioDomainError,
    PortfolioNotFoundError,
    PortfolioSchemaError,
    PortfolioSequenceConflictError,
    PortfolioState,
    PortfolioStateWithAttribution,
    PortfolioStatus,
    PortfolioStorageError,
    PositionAdjustment,
    PositionTransfer,
    StrategyBinding,
    Trade,
    TradeSide,
    TransferDirection,
    UnsupportedPortfolioSchemaError,
    Void,
    append_ledger_operation,
    create_broker,
    create_broker_account,
    create_portfolio,
    get_broker,
    get_broker_account,
    get_broker_account_portfolio_state,
    get_portfolio,
    get_portfolio_state,
    get_portfolio_state_with_attribution,
    init_portfolio_storage,
    list_broker_accounts,
    list_brokers,
    list_ledger_entries,
    list_portfolios,
    project_portfolio,
    project_portfolio_with_attribution,
    rebuild_portfolio_projection,
    update_portfolio_metadata,
)
from investorch.portfolio.domain import LedgerPayload
from investorch.portfolio.migration import MigrationReport, migrate_portfolio
from investorch.portfolio_presentation import (
    serialize_ledger_entry,
    serialize_portfolio,
    serialize_portfolio_state,
    serialize_portfolio_summary,
)


@dataclass(frozen=True, slots=True)
class Core:
    config: CoreConfig
    settings: CoreSettings
    portfolios: PortfolioOperations
    backtests: BacktestOperations


def open_core(*, root: str | Path | None = None) -> Core:
    """Resolve and validate an existing instance without starting a client."""
    config = open_instance(root)
    return Core(config, CoreSettings(config), PortfolioOperations(config=config), BacktestOperations(config=config))


def init_core(
    *,
    root: str | Path | None = None,
    workspace: str | None = None,
    state: str | None = None,
    from_config_only: bool = False,
) -> Core:
    """Create a fresh instance or validate an existing one. Never replace a missing ledger."""
    config = initialize_instance(root, workspace=workspace, state=state, from_config_only=from_config_only)
    return Core(config, CoreSettings(config), PortfolioOperations(config=config), BacktestOperations(config=config))


__all__ = [
    "LATEST_SCHEMA_VERSION",
    "BacktestConfig",
    "BacktestDataError",
    "BacktestOperations",
    "BacktestOverrides",
    "BacktestRuntimeConfig",
    "BacktestStrategyError",
    "BackupError",
    "Broker",
    "BrokerAccount",
    "CNEquityConfig",
    "CashAdjustment",
    "CashFlow",
    "CashTransfer",
    "ConfigChangedError",
    "ConfigError",
    "Core",
    "CoreConfig",
    "CoreSettings",
    "CurrencyMismatchError",
    "HoldingState",
    "HostBackup",
    "Income",
    "InstanceError",
    "InstrumentId",
    "InsufficientPositionError",
    "InvalidLedgerError",
    "InvalidVoidError",
    "LedgerEntry",
    "LedgerEntryType",
    "LedgerPayload",
    "LegacyLiveDeploymentActiveError",
    "LegacyPortfolioMigrationRequiredError",
    "MigrationReport",
    "OpeningCash",
    "OpeningPosition",
    "PathsConfig",
    "Portfolio",
    "PortfolioAccountState",
    "PortfolioAlreadyActiveError",
    "PortfolioAlreadyArchivedError",
    "PortfolioAlreadyExistsError",
    "PortfolioAlreadyInitializedError",
    "PortfolioArchivedError",
    "PortfolioConflictError",
    "PortfolioCorrectionError",
    "PortfolioDataError",
    "PortfolioDomainError",
    "PortfolioMutationResult",
    "PortfolioNotFoundError",
    "PortfolioOperationError",
    "PortfolioOperations",
    "PortfolioSchemaError",
    "PortfolioSequenceConflictError",
    "PortfolioSequenceRetryExhaustedError",
    "PortfolioState",
    "PortfolioStateWithAttribution",
    "PortfolioStatus",
    "PortfolioStorageError",
    "PortfolioToolsConfig",
    "PortfolioTransferCurrencyError",
    "PositionAdjustment",
    "PositionTransfer",
    "StrategyBinding",
    "Trade",
    "TradeSide",
    "TransferDirection",
    "UnsupportedPortfolioSchemaError",
    "Void",
    "append_ledger_operation",
    "create_backup",
    "create_broker",
    "create_broker_account",
    "create_portfolio",
    "doctor_checks",
    "doctor_exit_code",
    "get_broker",
    "get_broker_account",
    "get_broker_account_portfolio_state",
    "get_portfolio",
    "get_portfolio_state",
    "get_portfolio_state_with_attribution",
    "init_core",
    "init_portfolio_storage",
    "list_broker_accounts",
    "list_brokers",
    "list_ledger_entries",
    "list_portfolios",
    "migrate_instance",
    "migrate_portfolio",
    "open_core",
    "project_portfolio",
    "project_portfolio_with_attribution",
    "rebuild_portfolio_projection",
    "reserve_workspace_path",
    "resolve_under_root",
    "restore_backup",
    "serialize_ledger_entry",
    "serialize_portfolio",
    "serialize_portfolio_state",
    "serialize_portfolio_summary",
    "unwrap_backtest_error",
    "update_portfolio_metadata",
    "verify_backup",
]
