# Python API

Use `investorch.api` for typed domain objects, portfolio services, backtests and maintenance. The legacy `investorch.portfolio` exports remain available. The [CLI](CLI.md) is the supported integration for a shell-capable agent.

## First use

```python
import asyncio
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from investorch.api import TradeSide, InstrumentId, init_core, open_core


async def example(root: Path):
    core = init_core(root=root)
    ops = core.portfolios
    portfolio = await ops.create(name="Demo", base_currency="CNY")
    await ops.initialize(portfolio.id, cash=Decimal("10000.00"), source="example")
    result = await ops.record_trade(
        portfolio.id,
        instrument=InstrumentId("600000", "SH"),
        side=TradeSide.BUY,
        quantity=Decimal("100"),
        price=Decimal("10.20"),
        commission=Decimal("5.00"),
        tax=Decimal("0"),
        other_fee=Decimal("0"),
        source="example",
    )
    reopened = open_core(root=root)
    state = await reopened.portfolios.get_state(portfolio.id)
    assert state.cash["CNY"] == Decimal("8975.00")
    assert state == result.states[portfolio.id]
    print(result.operation_id)


with TemporaryDirectory() as directory:
    asyncio.run(example(Path(directory).resolve()))
```

`init_core(root=..., workspace=..., state=...)` explicitly creates a fresh instance or validates existing storage. It retains the original v1/v2 upgrade path. Use `open_core(root=...)` for an existing v6 instance. A missing file, damaged schema or invalid configuration requires operator action. Opening a Core never starts the client, connects to a provider or creates an empty ledger. Pass the same absolute root across processes.

## Services

- `core.portfolios` exposes asynchronous `list`, `get`, `get_state`, `list_ledger`, `create`, `update_metadata`, `archive`, `restore`, `initialize`, `record_trade`, `record_cash_flow`, `record_income`, `adjust_position`, `adjust_cash`, `correct_entry`, `transfer_cash` and `transfer_position`. See [operations and transaction boundaries](Portfolio_Application_Operations.md). Use `Decimal` and timezone-aware `datetime` values. Provide `source` for economic writes. `external_ref` carries provenance and provides no deduplication guarantee.
- `core.backtests.inspect(symbols=None)`, `run(strategy_path, start_date, end_date, initial_cash=None, benchmark=None, parameters=None)` and `show(run_id)` are synchronous. Use `BacktestOverrides(slippage=0.001)` for one experiment. Run trusted code in a separate process when isolation from other application state matters.
- `core.config` is an immutable snapshot. `core.settings.update_many({"backtest.stock_t1": False})` returns a new snapshot. Reopen the instance before running with changed defaults. Pass `reset_keys=["backtest.stock_t1"]` with an empty change mapping to restore the default. `ConfigChangedError` indicates that a separate writer changed `core.toml`.
- `investorch.contracts.portfolio` supplies the shared transport adapters. These convert decimal strings and timezone-aware input, check the supported correction variants and shape JSON-compatible receipts. Use the typed service for Python business logic.

Use `get_portfolio_state_with_attribution(path, portfolio_id)` and the exported broker, account and projection helpers when exact account attribution is required. The low-level storage functions retained from 0.3.3 include `append_ledger_operation` and `rebuild_portfolio_projection`. They bypass application-level preconditions. Restrict them to controlled maintenance. In particular, preserve transfer pairs when reviewing corrections.

Both `backtests.run` and `backtests.show` return the resolved Core request in `runtime` and the
[engine observation](Configuration.md#checking-the-engine) in `engine_runtime`. A missing observation
is `None`. Review `diagnostics` and the trades before comparing results.

### Position transfers

Call `await ops.transfer_position(source_portfolio_id=a.id, destination_portfolio_id=b.id, instrument=stock, quantity=Decimal("100"), source="statement")`.
The optional `effective_at` sets the economic time. As of 0.4.1, omit `transferred_cost` from Python and CLI
requests. Core calculates it for both entries. The incoming entry's `payload.snapshot.components()` expands the
saved quantities and costs by acquisition ID as exact fractions. An unknown cost is `None`. Position and transfer
objects expose `exact_cost` for reconciliation. The ordinary state receipt shows decimal quantities and costs.

## Failures and maintenance

Catch `ConfigError`, `InstanceError` and `PortfolioStorageError` around instance handling. Handle `PortfolioOperationError` and `PortfolioDomainError` for rejected operations. Use the specific exception classes in `investorch.api.__all__` when distinguishing an archived portfolio, missing row or sequence conflict. If a writer stops before returning, inspect the ledger before any retry.

`migrate_instance(root=..., dry_run=True)` reports old settings and paths. `migrate_portfolio(path, dry_run=True)` inspects an individual database. Read the `safe` field before proceeding. `doctor_checks(root=...)` and `doctor_exit_code(checks)` implement offline checks. `create_backup(CoreConfig.load(root), output)`, `verify_backup(output)` and `restore_backup(output, destination)` provide the offline [archive contract](Backup_and_Recovery.md). The optional host supplies its own redacted settings for full archives.

The instance maintenance lock coordinates configuration publication and initialization. Business commands use the existing SQLite transactions and per-service mutation lock. Serialize archive, metadata and economic changes across independent processes. A check in one process can become stale before another process completes its write.
