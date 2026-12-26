# InvestOrch command reference

[Quick start](../README.md) · [Python API](API.md) · [Settings](Configuration.md) · [Upgrade](Upgrade.md)

`investorch` and `python -m investorch` use the same command tree. With no arguments they print help and leave the instance untouched. Run `investorch version --json` for the installed version, JSON schema, portfolio schema and capabilities. Each native subcommand supports `--help`.

## Agent commands

Install `investorch-harness` separately for `investorch-agent`. Run that command alone for the TUI, or use `web`, `--plain`, `--update` and `migrate sessions` on the client. Core only reports `MOVED_TO_HARNESS` for those legacy invocations. The hint for Session migration starts with `--dry-run`. Check the selected instance and database before applying a migration. If an option cannot be carried over safely, the hint opens help. No client runs automatically.

Both tools offer `doctor`, `upgrade check` and `backup create`. The `investorch` commands cover business data. The `investorch-agent` equivalents include client state and Sessions. See [backup scopes](Backup_and_Recovery.md).

## Choose the instance and input

Pass `--root /absolute/directory` once, before the command or after its final subcommand. The default is `~/.investorch`. Both the default directory and an explicit root can be symbolic links. Use `init` on an empty directory. For an existing 0.3.x directory start with `migrate instance --dry-run --json`. Keep all clients stopped during adoption, migration and backup.

`--input FILE` reads one UTF-8 JSON object. Use `--input -` for stdin. Input and parameter filenames are relative to the caller's directory. Strategy source paths are relative to the instance Workspace. IDs come from command arguments. Unknown keys, duplicate JSON keys and non-finite numbers are rejected. Keep passwords and model credentials out of arguments and data files.

Use exact decimal **strings** for portfolio quantities, prices, fees and amounts. Supply zero fees explicitly. Use `null` for unknown cost and `"0"` for known zero. Every economic command accepts an optional `effective_at` with an explicit timezone, for example `"2025-01-06T15:00:00+08:00"`. Omit it for a current fact. A correction normally inherits the target's economic time.

## Portfolio

Run `investorch portfolio` followed by one row below. Names can repeat. Resolve an ID with `list` and verify it with `show` before a write.

| Command | Inputs and effect |
| --- | --- |
| `list [--query TEXT] [--include-archived]` | Return matching summaries, including ID, name, description, status, base currency and strategy binding. |
| `show ID` | Return `portfolio` and projected `state` with cash and holdings. |
| `ledger ID [--limit N]` | Return the most recent N entries in increasing sequence order, plus `total`, `returned` and `has_older`. Defaults are 200 and a maximum of 1000. |
| `create --name NAME --base-currency CNY` | Accept `--description` and an optional binding. |
| `update ID` | Set `--name`, `--description` or a binding. Use `--clear-description` or `--clear-strategy-binding` to remove one. |
| `archive ID` | Freeze future changes. The portfolio remains readable. |
| `restore ID` | Return an archived portfolio to active status. |
| `initialize ID --input FILE` | Supply `cash`, `positions` or both on an empty ledger. Each position has `code`, `market`, `quantity` and `total_cost`. |
| `trade ID --input FILE` | Record a completed trade with `code`, `market`, `side` (`BUY` or `SELL`), `quantity`, `price`, `commission`, `tax` and `other_fee`. |
| `cash-flow ID --input FILE` | Supply a signed external `amount`. |
| `income ID --input FILE` | Supply `gross_amount`, `tax` and `other_fee`. Include `code` and `market` together for an instrument. |
| `adjust-position ID --input FILE` | Supply `code`, `market`, `resulting_quantity`, `resulting_total_cost` and `reason`. |
| `adjust-cash ID --input FILE` | Supply `resulting_amount` and `reason`. |
| `correct ID --input FILE` | Supply `target_entry_id`, `reason` and one `replacement` object. |
| `transfer-cash FROM_ID TO_ID --input FILE` | Move `amount` between distinct active portfolios with the same currency. |
| `transfer-position FROM_ID TO_ID --input FILE` | Supply `code`, `market` and `quantity`. Core derives the proportional cost at the effective time. Both ledger entries report `transferred_cost`, which may be null. |

