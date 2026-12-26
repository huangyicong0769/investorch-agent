# Portfolio Application Operations

## Purpose and layering

Use [open_core](API.md) to obtain the asynchronous `core.portfolios` service.
The CLI and optional host use this service through shared request adapters. The service validates
preconditions and constructs ledger entries. Domain functions validate and project economic facts.
Storage owns SQLite transactions and the materialized projections.

## Portfolio lifecycle

Portfolio creation generates its identity and timestamps and always creates an `ACTIVE` Portfolio. Metadata updates
may change the name, description, or strategy binding, but not identity, creation time, status, or base currency.
Archive and restore are explicit lifecycle commands and do not write Ledger entries.

An `ARCHIVED` Portfolio is frozen. It remains readable and may be restored, but metadata and economic mutations are
rejected until restoration.

## Opening state and economic commands

Initialization is a one-shot operation for an existing active Portfolio whose Ledger is empty. Opening cash, when
present, is recorded first in the Portfolio base currency, followed by opening positions in caller order. All opening
entries commit atomically as one operation. Initialization cannot be used once any Ledger history exists.

Ongoing commands record supplied business facts as typed domain payloads: trades, signed external cash flows,
income, position adjustments, and cash adjustments. The application layer does not calculate cost basis,
profit and loss, entitlement, market prices, or adjustment deltas; the domain layer validates and projects the
supplied facts.

Correction is distinct from adjustment. Correcting a wrong entry appends a `VOID` for the existing non-VOID target
and exactly one ordinary replacement entry in the same atomic operation. The original row remains immutable. Unless
the caller supplies a corrected economic time, the replacement retains the target's `effective_at`; the VOID always
uses the target's economic time.

## Atomic internal transfers

Position and cash transfers are paired Portfolio-to-Portfolio commands. They append `OUT` and `IN` entries
with one operation identity through one persistence transaction, so both sides commit or roll back together.
Both Portfolios must be active, distinct, and use the same base currency. Supply the instrument and quantity
for a position transfer. Core derives the proportional cost and freezes the incoming components. After resolving
all VOID relationships, replay stops just before the proposed source entry's economic instant and sequence
to compute its cost. The transaction then checks the complete histories of both Portfolios, including later
sales that a backdated transfer could invalidate.

## Ledger metadata and time

The application layer generates a random UUID identity for each Portfolio, Ledger operation, and Ledger entry.
It captures one UTC `recorded_at` when a mutating command begins. An omitted `effective_at` defaults to that
command time; an explicitly supplied economic time is preserved. Every entry created by one command shares its
operation identity, recorded time, opaque non-empty source, and optional opaque external reference.

For each affected Portfolio, the application layer reads the persisted Ledger and assigns new sequences
immediately after its current maximum. Multi-entry commands receive increasing values in semantic entry order,
while each Portfolio in a transfer has an independent sequence.

If the persistence layer reports that persisted append order advanced before commit, the application layer
re-reads every affected Ledger, re-resolves implicit account locations, assigns new sequences, and retries the
whole business operation. Operation identity, entry identities, user inputs, source, external reference and
timestamps remain stable. Each attempt derives the transfer cost and snapshot from the newly read Ledger.
Only a sequence conflict is retryable. The third failed attempt raises a typed application error.

## Account location

Ordinary economic commands use NULL when there is no nonzero state, inherit the unique nonzero location when there
is one, and raise PortfolioConflictError when multiple locations have nonzero holdings or cash. Negative cash also
counts as nonzero. Transfer endpoints resolve independently and commit atomically. Correction always preserves the
target's location for both VOID and replacement, without ordinary location inference. Retry preserves the original
command time even if a competing write changed the account location.

## Coordination between callers

Each service instance holds its own asynchronous mutation lock until a submitted write finishes,
even if its caller cancels the request. A cancelled operation may have committed. The SQLite
transaction covers one ledger operation and its projections. Keep independent writers sequential when archiving,
renaming and recording entries. A check made in one process may become stale before a later write.
If a receipt is missing, compare the ledger before considering another submission.

The CLI and Agent adapters reject one-sided transfer corrections. The retained low-level Python
interfaces require callers to preserve the pair.
