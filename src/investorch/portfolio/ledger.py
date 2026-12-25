from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from fractions import Fraction

from investorch.portfolio.basis import Acquisition, Position, TransferSnapshot, add_cost, decimal_value
from investorch.portfolio.domain import (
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
    OpeningCash,
    OpeningPosition,
    Portfolio,
    PortfolioAccountState,
    PortfolioState,
    PortfolioStateWithAttribution,
    PositionAdjustment,
    PositionTransfer,
    Trade,
    TradeSide,
    TransferDirection,
    Void,
)

_UTC_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
type _EconomicKey = tuple[datetime | timedelta, int]


def _economic_key(entry: LedgerEntry) -> _EconomicKey:
    # A UTC-relative duration respects fold and can extend past the calendar limits.
    # Keep naive wall times comparable only with other naive times.
    when = entry.effective_at
    return (when if when.utcoffset() is None else when - _UTC_EPOCH, entry.sequence)


def project_portfolio(portfolio: Portfolio, entries: Iterable[LedgerEntry]) -> PortfolioState:
    """Return aggregate state, preserving legacy unallocated accounting."""
    return project_portfolio_with_attribution(portfolio, entries).aggregate


def project_portfolio_with_attribution(
    portfolio: Portfolio, entries: Iterable[LedgerEntry]
) -> PortfolioStateWithAttribution:
    """Evaluate each execution location once and sum its assets into aggregate state.

    Cost is local to an account: a sale never consumes another account's basis.
    Unknown cost in any remaining slice makes aggregate cost unknown.
    """
    slices = _replay(portfolio, entries)
    accounts = {
        account_id: PortfolioAccountState(
            portfolio.id,
            account_id,
            {instrument: _holding(instrument, position) for instrument, position in account.positions.items()},
            _cash_values(account.cash),
        )
        for account_id, account in slices.items()
        if account.positions or account.cash
    }
    return PortfolioStateWithAttribution(aggregate_accounts(portfolio.id, accounts.values()), accounts)


def _holding(instrument: InstrumentId, position: Position) -> HoldingState:
    basis = position.basis
    if isinstance(basis, Acquisition) and position.quantity == basis.quantity and not isinstance(basis.cost, Fraction):
        return HoldingState(instrument, basis.quantity, basis.cost)
    return HoldingState.from_exact(instrument, decimal_value(position.quantity), position.cost)


def aggregate_accounts(portfolio_id: str, accounts: Iterable[PortfolioAccountState]) -> PortfolioState:
    """Sum the exact bases in the same way for projection and on-disk verification."""
    holdings: dict[InstrumentId, HoldingState] = {}
    cash: _Cash = {}
    for account in accounts:
        for instrument, holding in account.holdings.items():
            current = holdings.get(instrument)
            if current is None:
                holdings[instrument] = holding
            else:
                quantity = Fraction(current.quantity) + Fraction(holding.quantity)
                cost = add_cost(current.exact_cost, holding.exact_cost)
                holdings[instrument] = HoldingState.from_exact(instrument, decimal_value(quantity), cost)
        for currency, amount in account.cash.items():
            _add_cash(cash, currency, Fraction(amount), _places(amount))
    return PortfolioState(portfolio_id, holdings, _cash_values(cash))


# Retain input decimal places for the cash receipt independently of arithmetic.
type _Cash = dict[str, tuple[Fraction, int]]


def _places(value: Decimal) -> int:
    return -value.as_tuple().exponent


def _add_cash(cash: _Cash, currency: str, amount: Fraction, places: int) -> None:
    current, scale = cash.get(currency, (Fraction(), 0))
    cash[currency] = current + amount, max(scale, places)


def _cash_values(cash: _Cash) -> dict[str, Decimal]:
    return {currency: decimal_value(amount, places=scale) for currency, (amount, scale) in cash.items()}


