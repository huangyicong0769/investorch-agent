# Upgrade from 0.3.3

[简体中文](Upgrade.zh-CN.md) · [Backup and recovery](Backup_and_Recovery.md) · [0.4.0 release notes](releases/0.4.0.md)

**Do the first pass on a disposable copy.** The `investorch` package keeps the business API, CLI and schema v6. The optional `investorch-harness` package installs `investorch-agent`. Installing software leaves existing data untouched until you run a command that writes it.

| Previous command | Command after the split |
| --- | --- |
| `investorch` or `python -m investorch` | Business help. Start the TUI with `investorch-agent`. |
| `investorch web --port 8000`, `--plain`, `--update` | `investorch-agent web --port 8000`, `investorch-agent --plain`, `investorch-agent --update` |
| `investorch migrate sessions` | `investorch-agent migrate sessions` |
| `investorch migrate portfolio` | Same command. `--database PATH` selects a standalone database. |
| `investorch doctor`, `investorch upgrade check` | Same commands check Core. Use `investorch-agent` for the whole instance. |
| `investorch backup create` | Business archive. Use `investorch-agent backup create` for full state. |
| `investorch backup verify ARCHIVE` | Accepts old v1 and both v2 scopes. |
| `investorch data ...` | Forwards to separately installed CNEquity in the chosen instance directory. |

## Prepare

1. Record the old executable, root, Workspace, state directory, IDs, ledger counts and last sequences, cash and cost by account, strategy bindings, saved run IDs, conversations, portfolio links and installed Skill states. Preserve the old interpreter and package.
2. Stop the original client and all other writers, including background jobs. Retain a private full copy of the stopped root with databases, sidecars, credentials and migration archives. Keep separate data sources. A v1 ZIP can omit some of those items.
3. Create a second copy for rehearsal under a disposable home as `$LAB/.investorch`. Use `COPY="$LAB/.investorch"`. Use a private output directory `OUT` outside the copy. Set `OLD` and `NEW` to the absolute paths of the two different `investorch` executables. Set `HOST` to the new `investorch-agent` executable. Use separate uv environments for the old and new versions.

To rehearse both local wheels together, use `uv venv --python 3.12 "$LAB/app"` and `uv pip install --python "$LAB/app/bin/python" "$CORE_WHEEL" "$HOST_WHEEL"`. Separate tool environments must each expose their own command. Keep both `investorch` and `investorch-agent` on PATH if using both.

## Inspect and adopt

Review each result before the next command. `doctor` and `upgrade check` exit 1 for warnings or unknowns and 2 for errors. Missing market data deserves a separate check from a missing ledger. Stop on an error or an unexpected path.

```bash
"$OLD" doctor --root "$COPY" --json
"$OLD" backup create --root "$COPY" --output "$OUT/before.zip"
"$OLD" backup verify "$OUT/before.zip"
"$NEW" migrate instance --root "$COPY" --dry-run --json
```

Confirm the resolved directories, database version and counts, strategy availability, saved runs and exclusions. If the legacy TOML is absent, independently verify the relative paths and include both `--workspace` and `--state` on the preview and execution commands. A missing or ambiguous database requires recovery first. If `investorch.toml` is the only file and you have confirmed this is a new configuration-only installation, `init --from-config-only` explicitly starts a new ledger.

```bash
"$NEW" migrate instance --root "$COPY" --json
"$NEW" migrate portfolio --root "$COPY" --dry-run
```

Adoption publishes only `core.toml`, keeping the old file and all business data in place. The operation is repeatable when the projections are identical. On a conflict review `error.details.diff`. Keep the newer business settings. A missing strategy file prevents that run from being reproduced. It leaves other portfolios readable.

| Storage | Next action |
| --- | --- |
| v6 | Validate and continue. No migration is needed. |
| v1/v2 | With a safe preview, run `"$NEW" migrate portfolio --root "$COPY"`. Explicit `init` also retains the automatic archive and upgrade for these versions. v1 uses unallocated account attribution. |
| v3–v5 | Independently verify that old execution nodes and strategies have stopped. Only STOPPED or FAILED rows allow explicit migration. PREPARED, ACTIVE and unknown values block it. |
| WAL | A write-free preview may return unknown or fail. Stop writers. Work on a private complete copy with the database and committed WAL. Use the owning SQLite tools to checkpoint the copy and return it to DELETE mode before retrying. |
| Missing, damaged, ambiguous, unsupported or inconsistent | Stop, preserve the evidence and inspect a verified backup. Do not create an empty replacement. |

See [persistence](Portfolio_Persistence.md) for the migration artifacts. Keep the original archives. Check the final result and `safe` before continuing.

## Verify both clients

```bash
"$NEW" doctor --root "$COPY" --json
"$NEW" portfolio list --include-archived --root "$COPY" --json
"$NEW" backup create --root "$COPY" --output "$OUT/core.zip"
"$NEW" backup verify "$OUT/core.zip"
"$NEW" backup restore "$OUT/core.zip" --destination "$OUT/checked"
```

Compare portfolio IDs, ledger entries, projections and saved runs on both copies. If using Harness, run `"$HOST" doctor --root "$COPY" --json`. With a healthy legacy host, open `"$HOST" --plain --root "$COPY"` once, then exit. For a fresh Core-only installation, complete the original host's Setup. A missing database on a previously used host requires recovery. Session-format upgrades use the host's own migration instructions.

Compare sessions, journals, portfolio links and Skill settings. Keep local edits before choosing `"$HOST" --update --root "$COPY"` to refresh bundled Skills. Verify a [full backup](Backup_and_Recovery.md) after binding. Do not use live connections in a rehearsal. After parity is established, stop all writers again, take a fresh private copy, repeat the verified steps on the intended root and record the cutover time and first new operation ID.

## Roll back

- **Before any new entry**, preserve the failed instance. Switch to the matching old environment and complete pre-cutover copy. Verify checksums and compare the old ledger and sessions before use.
- **After new entries**, stop writers and save both states. Compare operation IDs and both transfer legs since the last verified sequence. Prefer repairing the new environment. If returning to the old version, reconcile every later fact and host file on a separate copy first. Replaying commands blindly may duplicate entries.
- **After a failed migration**, preserve the transaction state and migration archive. Verify the backup digests and schema before any retry. Never lower `user_version` or restore over the failed instance.

Removing Harness leaves the root and Core package intact when installed in the same environment with `uv pip uninstall investorch-harness`. If Harness had its own tool environment, make sure the standalone Core command is independently installed first.
