from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Callable, Iterable
from contextvars import copy_context
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Protocol

from investorch.portfolio import (
    CashAdjustment,
    CashFlow,
    CashTransfer,
    Income,
    InstrumentId,
    LedgerEntry,
    LedgerEntryType,
    OpeningCash,
    OpeningPosition,
    Portfolio,
    PortfolioNotFoundError,
    PortfolioSchemaError,
    PortfolioSequenceConflictError,
    PortfolioState,
    PortfolioStatus,
    PositionAdjustment,
    PositionTransfer,
    StrategyBinding,
    Trade,
    TradeSide,
    TransferDirection,
    Void,
    append_ledger_operation,
    create_portfolio,
    get_portfolio,
    get_portfolio_state,
    get_portfolio_state_with_attribution,
    list_ledger_entries,
    list_portfolios,
    update_portfolio_metadata,
)
from investorch.portfolio.domain import LedgerPayload, PortfolioStateWithAttribution
from investorch.portfolio.ledger import position_transfer_payloads
from investorch.portfolio.schema import PortfolioConflictError

logger = logging.getLogger(__name__)


class PortfolioOperationError(RuntimeError):
    """Base error for Portfolio application use-case failures."""


class PortfolioArchivedError(PortfolioOperationError):
    """Raised when a frozen Portfolio receives a mutation."""


class PortfolioAlreadyArchivedError(PortfolioOperationError):
    """Raised when an archived Portfolio is archived again."""


class PortfolioAlreadyActiveError(PortfolioOperationError):
    """Raised when an active Portfolio is restored."""


class PortfolioAlreadyInitializedError(PortfolioOperationError):
    """Raised when opening state is requested after Ledger history exists."""


class PortfolioSequenceRetryExhaustedError(PortfolioOperationError):
    """Raised when Ledger append sequence conflicts exhaust their retry limit."""


class PortfolioCorrectionError(PortfolioOperationError):
    """Raised when a requested Ledger correction is not valid."""


class PortfolioTransferCurrencyError(PortfolioOperationError):
    """Raised when an internal transfer crosses base currencies."""


@dataclass(frozen=True, slots=True)
class PortfolioMutationResult:
    operation_id: str
    entries: tuple[LedgerEntry, ...]
    states: dict[str, PortfolioState]


class _AutoBrokerAccount:
    pass


_AUTO_BROKER_ACCOUNT = _AutoBrokerAccount()


@dataclass(frozen=True, slots=True)
class _EntryDraft:
    entry_id: str
    portfolio_id: str
    entry_type: LedgerEntryType
    effective_at: datetime | None
    payload: LedgerPayload
    broker_account_id: str | _AutoBrokerAccount | None = None


class _Unset:
    pass


_UNSET = _Unset()


class PortfolioPaths(Protocol):
    @property
    def portfolio_db(self) -> Path: ...


async def _run_write[T, *Args](operation: Callable[[*Args], T], *args: *Args) -> T:
    """Hold the caller's mutation lock until the SQLite worker actually exits."""
    worker = asyncio.get_running_loop().run_in_executor(None, copy_context().run, operation, *args)
    cancelled = None
    while not worker.done():
        try:
            # wait leaves the executor future alone even on repeated cancellation.
            await asyncio.wait((worker,))
        except asyncio.CancelledError as exc:
            cancelled = exc
    if cancelled is not None:
        raise cancelled from worker.exception()
    return worker.result()