@dataclass
class _Account:
    positions: dict[InstrumentId, Position] = field(default_factory=dict)
    cash: _Cash = field(default_factory=dict)

    def add(self, instrument: InstrumentId, incoming: Position) -> None:
        current = self.positions.get(instrument)
        self.positions[instrument] = incoming if current is None else current.join(incoming)

    def remove(self, instrument: InstrumentId, quantity: Decimal) -> Position:
        current = self.positions.get(instrument)
        if current is None or current.quantity < quantity:
            raise InsufficientPositionError(f"insufficient position for {instrument.code} on {instrument.market}")
        remaining, removed = current.split(Fraction(quantity))
        if remaining is None:
            del self.positions[instrument]
        else:
            self.positions[instrument] = remaining
        return removed


def position_transfer_payloads(
    portfolio: Portfolio, entries: Iterable[LedgerEntry], outgoing: LedgerEntry
) -> tuple[PositionTransfer, PositionTransfer]:
    """Freeze the proportional basis immediately before this proposed source entry."""
    intent = outgoing.payload
    if not isinstance(intent, PositionTransfer) or intent.direction is not TransferDirection.OUT:
        raise InvalidLedgerError("expected an outgoing position transfer")
    accounts = _replay(portfolio, entries, before=_economic_key(outgoing))
    account = accounts.get(outgoing.broker_account_id, _Account())
    removed = account.remove(intent.instrument, intent.quantity)
    cost = None if removed.cost is None else decimal_value(removed.cost)
    return (
        PositionTransfer(intent.instrument, TransferDirection.OUT, intent.quantity, cost, exact_cost=removed.cost),
        PositionTransfer(
            intent.instrument,
            TransferDirection.IN,
            intent.quantity,
            cost,
            exact_cost=removed.cost,
            snapshot=TransferSnapshot.capture(removed),
        ),
    )


def _replay(
    portfolio: Portfolio, entries: Iterable[LedgerEntry], *, before: _EconomicKey | None = None
) -> dict[str | None, _Account]:
    ledger = tuple(entries)
    _validate_entry_types(ledger)
    voided_entry_ids = _resolve_voids(ledger)
    _validate_ledger_context(portfolio, ledger)
    active_entries = sorted(
        (
            entry
            for entry in ledger
            if entry.entry_id not in voided_entry_ids and entry.entry_type is not LedgerEntryType.VOID
        ),
        key=_economic_key,
    )

    slices: dict[str | None, _Account] = {}
    for entry in active_entries:
        if before is not None and _economic_key(entry) >= before:
            break
        account = slices.setdefault(entry.broker_account_id, _Account())
        _apply_entry(portfolio, entry, account)
    return slices


def _validate_entry_types(ledger: tuple[LedgerEntry, ...]) -> None:
    if any(not isinstance(entry, LedgerEntry) for entry in ledger):
        raise InvalidLedgerError("entries must contain only LedgerEntry values")


def _validate_ledger_context(portfolio: Portfolio, ledger: tuple[LedgerEntry, ...]) -> None:
    for entry in ledger:
        if entry.portfolio_id != portfolio.id:
            raise InvalidLedgerError(f"entry {entry.entry_id} belongs to a different Portfolio")

        currency = _explicit_currency(entry)
        if currency is not None and currency != portfolio.base_currency:
            raise CurrencyMismatchError(
                f"entry {entry.entry_id} uses {currency}, expected Portfolio base currency {portfolio.base_currency}"
            )


def _explicit_currency(entry: LedgerEntry) -> str | None:
    payload = entry.payload
    if isinstance(payload, OpeningCash | CashFlow | Income | CashTransfer | CashAdjustment):
        return payload.currency
    return None