Set a binding with both `--strategy-path filename.py` and `--strategy-params parameters.json`. The parameter file must contain one JSON object. Binding a path saves metadata without running code. Clearing a field and simultaneously assigning it is invalid.

An adjustment gives the **resulting** balance or holding. A correction adds a VOID and a replacement while retaining the original row. Set `replacement.type` to `opening_cash` (with `amount`), `opening_position` (one position), `trade`, `cash_flow`, `income`, `position_adjustment` or `cash_adjustment`. The last five take the corresponding row's business fields. Adjustments also carry their own reason. Keep `effective_at` on the outer request. The CLI rejects a correction targeting one side of a transfer.

```json
{
  "target_entry_id": "id-from-ledger",
  "reason": "Statement confirms the deposit",
  "replacement": {"type": "cash_flow", "amount": "125.75"}
}
```

Metadata changes return `data.portfolio`. Economic writes return `data.operation_id`, `data.entries` and `data.states` keyed by portfolio ID. Each entry identifies its portfolio, entry, sequence, type and timestamps. Query `ledger` for full typed payloads, including fees. The CLI records `source="cli"` and a null `external_ref`. The host records `agent`. Source labels do not establish authorization.

## Backtests

Prepare a [local data source](Configuration.md) and a trusted strategy in the Workspace. Check coverage and any signal warm-up period before choosing dates. Use canonical RQAlpha IDs. These commands assume the default instance has the referenced files.

```bash
investorch backtest inspect --symbol 600000.XSHG --symbol 000001.XSHG --json
printf '%s\n' '{"slippage":0.001,"stock_min_commission":5}' |
    investorch backtest run fixture.py --start 2025-01-06 --end 2025-01-10 \
      --initial-cash 100000 --benchmark 000001.XSHG --parameters - --json
investorch backtest show "$RUN_ID" --json
```

Read `RUN_ID` from the run response. `inspect` without symbols reports aggregate stock coverage. The CNEquity overlay does not support this inspection. Runs execute Python with the caller's permissions. Keep the source and data unchanged until completion. A successful execution may still contain warnings, rejected orders or no fills. Check `diagnostics` and the local CSVs. `show` reads saved artifacts without rerunning the strategy. A historical run can lack diagnostics.

Compare the parameters Core sent in `runtime` with [RQAlpha's initialized settings](Configuration.md#checking-the-engine)
in `engine_runtime`. Check `engine_runtime.stock_cost.min_commission` for the stock fee model's minimum.
An unavailable observation is null. A failed run can include the engine's reason, run ID and artifact paths.
If RQAlpha cannot parse its YAML configuration, the error reports the location when available and omits
the configuration text. Inspect the local configuration before resubmitting the run.

## Output and recovery

Native commands with `--json` write a single UTF-8 document. Read `schema_version` and `ok` first. A successful response contains `data`. A failure includes `error.code`, `message`, `details` and `retryable`. Logs and operator guidance use stderr. An example of an empty result follows.

```json
{"schema_version":1,"ok":true,"data":{"portfolios":[]}}
```

| Exit | How to respond |
| --- | --- |
| 0 | Read the result and any diagnostics. |
| 1 | Failure or unknown commit outcome. Check the ledger and artifacts before considering a retry. Treat an interruption with no receipt the same way. |
| 2 | Fix syntax, input or settings. A `MOVED_TO_HARNESS` error supplies the replacement command. |
| 3 | Check the selected root, resource ID, initialization, optional dependency or need for migration. |
| 4 | Inspect current state and the error code. Never assume a busy or conflicted operation can be repeated safely. |
| 5 | Inspect data and strategy errors. For a run that started, check `error.details.run_id` and the saved artifacts. |

Older management formats are preserved. `doctor --json` and `upgrade check --json` report `scope`, `checks` and `exit_code` (0 healthy, 1 warning or unknown, 2 error). `migrate portfolio` emits its migration report and exits 1 when blocked. [Backup](Backup_and_Recovery.md) emits `path`, `verified` or `restored` with `manifest`.

`investorch --root DIR data ...` passes everything after `data` to an independently installed CNEquity process in the existing directory DIR. Its output and status belong to that CLI. This command neither initializes an instance nor opens the Portfolio database.