class PortfolioOperations:
    """Manage a ledger through short-lived storage calls on one instance."""

    def __init__(self, *, config: PortfolioPaths) -> None:
        self._paths = config
        self._path = config.portfolio_db.resolve()
        self._mutation_lock = asyncio.Lock()

    @property
    def _database(self) -> Path:
        # Re-evaluate the original root constraint on each storage call. A
        # cached absolute path alone can be redirected by replacing a parent.
        try:
            path = self._paths.portfolio_db
            if path.is_file() and path.resolve() == self._path:
                return self._path
        except (ValueError, RuntimeError, OSError):
            pass
        raise PortfolioSchemaError("Portfolio database is missing or unsafe. Restore a verified backup.")

    async def get(self, portfolio_id: str) -> Portfolio:
        portfolio = await asyncio.to_thread(get_portfolio, self._database, portfolio_id)
        if portfolio is None:
            raise PortfolioNotFoundError(f"Portfolio not found: {portfolio_id}")
        return portfolio

    async def list(self, *, include_archived: bool = False) -> list[Portfolio]:
        return await asyncio.to_thread(
            list_portfolios,
            self._database,
            include_archived=include_archived,
        )

    async def get_state(self, portfolio_id: str) -> PortfolioState:
        return await asyncio.to_thread(get_portfolio_state, self._database, portfolio_id)

    async def list_ledger(self, portfolio_id: str) -> list[LedgerEntry]:
        await self.get(portfolio_id)
        return await asyncio.to_thread(list_ledger_entries, self._database, portfolio_id)

    async def create(
        self,
        *,
        name: str,
        base_currency: str,
        description: str | None = None,
        strategy_binding: StrategyBinding | None = None,
    ) -> Portfolio:
        async with self._mutation_lock:
            now = datetime.now(UTC)
            portfolio = Portfolio(
                id=uuid.uuid4().hex,
                name=name,
                base_currency=base_currency,
                created_at=now,
                updated_at=now,
                description=description,
                status=PortfolioStatus.ACTIVE,
                strategy_binding=strategy_binding,
            )
            await _run_write(create_portfolio, self._database, portfolio)
        logger.info("Created Portfolio %s", portfolio.id)
        return portfolio

    async def update_metadata(
        self,
        portfolio_id: str,
        *,
        name: str | _Unset = _UNSET,
        description: str | _Unset | None = _UNSET,
        strategy_binding: StrategyBinding | _Unset | None = _UNSET,
    ) -> Portfolio:
        async with self._mutation_lock:
            portfolio = await self.get(portfolio_id)
            _require_active(portfolio)
            if isinstance(name, _Unset) and isinstance(description, _Unset) and isinstance(strategy_binding, _Unset):
                return portfolio
            updated = replace(
                portfolio,
                name=portfolio.name if isinstance(name, _Unset) else name,
                description=portfolio.description if isinstance(description, _Unset) else description,
                strategy_binding=(
                    portfolio.strategy_binding if isinstance(strategy_binding, _Unset) else strategy_binding
                ),
                updated_at=datetime.now(UTC),
            )
            await _run_write(update_portfolio_metadata, self._database, updated)
        logger.info("Updated Portfolio %s", portfolio_id)
        return updated

    async def archive(self, portfolio_id: str) -> Portfolio:
        async with self._mutation_lock:
            portfolio = await self.get(portfolio_id)
            if portfolio.status is PortfolioStatus.ARCHIVED:
                raise PortfolioAlreadyArchivedError(f"Portfolio is already archived: {portfolio_id}")
            archived = replace(portfolio, status=PortfolioStatus.ARCHIVED, updated_at=datetime.now(UTC))
            await _run_write(update_portfolio_metadata, self._database, archived)
        logger.info("Archived Portfolio %s", portfolio_id)
        return archived

    async def restore(self, portfolio_id: str) -> Portfolio:
        async with self._mutation_lock:
            portfolio = await self.get(portfolio_id)
            if portfolio.status is PortfolioStatus.ACTIVE:
                raise PortfolioAlreadyActiveError(f"Portfolio is already active: {portfolio_id}")
            restored = replace(portfolio, status=PortfolioStatus.ACTIVE, updated_at=datetime.now(UTC))
            await _run_write(update_portfolio_metadata, self._database, restored)
        logger.info("Restored Portfolio %s", portfolio_id)
        return restored

    async def initialize(
        self,
        portfolio_id: str,
        *,
        cash: Decimal | None = None,
        positions: Iterable[OpeningPosition] = (),
        effective_at: datetime | None = None,
        source: str,
        external_ref: str | None = None,
    ) -> PortfolioMutationResult:
        positions = tuple(positions)
        if cash is None and not positions:
            raise PortfolioOperationError("Portfolio initialization requires opening state")
        recorded_at = datetime.now(UTC)
        effective_at = recorded_at if effective_at is None else effective_at
        operation_id = uuid.uuid4().hex

        async with self._mutation_lock:
            portfolio = await self.get(portfolio_id)
            _require_active(portfolio)
            payloads: list[tuple[LedgerEntryType, LedgerPayload]] = []
            if cash is not None:
                payloads.append((LedgerEntryType.OPENING_CASH, OpeningCash(portfolio.base_currency, cash)))
            payloads.extend((LedgerEntryType.OPENING_POSITION, position) for position in positions)
            drafts = tuple(
                _EntryDraft(
                    entry_id=uuid.uuid4().hex,
                    portfolio_id=portfolio_id,
                    entry_type=entry_type,
                    effective_at=effective_at,
                    payload=payload,
                )
                for entry_type, payload in payloads
            )

            def validate(
                portfolios: dict[str, Portfolio],
                ledgers: dict[str, list[LedgerEntry]],
            ) -> None:
                _require_active(portfolios[portfolio_id])
                if ledgers[portfolio_id]:
                    raise PortfolioAlreadyInitializedError(f"Portfolio is already initialized: {portfolio_id}")

            result = await self._append_operation(
                operation_id=operation_id,
                recorded_at=recorded_at,
                source=source,
                external_ref=external_ref,
                drafts=drafts,
                validate=validate,
            )
        logger.info("Initialized Portfolio operation %s for %s", operation_id, portfolio_id)
        return result

    async def record_trade(
        self,
        portfolio_id: str,
        *,
        instrument: InstrumentId,
        side: TradeSide,
        quantity: Decimal,
        price: Decimal,
        commission: Decimal = Decimal(0),
        tax: Decimal = Decimal(0),
        other_fee: Decimal = Decimal(0),
        effective_at: datetime | None = None,
        source: str,
        external_ref: str | None = None,
    ) -> PortfolioMutationResult:
        return await self._record_single(
            portfolio_id=portfolio_id,
            entry_type=LedgerEntryType.TRADE,
            payload_factory=lambda _portfolio: Trade(
                instrument,
                side,
                quantity,
                price,
                commission,
                tax,
                other_fee,
            ),
            effective_at=effective_at,
            source=source,
            external_ref=external_ref,
        )

    async def record_cash_flow(
        self,
        portfolio_id: str,
        *,
        amount: Decimal,
        effective_at: datetime | None = None,
        source: str,
        external_ref: str | None = None,
    ) -> PortfolioMutationResult:
        return await self._record_single(
            portfolio_id=portfolio_id,
            entry_type=LedgerEntryType.CASH_FLOW,
            payload_factory=lambda portfolio: CashFlow(portfolio.base_currency, amount),
            effective_at=effective_at,
            source=source,
            external_ref=external_ref,
        )

    async def record_income(
        self,
        portfolio_id: str,
        *,
        gross_amount: Decimal,
        tax: Decimal = Decimal(0),
        other_fee: Decimal = Decimal(0),
        instrument: InstrumentId | None = None,
        effective_at: datetime | None = None,
        source: str,
        external_ref: str | None = None,
    ) -> PortfolioMutationResult:
        return await self._record_single(
            portfolio_id=portfolio_id,
            entry_type=LedgerEntryType.INCOME,
            payload_factory=lambda portfolio: Income(
                portfolio.base_currency,
                gross_amount,
                tax,
                other_fee,
                instrument,
            ),
            effective_at=effective_at,
            source=source,
            external_ref=external_ref,
        )

    async def adjust_position(
        self,
        portfolio_id: str,
        *,
        instrument: InstrumentId,
        resulting_quantity: Decimal,
        resulting_total_cost: Decimal | None,
        reason: str,
        effective_at: datetime | None = None,
        source: str,
        external_ref: str | None = None,
    ) -> PortfolioMutationResult:
        return await self._record_single(
            portfolio_id=portfolio_id,
            entry_type=LedgerEntryType.ADJUSTMENT,
            payload_factory=lambda _portfolio: PositionAdjustment(
                instrument,
                resulting_quantity,
                resulting_total_cost,
                reason,
            ),
            effective_at=effective_at,
            source=source,
            external_ref=external_ref,
        )

    async def adjust_cash(
        self,
        portfolio_id: str,
        *,
        resulting_amount: Decimal,
        reason: str,
        effective_at: datetime | None = None,
        source: str,
        external_ref: str | None = None,
    ) -> PortfolioMutationResult:
        return await self._record_single(
            portfolio_id=portfolio_id,
            entry_type=LedgerEntryType.ADJUSTMENT,
            payload_factory=lambda portfolio: CashAdjustment(
                portfolio.base_currency,
                resulting_amount,
                reason,
            ),
            effective_at=effective_at,
            source=source,
            external_ref=external_ref,
        )

    async def correct_entry(
        self,
        portfolio_id: str,
        *,
        target_entry_id: str,
        replacement_payload: LedgerPayload,
        effective_at: datetime | None = None,
        reason: str,
        source: str,
        external_ref: str | None = None,
    ) -> PortfolioMutationResult:
        recorded_at = datetime.now(UTC)
        operation_id = uuid.uuid4().hex
        async with self._mutation_lock:
            portfolio = await self.get(portfolio_id)
            _require_active(portfolio)
            ledger = await asyncio.to_thread(list_ledger_entries, self._database, portfolio_id)
            target = _correction_target(ledger, target_entry_id)
            if isinstance(replacement_payload, Void):
                raise PortfolioCorrectionError("correction replacement cannot be VOID")
            replacement_type = _entry_type_for_payload(replacement_payload)
            replacement_effective_at = target.effective_at if effective_at is None else effective_at
            drafts = (
                _EntryDraft(
                    entry_id=uuid.uuid4().hex,
                    portfolio_id=portfolio_id,
                    entry_type=LedgerEntryType.VOID,
                    effective_at=target.effective_at,
                    payload=Void(target_entry_id, reason),
                    broker_account_id=target.broker_account_id,
                ),
                _EntryDraft(
                    entry_id=uuid.uuid4().hex,
                    portfolio_id=portfolio_id,
                    entry_type=replacement_type,
                    effective_at=replacement_effective_at,
                    payload=replacement_payload,
                    broker_account_id=target.broker_account_id,
                ),
            )

            def validate(
                portfolios: dict[str, Portfolio],
                ledgers: dict[str, list[LedgerEntry]],
            ) -> None:
                _require_active(portfolios[portfolio_id])
                _correction_target(ledgers[portfolio_id], target_entry_id)

            result = await self._append_operation(
                operation_id=operation_id,
                recorded_at=recorded_at,
                source=source,
                external_ref=external_ref,
                drafts=drafts,
                validate=validate,
            )
        logger.info("Corrected Portfolio entry operation %s for %s", operation_id, portfolio_id)
        return result

    async def transfer_position(
        self,
        *,
        source_portfolio_id: str,
        destination_portfolio_id: str,
        instrument: InstrumentId,
        quantity: Decimal,
        effective_at: datetime | None = None,
        source: str,
        external_ref: str | None = None,
    ) -> PortfolioMutationResult:
        return await self._record_transfer(
            source_portfolio_id=source_portfolio_id,
            destination_portfolio_id=destination_portfolio_id,
            payload_factory=lambda _source_portfolio, _destination: (
                PositionTransfer(instrument, TransferDirection.OUT, quantity, None),
                PositionTransfer(instrument, TransferDirection.IN, quantity, None),
            ),
            effective_at=effective_at,
            source=source,
            external_ref=external_ref,
        )

    async def transfer_cash(
        self,
        *,
        source_portfolio_id: str,
        destination_portfolio_id: str,
        amount: Decimal,
        effective_at: datetime | None = None,
        source: str,
        external_ref: str | None = None,
    ) -> PortfolioMutationResult:
        return await self._record_transfer(
            source_portfolio_id=source_portfolio_id,
            destination_portfolio_id=destination_portfolio_id,
            payload_factory=lambda source_portfolio, _destination: (
                CashTransfer(source_portfolio.base_currency, TransferDirection.OUT, amount),
                CashTransfer(source_portfolio.base_currency, TransferDirection.IN, amount),
            ),
            effective_at=effective_at,
            source=source,
            external_ref=external_ref,
        )

    async def _record_transfer(
        self,
        *,
        source_portfolio_id: str,
        destination_portfolio_id: str,
        payload_factory: Callable[[Portfolio, Portfolio], tuple[LedgerPayload, LedgerPayload]],
        effective_at: datetime | None,
        source: str,
        external_ref: str | None,
    ) -> PortfolioMutationResult:
        if source_portfolio_id == destination_portfolio_id:
            raise PortfolioOperationError("Portfolio transfer requires distinct source and destination")
        recorded_at = datetime.now(UTC)
        operation_id = uuid.uuid4().hex
        async with self._mutation_lock:
            source_portfolio = await self.get(source_portfolio_id)
            destination_portfolio = await self.get(destination_portfolio_id)
            _validate_transfer(source_portfolio, destination_portfolio)
            outgoing, incoming = payload_factory(source_portfolio, destination_portfolio)
            drafts = (
                _EntryDraft(
                    entry_id=uuid.uuid4().hex,
                    portfolio_id=source_portfolio_id,
                    entry_type=LedgerEntryType.TRANSFER,
                    effective_at=effective_at,
                    payload=outgoing,
                    broker_account_id=_AUTO_BROKER_ACCOUNT,
                ),
                _EntryDraft(
                    entry_id=uuid.uuid4().hex,
                    portfolio_id=destination_portfolio_id,
                    entry_type=LedgerEntryType.TRANSFER,
                    effective_at=effective_at,
                    payload=incoming,
                    broker_account_id=_AUTO_BROKER_ACCOUNT,
                ),
            )

            def validate(
                portfolios: dict[str, Portfolio],
                _ledgers: dict[str, list[LedgerEntry]],
            ) -> None:
                _validate_transfer(
                    portfolios[source_portfolio_id],
                    portfolios[destination_portfolio_id],
                )

            result = await self._append_operation(
                operation_id=operation_id,
                recorded_at=recorded_at,
                source=source,
                external_ref=external_ref,
                drafts=drafts,
                validate=validate,
            )
        logger.info(
            "Transferred Portfolio operation=%s source=%s destination=%s",
            operation_id,
            source_portfolio_id,
            destination_portfolio_id,
        )
        return result

    async def _record_single(
        self,
        *,
        portfolio_id: str,
        entry_type: LedgerEntryType,
        payload_factory: Callable[[Portfolio], LedgerPayload],
        effective_at: datetime | None,
        source: str,
        external_ref: str | None,
    ) -> PortfolioMutationResult:
        recorded_at = datetime.now(UTC)
        operation_id = uuid.uuid4().hex
        async with self._mutation_lock:
            portfolio = await self.get(portfolio_id)
            _require_active(portfolio)
            drafts = (
                _EntryDraft(
                    entry_id=uuid.uuid4().hex,
                    portfolio_id=portfolio_id,
                    entry_type=entry_type,
                    effective_at=effective_at,
                    payload=payload_factory(portfolio),
                    broker_account_id=_AUTO_BROKER_ACCOUNT,
                ),
            )

            def validate(
                portfolios: dict[str, Portfolio],
                _ledgers: dict[str, list[LedgerEntry]],
            ) -> None:
                _require_active(portfolios[portfolio_id])

            result = await self._append_operation(
                operation_id=operation_id,
                recorded_at=recorded_at,
                source=source,
                external_ref=external_ref,
                drafts=drafts,
                validate=validate,
            )
        logger.info("Recorded Portfolio operation %s for %s", operation_id, portfolio_id)
        return result

    async def _append_operation(
        self,
        *,
        operation_id: str,
        recorded_at: datetime,
        source: str,
        external_ref: str | None,
        drafts: tuple[_EntryDraft, ...],
        validate: Callable[[dict[str, Portfolio], dict[str, list[LedgerEntry]]], None] | None = None,
    ) -> PortfolioMutationResult:
        portfolio_ids = tuple(dict.fromkeys(draft.portfolio_id for draft in drafts))
        for attempt in range(3):
            portfolios = {portfolio_id: await self.get(portfolio_id) for portfolio_id in portfolio_ids}
            ledgers = {
                portfolio_id: await asyncio.to_thread(
                    list_ledger_entries,
                    self._database,
                    portfolio_id,
                )
                for portfolio_id in portfolio_ids
            }
            if validate is not None:
                validate(portfolios, ledgers)
            # Read Ledger before state: concurrent economic changes force a sequence
            # conflict and a fresh location resolution on the next attempt.
            locations = {}
            for draft in drafts:
                if isinstance(draft.broker_account_id, _AutoBrokerAccount) and draft.portfolio_id not in locations:
                    state = await asyncio.to_thread(
                        get_portfolio_state_with_attribution, self._database, draft.portfolio_id
                    )
                    locations[draft.portfolio_id] = _unique_economic_location(state)
            resolved_drafts = tuple(
                replace(draft, broker_account_id=locations[draft.portfolio_id])
                if isinstance(draft.broker_account_id, _AutoBrokerAccount)
                else draft
                for draft in drafts
            )
            entries = _assign_sequences(
                operation_id=operation_id,
                recorded_at=recorded_at,
                source=source,
                external_ref=external_ref,
                drafts=resolved_drafts,
                ledgers=ledgers,
            )
            if isinstance(entries[0].payload, PositionTransfer):
                outgoing, incoming = entries
                source_id = outgoing.portfolio_id
                debit, credit = await asyncio.to_thread(
                    position_transfer_payloads, portfolios[source_id], ledgers[source_id], outgoing
                )
                entries = replace(outgoing, payload=debit), replace(incoming, payload=credit)
            try:
                states = await _run_write(
                    append_ledger_operation,
                    self._database,
                    entries,
                )
            except PortfolioSequenceConflictError as exc:
                if attempt == 2:
                    raise PortfolioSequenceRetryExhaustedError(
                        f"Portfolio Ledger sequence retry exhausted for operation {operation_id}"
                    ) from exc
                continue
            return PortfolioMutationResult(operation_id, entries, states)
        raise AssertionError("unreachable")