def _resolve_voids(ledger: tuple[LedgerEntry, ...]) -> set[str]:
    entries_by_id: dict[str, LedgerEntry] = {}
    sequences: set[int] = set()
    voided_entry_ids: set[str] = set()

    for entry in sorted(ledger, key=lambda candidate: candidate.sequence):
        if entry.entry_id in entries_by_id:
            raise InvalidLedgerError(f"duplicate entry_id: {entry.entry_id}")
        if entry.sequence in sequences:
            raise InvalidLedgerError(f"duplicate sequence: {entry.sequence}")

        if isinstance(entry.payload, Void):
            target = entries_by_id.get(entry.payload.target_entry_id)
            if target is None:
                raise InvalidVoidError(f"VOID {entry.entry_id} must target an existing earlier entry")
            if target.entry_type is LedgerEntryType.VOID:
                raise InvalidVoidError(f"VOID {entry.entry_id} cannot target another VOID")
            if target.portfolio_id != entry.portfolio_id:
                raise InvalidVoidError(f"VOID {entry.entry_id} must target an entry in the same Portfolio")
            if target.broker_account_id != entry.broker_account_id:
                raise InvalidVoidError(f"VOID {entry.entry_id} must target the same BrokerAccount location")
            if target.entry_id in voided_entry_ids:
                raise InvalidVoidError(f"entry {target.entry_id} is already voided")
            voided_entry_ids.add(target.entry_id)

        entries_by_id[entry.entry_id] = entry
        sequences.add(entry.sequence)

    return voided_entry_ids


def _apply_entry(portfolio: Portfolio, entry: LedgerEntry, account: _Account) -> None:
    payload = entry.payload
    cash = account.cash
    if isinstance(payload, OpeningPosition):
        account.add(payload.instrument, Position.acquire(entry.entry_id, payload.quantity, payload.total_cost))
    elif isinstance(payload, OpeningCash | CashFlow):
        _add_cash(cash, payload.currency, Fraction(payload.amount), _places(payload.amount))
    elif isinstance(payload, Trade):
        _apply_trade(portfolio, account, entry.entry_id, payload)
    elif isinstance(payload, Income):
        net = Fraction(payload.gross_amount) - Fraction(payload.tax) - Fraction(payload.other_fee)
        _add_cash(
            cash, payload.currency, net, max(map(_places, (payload.gross_amount, payload.tax, payload.other_fee)))
        )
    elif isinstance(payload, PositionTransfer):
        if payload.direction is TransferDirection.IN:
            incoming = (
                payload.snapshot.position
                if payload.snapshot is not None
                else Position.acquire(entry.entry_id, payload.quantity, payload.exact_cost)
            )
            account.add(payload.instrument, incoming)
        else:
            account.remove(payload.instrument, payload.quantity)
    elif isinstance(payload, CashTransfer):
        amount = Fraction(payload.amount)
        if payload.direction is TransferDirection.OUT:
            amount = -amount
        _add_cash(cash, payload.currency, amount, _places(payload.amount))
    elif isinstance(payload, PositionAdjustment):
        if payload.resulting_quantity == 0:
            account.positions.pop(payload.instrument, None)
        else:
            account.positions[payload.instrument] = Position.acquire(
                entry.entry_id, payload.resulting_quantity, payload.resulting_total_cost
            )
    elif isinstance(payload, CashAdjustment):
        cash[payload.currency] = Fraction(payload.resulting_amount), _places(payload.resulting_amount)


def _apply_trade(portfolio: Portfolio, account: _Account, entry_id: str, trade: Trade) -> None:
    gross = Fraction(trade.quantity) * Fraction(trade.price)
    fees = Fraction(trade.commission) + Fraction(trade.tax) + Fraction(trade.other_fee)
    places = max(
        _places(trade.quantity) + _places(trade.price), *map(_places, (trade.commission, trade.tax, trade.other_fee))
    )
    if trade.side is TradeSide.BUY:
        cost = gross + fees
        account.add(trade.instrument, Position.acquire(entry_id, trade.quantity, decimal_value(cost, places=places)))
        _add_cash(account.cash, portfolio.base_currency, -cost, places)
    else:
        account.remove(trade.instrument, trade.quantity)
        _add_cash(account.cash, portfolio.base_currency, gross - fees, places)
