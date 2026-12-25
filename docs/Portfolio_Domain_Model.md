# Portfolio Domain Model

## Scope and truth

A Portfolio is the user's actual logical investment state. It is independent of Sessions, Agent Memory, Broker accounts, target allocations, and backtest results. The optional client stores preferences and conversation memory separately.

The append-only Portfolio Ledger is authoritative history. Current Holdings and logical Cash are deterministic
projections rebuilt from active Ledger entries. The domain layer is a pure domain layer and does not persist
either history or projections.

## Portfolio metadata

A Portfolio has an id, name, optional description, base currency, timestamps, and an `ACTIVE` or `ARCHIVED`
status. Its base currency is the single accounting currency for the domain layer: all position cost, trade
consideration, and logical cash use it. An archived Portfolio is conceptually read-only and may later be
restored; the application layer enforces this restriction.

An optional strategy binding contains only a Workspace-relative source path and JSON-compatible parameters. It does not execute or validate a strategy and does not store target holdings or weights.

## Instruments and Broker separation

An instrument is identified by the provider-neutral pair `code + market`, such as `600519 + XSHG`. Provider-specific symbol formatting belongs at integration seams.

Portfolio Holdings are not Broker positions. A Portfolio may span several BrokerAccounts, and a BrokerAccount
may contain assets attributed to several Portfolios. Broker and BrokerAccount hold provider-neutral identity
metadata. The domain layer has no QMT, order, settlement, or reconciliation behavior.

## Logical cash

Cash is a logical Portfolio balance in `Portfolio.base_currency`. Explicit currency fields on cash entries
must equal that base currency. The domain layer performs no FX conversion or multi-currency cost accounting.
Logical cash does not represent Broker-specific available, frozen, withdrawable, settlement, or buying-power
balances. A `CASH_FLOW` uses a signed amount: positive for external capital entering the Portfolio and
negative for capital leaving it.

## Ledger contract

Each immutable Ledger entry records its entry id, operation id, Portfolio id, positive append sequence, entry
type, economic `effective_at`, InvestOrch `recorded_at`, opaque source, optional external reference, optional
BrokerAccount attribution, and typed payload. Entries from one logical operation may share an operation id.

Append/audit order is `sequence`. Active economic entries replay by the UTC instant of `effective_at`, then by `sequence` for ties. The Ledger retains the supplied offset. A backdated entry recomputes all later projections. A Ledger contains these entry types:

- `OPENING_POSITION`: initial quantity and known or unknown total cost.
- `OPENING_CASH`: initial logical cash.
- `TRADE`: an actual buy or sell fill, never an order or proposal.
- `CASH_FLOW`: external capital contribution or withdrawal.
- `INCOME`: investment-generated cash, with gross amount, tax, fees, and optional instrument attribution.
- `TRANSFER`: typed position or cash movement without a market trade.
- `ADJUSTMENT`: a newly recognized real-world resulting position or cash state.
- `VOID`: an append-only declaration that an earlier entry was recorded incorrectly.

A position transfer records the same quantity and cost on both sides under one operation ID. A cash transfer
moves logical cash without becoming income or a trade.

## Cost projection

Each account location holds its own positions. A sale or transfer can only draw from that location. A buy adds
one component with cost equal to the trade value plus commission, tax and other fees. Opening positions and
incoming transfers also contribute components. An adjustment sets a fresh quantity and cost.

A sale or transfer of `q` units from a holding of `Q` removes the fraction `q/Q` of **every** component's
quantity and cost. The remaining components keep the same relative weights. A full exit clears the holding.
A sale adds proceeds net of fees to cash. A position transfer leaves cash unchanged.

For example, buy 500 shares at 10 and 300 at 12 with no fees. After selling 200 shares, the holding contains
375 and 225 shares. Transferring 300 shares moves 187.5 and 112.5 shares of those original purchases, with
costs of 1,875 and 1,350. The transfer quantity is 300 and its total cost is 3,225.

The source always splits its current basis on replay. The destination replays its own incoming snapshot.
An incoming record with just a quantity and total cost contributes one component. A correction in the source
can change its remaining cost. It leaves the destination's history and basis unchanged. Both portfolios
still enforce sufficient quantity.

An unknown component cost makes the holding's cost and average unknown (`None`). Known components remain
available in the snapshot, including explicit zeroes. Aggregation sums the exact balances of every account.
Inputs use finite `Decimal` values. Replay uses `Fraction` for quantities, costs, fees and cash. Total and
average cost are displayed independently from exact values. Terminating decimals stay exact. Repeating values
round to 28 significant digits, with ties to even. The average is a derived display value.

## VOID and ADJUSTMENT

A valid `VOID` targets an existing earlier economic entry in the same Portfolio and BrokerAccount location
that has not already been voided. A VOID cannot target another VOID. The VOID itself has no economic effect,
and the target is excluded from replay without being edited or deleted. Correct truth is appended as an
ordinary replacement entry. Invalid target, ordering, Portfolio, and double-VOID relationships are domain
errors.

`VOID` means the previous record was wrong. `ADJUSTMENT` means the previous record was correct and a newly recognized real-world state must now be asserted. An event representable as a trade, transfer, cash flow, or income is not an adjustment.

## Related interfaces

Read [application operations](Portfolio_Application_Operations.md) for validation and paired writes,
[persistence](Portfolio_Persistence.md) for SQLite and migration rules, and the [Python API](API.md) for examples.
Broker identities provide attribution. Portfolio records never send orders.