def _require_active(portfolio: Portfolio) -> None:
    if portfolio.status is PortfolioStatus.ARCHIVED:
        raise PortfolioArchivedError(f"Portfolio is archived: {portfolio.id}")


def _validate_transfer(source: Portfolio, destination: Portfolio) -> None:
    _require_active(source)
    _require_active(destination)
    if source.base_currency != destination.base_currency:
        raise PortfolioTransferCurrencyError(
            f"Portfolio transfer requires one base currency: {source.base_currency} != {destination.base_currency}"
        )


def _assign_sequences(
    *,
    operation_id: str,
    recorded_at: datetime,
    source: str,
    external_ref: str | None,
    drafts: tuple[_EntryDraft, ...],
    ledgers: dict[str, list[LedgerEntry]],
) -> tuple[LedgerEntry, ...]:
    next_sequences = {
        portfolio_id: max((entry.sequence for entry in entries), default=0) + 1
        for portfolio_id, entries in ledgers.items()
    }
    assigned: list[LedgerEntry] = []
    for draft in drafts:
        if isinstance(draft.broker_account_id, _AutoBrokerAccount):
            raise AssertionError("AUTO location must be resolved before sequence assignment")
        sequence = next_sequences[draft.portfolio_id]
        assigned.append(
            LedgerEntry(
                entry_id=draft.entry_id,
                operation_id=operation_id,
                portfolio_id=draft.portfolio_id,
                sequence=sequence,
                entry_type=draft.entry_type,
                effective_at=recorded_at if draft.effective_at is None else draft.effective_at,
                recorded_at=recorded_at,
                source=source,
                external_ref=external_ref,
                payload=draft.payload,
                broker_account_id=draft.broker_account_id,
            )
        )
        next_sequences[draft.portfolio_id] += 1
    return tuple(assigned)


