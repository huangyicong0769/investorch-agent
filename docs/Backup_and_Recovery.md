# Offline backup and recovery

[简体中文](Backup_and_Recovery.zh-CN.md) · [Upgrade and rollback](Upgrade.md)

**Stop every writer first.** Close the Web UI, terminal clients, scripts and background tasks. Keep them stopped until backup finishes. ZIP files are unencrypted. Store them privately and keep an independent copy of the entire stopped root before an upgrade.

## Choose the scope

| Contents | `investorch backup create` | `investorch-agent backup create` |
| --- | --- | --- |
| `core.toml`, `portfolio.db`, custom layout | Included | Included once |
| Workspace strategies, research inputs and outputs | Included | Included |
| Saved backtests | Included unless `--exclude-artifacts` | Same |
| `sessions.db`, journals, `skills.json`, installed Skills, `MEMORY.md`, host markers | Excluded | Included when present. Missing required host files stop creation. |
| `investorch.toml` and `mcp.toml` | Excluded | Redacted host settings by default. Raw host and MCP files only with `--include-sensitive-config`. |
| Market data, provider configuration, jobs, logs, symlinks, migration archives | Excluded | Excluded |

When a Workspace, state or backtest directory is a symbolic link, the archive records its resolved relative path in the copy of `core.toml`. The original settings stay intact. Restore creates ordinary directories. Links inside the Workspace are skipped. If a database or another required file is itself a link, back up an offline copy with regular files at those locations.

Keep data-provider credentials, the data vintage and `<state>/migration-archives` separately. Custom job locations are recorded during adoption and by the host. Resolve collisions with business paths before backup. User files, saved strategy source, logs inside results and journals can contain private information even with redaction.

## Business archive

In this example `ROOT` is an absolute path to an initialized, stopped instance. Choose a new output filename outside it. The destination parent must exist.

```bash
SAVE="$(mktemp -d)"
investorch backup create --root "$ROOT" --output "$SAVE/business.zip"
investorch backup verify "$SAVE/business.zip"
investorch backup restore "$SAVE/business.zip" --destination "$SAVE/recovered"
investorch portfolio list --include-archived --root "$SAVE/recovered" --json
```

Creation returns `path` and `manifest`. Check `format_version=2`, `scope=core`, `layout`, the `excluded` list and `warnings`. Use the full command below to preserve conversations.

## Full archive

These commands require the optional host and existing host state. Review whether you need private configuration in the ZIP. The commands below keep the default redaction.

```bash
SAVE="$(mktemp -d)"
investorch-agent backup create --root "$ROOT" --output "$SAVE/full.zip"
investorch backup verify "$SAVE/full.zip"
investorch backup restore "$SAVE/full.zip" --destination "$SAVE/recovered"
investorch-agent doctor --root "$SAVE/recovered" --json
```

Expect `scope=full`. Restore missing credentials from a separate private store. Validate the session IDs and portfolio links, journal messages, custom and disabled Skills, memory and Workspace files before reopening the client. A redacted archive can produce connection warnings until settings are restored.

## Recover a 0.3.3 archive

`investorch backup verify "$ARCHIVE"` accepts a v1 archive without a scope field. With a new or empty destination, run `investorch backup restore "$ARCHIVE" --destination "$NEW_ROOT"`. The v1 layout includes both database paths. Check the actual file list for omissions. Older backups can lack private settings, market data or backtest results. Inspect the restored instance first with the matching old application or run `investorch migrate instance --root "$NEW_ROOT" --dry-run --json` as described in [Upgrade](Upgrade.md). Restore does not adopt a root or upgrade its databases.

## Check the recovered copy

1. Compare portfolio IDs, currency, balances, position quantities and cost, ledger count and the last few operation IDs. Verify transfers at both ends. Confirm bindings and open a saved run with `backtest show`.
2. Review `investorch doctor --root "$NEW_ROOT" --json`. Inspect missing data or warnings before switching. Verify data coverage separately. A checksum cannot establish external connectivity or data completeness.
3. Preserve the source and failed attempts. Use the new directory only after confirming parity. If new entries were recorded after the backup, keep those files and reconcile the entries before restoring service.

The creator checks for open writers when `lsof` is available, copies each offline SQLite database and its WAL into private scratch and uses the SQLite backup API there. It checks for source changes and validates the temporary archive before publishing a new file. Verification checks member names, size, SHA-256 and recorded database versions. A v2 archive also enforces the declared scope, required files and v6 portfolio structure. Restore verifies in a private staging directory and refuses a nonempty destination. Keep trusted copies separately because an embedded digest does not authenticate a ZIP's origin.
