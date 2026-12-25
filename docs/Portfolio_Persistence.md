# Portfolio Persistence

InvestOrch stores Portfolio business state in `<state>/portfolio.db`. This database is separate from
`<state>/sessions.db`: session deletion, archive, clear, fork, and compaction do not modify Portfolio data.

## Storage contract

`portfolio.db` uses SQLite's integer `PRAGMA user_version` as an independent schema version. A new database is
created directly at the latest canonical schema. The canonical schema is v6. The v1-v5 transition preserves every historical Ledger field and all existing
projections; v1 projections gain a NULL (unallocated) account location. There is no per-payload version.
An unversioned non-empty database and a database newer than the application are rejected rather than interpreted.

Portfolio metadata, including an optional workspace-relative strategy binding, is stored relationally. Each Ledger
entry has relational identity, ordering, timing, source, and external-reference columns plus one canonical JSON
payload. Financial values use text. Terminating costs use decimal text, repeating costs use a reduced
`numerator/denominator` with a positive denominator, and unknown costs use null. The same encoding serves
both transfer records and both levels of holding projections. Validation sums exact account values.

An incoming position snapshot stores a flat `components` array in the transfer payload. Each acquisition
records the original entry ID, quantity and cost. Each join records two earlier array indices and the
quantity taken from each at that join. The final row is scaled to the transferred quantity. This preserves
the relative weights through proportional reductions. The reader validates local links, quantities and
the resulting cost. It never needs the original entry or a second Portfolio to expand the snapshot.

The append-only Ledger is authoritative. Holdings and logical Cash are relational materialized projections for
ordinary reads, not independent truth. Each Ledger mutation fully replays every affected Portfolio through the
account-aware domain projector, then replaces aggregate and account projection rows in the same transaction. A
public rebuild operation provides the same repair path from persisted Ledger history.

Writes use short `BEGIN IMMEDIATE` transactions limited to local persistence work. One Ledger operation may
span multiple Portfolios; all Ledger rows and all affected projections commit or roll back together. The
persistence layer deliberately uses complete replay instead of incremental projection maintenance, including
for backdated entries and VOID corrections.

## BrokerAccount attribution

Broker and BrokerAccount are provider-neutral metadata. Ledger entries optionally identify a BrokerAccount;
NULL is an explicit unallocated location. Account holdings and cash sum to the aggregate. Cost is local to each
account; unknown cost remains unknown. Sales cannot consume another account's position, and VOID must preserve
the target account location. Historical `source="live_execution"` is ordinary audit metadata in v6.

## Migration

```sh
investorch migrate portfolio --dry-run
investorch migrate portfolio
# Optional explicit target for a separate database:
investorch migrate portfolio --database /absolute/path/portfolio.db --dry-run
```

The default path comes from `core.toml`. [Adopt](Upgrade.md) a legacy instance before using its default path.
An explicit database path works independently. New instances use v6. Opening existing storage validates
v6 and leaves older versions untouched. Explicit `init` retains the v1/v2 backup and upgrade path.
Use a separate migration for v3-v5. Unknown versions, unknown shapes and inconsistent projections fail closed.

Before migrating a real database, stop InvestOrch and the legacy execution node/companion and independently verify
that no old strategy is running. Keep a separate copy of the whole state directory. PREPARED or ACTIVE deployments
block retirement; migration does not stop remote execution and has no force bypass. Review dry-run before migration.
Dry-run never creates an archive. WAL dry-run is rejected before opening SQLite, since even mode=ro can create WAL/SHM
files; use the old version to checkpoint and switch to DELETE journal mode after stopping writers. Do not use
immutable reads that can omit committed WAL records. Actual migration supports WAL through SQLite's backup API.

Every v1-v5 migration first creates `migration-archives/portfolio-vN-to-v6/<UTC timestamp>/` beside the database:

- `portfolio.db.bak`: complete SQLite backup at the original schema version.
- `live_deployments.jsonl`: terminal legacy deployment rows (empty for v1/v2).
- `legacy_schema.sql`, `manifest.json`, `SHA256SUMS`: independently inspectable structure, counts and checksums.

The archive directory is private and published by atomic rename before any schema mutation. An incomplete archive
or a completed backup may remain after failure. The command compares the archived snapshot with the database after
acquiring its write lock and aborts if another writer changed it. One explicit transaction performs all DDL/DML,
foreign-key/quick checks, projection validation and version advancement. Failure rolls back the entire migration.
v3-v5 retirement removes only the live table and live-only indexes; Portfolio, BrokerAccount, Ledger and projection
rows are retained. Repeating migration on v6 validates it without producing another backup.

For recovery, stop all writers and use the complete verified copy in a separate directory
with the matching application version. Keep the failed root. Never lower `user_version` or
copy a running WAL database without its committed frames. See [offline recovery](Backup_and_Recovery.md).
