# Core verification

Use `uv sync --locked --dev` followed by `uv run --locked pytest`. Run `uv run --locked ruff format --check .` and `uv run --locked ruff check .` before review. Use a disposable HOME and data directory for manual experiments.

| Coverage | Entry point |
| --- | --- |
| CLI receipts, ledger readback and Python operations | `contract/test_portfolio_cli.py`, `contract/test_portfolios.py` |
| Exact costs, incoming snapshots, retries and corrections | `contract/test_portfolio_costs.py` |
| Dependency and import boundaries | `contract/test_boundaries.py` |
| Root lifecycle, settings, adoption and diagnostics | `behavior/test_instance.py`, `behavior/test_adoption.py`, `behavior/test_management_cli_behavior.py` |
| Historical v1–v5 SQL and v6 projections | `behavior/test_portfolio_migration_cli_behavior.py`, `behavior/fixtures`, `support/portfolio_migration.py` |
| Committed WAL, backup scopes, tampering and separate recovery | `behavior/test_backup.py` |
| Real RQAlpha with synthetic prices, run variants and diagnostics | `behavior/test_backtest_behavior.py`, `support/synthetic_bundle.py` |
| Wheel and sdist contents, clean installs | [Publishing](../docs/Publishing.md) |

The portfolio suite checks the public commands against persisted facts in a disposable database. The backtest suite generates local prices and checks the saved outputs. Neither test needs a client installation, a model account or an existing market data directory.
