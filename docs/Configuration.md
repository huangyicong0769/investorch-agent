# Business settings

[简体中文](Configuration.zh-CN.md) · [Commands](CLI.md) · [Upgrade](Upgrade.md)

## One root, separate settings

The default root is `~/.investorch`. Select another instance with `--root /absolute/path` or `open_core(root=...)`. An empty root needs `investorch init`. For a custom layout, choose the relative directories when creating it.

```bash
ROOT="$(mktemp -d)"
investorch init --root "$ROOT" --workspace research/files --state local/book
investorch config show --root "$ROOT" --json
investorch config schema --json
investorch config set portfolio_tools.default_ledger_limit --value-json 50 --root "$ROOT" --json
investorch config show portfolio_tools.default_ledger_limit --root "$ROOT" --json
investorch config reset portfolio_tools.default_ledger_limit --root "$ROOT" --json
```

`config show` reports the configuration file, resolved paths and effective values. `config schema` is available before initialization. The `--value-json` argument is a JSON value. To store a path use `--value-json '"studies/runs"'`. The whole change must validate. A save preserves comments and rejects outside edits since the snapshot was read. Reopen a long-running client to pick up changed defaults.

`core.toml` contains `format_version = 1` and only business settings. Omitted fields use the defaults below. Model connections, credentials, permissions, Session and MCP settings belong to the optional host. Normal business commands never read its `investorch.toml`. [Adoption](Upgrade.md) projects the old business values once. The host reads effective business values from Core.

| Field | Default | Base and meaning |
| --- | --- | --- |
| `paths.workspace` | `workspace` | Root. Strategies, research inputs and saved runs. |
| `paths.state` | `state` | Root. The ledger is `portfolio.db` inside this directory. |
| `portfolio_tools.default_ledger_limit` | 200 | Positive integer up to the configured maximum. The host Web view requests 50 explicitly. |
| `portfolio_tools.max_ledger_limit` | 1000 | Maximum requested count. |
| `cnequity.config_path` | `configs/cnequity.toml` | Root. A reference to a separately managed provider file. |
| `backtest.rqalpha_bundle_dir` | `.rqalpha/bundle` | Root. Native local market data. |
| `backtest.artifact_dir` | `backtests` | Workspace. New folder per run. |
| `backtest.use_cnequity` | `false` | Optional overlay. Requires a compatible installation and provider configuration. |
| `backtest.default_initial_cash` | 1000000 | Positive finite stock account cash. |
| `backtest.inspect_max_symbols` | 1000 | Maximum symbols per inspection. |
| `backtest.max_log_preview_chars` | 32768 | Maximum characters of warning and error text in the receipt. |

The instance root can be a symbolic link. InvestOrch resolves it before interpreting relative paths. Workspace and state may also use links, provided their targets are separate, non-overlapping directories under the resolved root. The same parent limits apply to linked data and backtest paths.

Avoid case and Unicode normalization aliases and reserved filenames. Moving either directory is an offline operation. Stop writers, preserve the entire instance and validate a separate copy with the new layout. The settings command refuses to move data.

The optional `archive_exclusions` array remembers relative background job paths from an adopted instance. The host can reserve additional paths through Core, including temporary overrides. Core records those in `<state>/workspace-exclusions.json`. Keep private work separate from strategy files, saved results, `skills` and `MEMORY.md`. See [backup scope](Backup_and_Recovery.md).

## Reproduce a backtest

Use a trusted RQAlpha 6.4.2 bundle in the configured directory. For example, with a fresh default-layout instance and the engine installed in the same environment, `rqalpha download-bundle -d "$ROOT/.rqalpha"` downloads market data. This separate command requires network access. Check the resulting directory and actual coverage with `investorch backtest inspect --root "$ROOT" --json`. The optional CNEquity package is installed separately. `investorch --root "$ROOT" data ...` forwards to its CLI. Native coverage inspection is unavailable with the overlay enabled.

`backtest run --parameters FILE` accepts one JSON object of runtime values. Keys have no `backtest.` prefix. Omitted or null values inherit the configured default. Boolean values must be JSON booleans. Rates and costs here use finite JSON numbers. Overrides affect only this run.

| Keys under `backtest` | Defaults |
| --- | --- |
| `stock_t1`, `dividend_tax_enabled`, `validate_price` | `true` |
| `price_limit`, `volume_limit`, `inactive_limit`, `pit_tax` | `true` |
| `dividend_reinvestment` | `false` |
| `capital_gain_tax_rate`, `slippage` | 0.0 |
| `stock_min_commission` | 5.0 |
| `stock_commission_multiplier`, `tax_multiplier` | 1.0 |
| `matching_type` | `"current_bar"` |
| `slippage_model` | `"PriceRatioSlippage"` |

The engine matches against the current daily close before slippage. Keep slippage in [0, 1). Other rates, costs and multipliers must be nonnegative. Setting the minimum commission to zero leaves the commission multiplier active. With `pit_tax=false` the engine uses its fixed tax rate. Use `tax_multiplier=0` to simulate zero stamp tax.

For a zero-commission experiment with RQAlpha 6.4.2 defaults, set both `stock_commission_multiplier`
and `stock_min_commission` to zero. The inherited ETF commission profile rejects a zero rate with a
positive minimum. The CLI includes the engine's reason and the saved run ID in the error receipt.

A run writes `request.json`, `strategy.py`, `execution.log` and `diagnostics.json` under `<artifact_dir>/<run_id>`. The request identifies the engine, data source, relative source path, strategy SHA-256 and parameters sent by Core. Successful runs also save `summary.json` and the available portfolio, trades, account, positions and benchmark CSVs. Preserve the data vintage separately. Keep the source stable throughout execution because the engine still reads the original path. Logs and strategy files can contain private content.

### Checking the engine

Compare `runtime` in the request with `engine_runtime.json` from the run. The latter records the RQAlpha
`POST_SYSTEM_INIT` event, dates, loaded modules and selected settings after module initialization.
RQAlpha calls the `current_bar` mode `CURRENT_BAR_CLOSE`. The `stock_cost` and `etf_cost` fields come from
the registered built-in fee models. An unrecognized or missing model yields null for that field.
If the strategy fails after initialization, the observation remains available through `backtest show`.
Failures before that event have no observation.

An external `cn_stock_min_commission` setting can leave `config.stock_min_commission` at 5 while
`stock_cost.min_commission` is 17. Review engine warnings and the transaction costs in `trades.csv`.
The snapshot describes initialization. Strategies and extensions may change behavior later. The caller
manages RQAlpha configuration files, extensions and the execution environment used for comparisons.