_PAYLOAD_ENTRY_TYPES: dict[type, LedgerEntryType] = {
    OpeningPosition: LedgerEntryType.OPENING_POSITION,
    OpeningCash: LedgerEntryType.OPENING_CASH,
    Trade: LedgerEntryType.TRADE,
    CashFlow: LedgerEntryType.CASH_FLOW,
    Income: LedgerEntryType.INCOME,
    PositionTransfer: LedgerEntryType.TRANSFER,
    CashTransfer: LedgerEntryType.TRANSFER,
    PositionAdjustment: LedgerEntryType.ADJUSTMENT,
    CashAdjustment: LedgerEntryType.ADJUSTMENT,
}


def _entry_type_for_payload(payload: LedgerPayload) -> LedgerEntryType:
    try:
        return _PAYLOAD_ENTRY_TYPES[type(payload)]
    except KeyError as exc:
        raise PortfolioCorrectionError("correction replacement must be an ordinary Ledger payload") from exc


def _correction_target(ledger: list[LedgerEntry], target_entry_id: str) -> LedgerEntry:
    target = next((entry for entry in ledger if entry.entry_id == target_entry_id), None)
    if target is None:
        raise PortfolioCorrectionError(f"correction target not found: {target_entry_id}")
    if target.entry_type is LedgerEntryType.VOID:
        raise PortfolioCorrectionError(f"correction cannot use a VOID target: {target_entry_id}")
    return target


def _unique_economic_location(state: PortfolioStateWithAttribution) -> str | None:
    locations = [
        identifier
        for identifier, account in state.accounts.items()
        if any(holding.quantity != 0 for holding in account.holdings.values())
        or any(amount != 0 for amount in account.cash.values())
    ]
    if len(locations) > 1:
        raise PortfolioConflictError("Portfolio economic location is ambiguous across BrokerAccounts")
    return locations[0] if locations else None
