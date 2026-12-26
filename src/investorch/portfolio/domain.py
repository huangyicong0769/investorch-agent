from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from fractions import Fraction
from pathlib import PurePosixPath, PureWindowsPath

from investorch.portfolio.basis import Cost, TransferSnapshot, decimal_value


class PortfolioDomainError(ValueError):
    """Base error for invalid Portfolio domain data or operations."""


class InvalidLedgerError(PortfolioDomainError):
    """Raised when Ledger entries cannot form a valid Portfolio history."""


class CurrencyMismatchError(InvalidLedgerError):
    """Raised when a cash entry does not use the Portfolio base currency."""


class InvalidVoidError(InvalidLedgerError):
    """Raised when a VOID relationship violates Ledger rules."""


class InsufficientPositionError(InvalidLedgerError):
    """Raised when an entry would create an unsupported short position."""


def _require_text(value: object, name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise PortfolioDomainError(f"{name} must not be empty")


def _require_datetime(value: object, name: str) -> None:
    if not isinstance(value, datetime):
        raise PortfolioDomainError(f"{name} must be a datetime")


def _require_decimal(value: object, name: str) -> Decimal:
    if not isinstance(value, Decimal):
        raise PortfolioDomainError(f"{name} must be a Decimal")
    if not value.is_finite():
        raise PortfolioDomainError(f"{name} must be finite")
    return value


def _require_positive(value: object, name: str) -> None:
    if _require_decimal(value, name) <= 0:
        raise PortfolioDomainError(f"{name} must be positive")


def _require_non_negative(value: object, name: str) -> None:
    if _require_decimal(value, name) < 0:
        raise PortfolioDomainError(f"{name} must not be negative")


def _require_optional_non_negative(value: object, name: str) -> None:
    if value is not None:
        _require_non_negative(value, name)


@dataclass(frozen=True, slots=True)
class InstrumentId:
    code: str
    market: str

    def __post_init__(self) -> None:
        _require_text(self.code, "code")
        _require_text(self.market, "market")


class PortfolioStatus(StrEnum):
    ACTIVE = "ACTIVE"
    ARCHIVED = "ARCHIVED"


type JsonScalar = str | int | float | bool | None
type JsonValue = JsonScalar | list[JsonValue] | dict[str, JsonValue]


@dataclass(frozen=True, slots=True)
class StrategyBinding:
    source_path: str
    parameters: dict[str, JsonValue] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _require_text(self.source_path, "source_path")
        posix_path = PurePosixPath(self.source_path)
        windows_path = PureWindowsPath(self.source_path)
        if posix_path.is_absolute() or windows_path.is_absolute() or ".." in posix_path.parts:
            raise PortfolioDomainError("source_path must be Workspace-relative")
        if not isinstance(self.parameters, dict) or any(not isinstance(key, str) for key in self.parameters):
            raise PortfolioDomainError("parameters must be a JSON-compatible object")
        try:
            json.dumps(self.parameters, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise PortfolioDomainError("parameters must be JSON-compatible") from exc
        object.__setattr__(self, "parameters", deepcopy(self.parameters))


@dataclass(frozen=True, slots=True)
class Portfolio:
    id: str
    name: str
    base_currency: str
    created_at: datetime
    updated_at: datetime
    description: str | None = None
    status: PortfolioStatus = PortfolioStatus.ACTIVE
    strategy_binding: StrategyBinding | None = None

    def __post_init__(self) -> None:
        _require_text(self.id, "id")
        _require_text(self.name, "name")
        _require_text(self.base_currency, "base_currency")
        _require_datetime(self.created_at, "created_at")
        _require_datetime(self.updated_at, "updated_at")
        if not isinstance(self.status, PortfolioStatus):
            raise PortfolioDomainError("status must be a PortfolioStatus")
        if self.strategy_binding is not None and not isinstance(self.strategy_binding, StrategyBinding):
            raise PortfolioDomainError("strategy_binding must be a StrategyBinding")


class LedgerEntryType(StrEnum):
    OPENING_POSITION = "OPENING_POSITION"
    OPENING_CASH = "OPENING_CASH"
    TRADE = "TRADE"
    CASH_FLOW = "CASH_FLOW"
    INCOME = "INCOME"
    TRANSFER = "TRANSFER"
    ADJUSTMENT = "ADJUSTMENT"
    VOID = "VOID"


class TradeSide(StrEnum):
    BUY = "BUY"
    SELL = "SELL"


class TransferDirection(StrEnum):
    IN = "IN"
    OUT = "OUT"


@dataclass(frozen=True, slots=True)
class OpeningPosition:
    instrument: InstrumentId
    quantity: Decimal
    total_cost: Decimal | None

    def __post_init__(self) -> None:
        if not isinstance(self.instrument, InstrumentId):
            raise PortfolioDomainError("instrument must be an InstrumentId")
        _require_positive(self.quantity, "quantity")
        _require_optional_non_negative(self.total_cost, "total_cost")


@dataclass(frozen=True, slots=True)
class OpeningCash:
    currency: str
    amount: Decimal

    def __post_init__(self) -> None:
        _require_text(self.currency, "currency")
        _require_decimal(self.amount, "amount")


@dataclass(frozen=True, slots=True)
class Trade:
    instrument: InstrumentId
    side: TradeSide
    quantity: Decimal
    price: Decimal
    commission: Decimal = Decimal(0)
    tax: Decimal = Decimal(0)
    other_fee: Decimal = Decimal(0)

    def __post_init__(self) -> None:
        if not isinstance(self.instrument, InstrumentId):
            raise PortfolioDomainError("instrument must be an InstrumentId")
        if not isinstance(self.side, TradeSide):
            raise PortfolioDomainError("side must be a TradeSide")
        _require_positive(self.quantity, "quantity")
        _require_positive(self.price, "price")
        _require_non_negative(self.commission, "commission")
        _require_non_negative(self.tax, "tax")
        _require_non_negative(self.other_fee, "other_fee")


@dataclass(frozen=True, slots=True)
class CashFlow:
    currency: str
    amount: Decimal

    def __post_init__(self) -> None:
        _require_text(self.currency, "currency")
        _require_decimal(self.amount, "amount")


@dataclass(frozen=True, slots=True)
class Income:
    currency: str
    gross_amount: Decimal
    tax: Decimal = Decimal(0)
    other_fee: Decimal = Decimal(0)
    instrument: InstrumentId | None = None

    def __post_init__(self) -> None:
        _require_text(self.currency, "currency")
        _require_non_negative(self.gross_amount, "gross_amount")
        _require_non_negative(self.tax, "tax")
        _require_non_negative(self.other_fee, "other_fee")
        if self.instrument is not None and not isinstance(self.instrument, InstrumentId):
            raise PortfolioDomainError("instrument must be an InstrumentId")


@dataclass(frozen=True, slots=True)
class PositionTransfer:
    instrument: InstrumentId
    direction: TransferDirection
    quantity: Decimal
    transferred_cost: Decimal | None
    exact_cost: Cost = field(default=None, kw_only=True, repr=False)
    snapshot: TransferSnapshot | None = field(default=None, kw_only=True, repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.instrument, InstrumentId):
            raise PortfolioDomainError("instrument must be an InstrumentId")
        if not isinstance(self.direction, TransferDirection):
            raise PortfolioDomainError("direction must be a TransferDirection")
        _require_positive(self.quantity, "quantity")
        _require_optional_non_negative(self.transferred_cost, "transferred_cost")
        if self.exact_cost is None:
            if self.transferred_cost is not None:
                object.__setattr__(self, "exact_cost", Fraction(self.transferred_cost))
        elif not isinstance(self.exact_cost, Fraction) or decimal_value(self.exact_cost) != self.transferred_cost:
            raise PortfolioDomainError("transferred_cost must represent the exact transfer cost")
        if self.snapshot is not None:
            if self.direction is not TransferDirection.IN or not isinstance(self.snapshot, TransferSnapshot):
                raise PortfolioDomainError("only incoming positions carry a transfer snapshot")
            if self.snapshot.quantity != self.quantity or self.snapshot.position.cost != self.exact_cost:
                raise PortfolioDomainError("transfer snapshot does not match quantity and cost")


@dataclass(frozen=True, slots=True)
class CashTransfer:
    currency: str
    direction: TransferDirection
    amount: Decimal

    def __post_init__(self) -> None:
        _require_text(self.currency, "currency")
        if not isinstance(self.direction, TransferDirection):
            raise PortfolioDomainError("direction must be a TransferDirection")
        _require_positive(self.amount, "amount")


@dataclass(frozen=True, slots=True)
class PositionAdjustment:
    instrument: InstrumentId
    resulting_quantity: Decimal
    resulting_total_cost: Decimal | None
    reason: str

    def __post_init__(self) -> None:
        if not isinstance(self.instrument, InstrumentId):
            raise PortfolioDomainError("instrument must be an InstrumentId")
        _require_non_negative(self.resulting_quantity, "resulting_quantity")
        _require_optional_non_negative(self.resulting_total_cost, "resulting_total_cost")
        if self.resulting_quantity == 0 and self.resulting_total_cost not in (None, Decimal(0)):
            raise PortfolioDomainError("resulting_total_cost must be None or zero for zero quantity")
        _require_text(self.reason, "reason")


@dataclass(frozen=True, slots=True)
class CashAdjustment:
    currency: str
    resulting_amount: Decimal
    reason: str

    def __post_init__(self) -> None:
        _require_text(self.currency, "currency")
        _require_decimal(self.resulting_amount, "resulting_amount")
        _require_text(self.reason, "reason")


@dataclass(frozen=True, slots=True)
class Void:
    target_entry_id: str
    reason: str

    def __post_init__(self) -> None:
        _require_text(self.target_entry_id, "target_entry_id")
        _require_text(self.reason, "reason")


type LedgerPayload = (
    OpeningPosition
    | OpeningCash
    | Trade
    | CashFlow
    | Income
    | PositionTransfer
    | CashTransfer
    | PositionAdjustment
    | CashAdjustment
    | Void
)


_PAYLOAD_TYPES: dict[LedgerEntryType, tuple[type[LedgerPayload], ...]] = {
    LedgerEntryType.OPENING_POSITION: (OpeningPosition,),
    LedgerEntryType.OPENING_CASH: (OpeningCash,),
    LedgerEntryType.TRADE: (Trade,),
    LedgerEntryType.CASH_FLOW: (CashFlow,),
    LedgerEntryType.INCOME: (Income,),
    LedgerEntryType.TRANSFER: (PositionTransfer, CashTransfer),
    LedgerEntryType.ADJUSTMENT: (PositionAdjustment, CashAdjustment),
    LedgerEntryType.VOID: (Void,),
}


@dataclass(frozen=True, slots=True)
class LedgerEntry:
    entry_id: str
    operation_id: str
    portfolio_id: str
    sequence: int
    entry_type: LedgerEntryType
    effective_at: datetime
    recorded_at: datetime
    source: str
    payload: LedgerPayload
    external_ref: str | None = None
    broker_account_id: str | None = None

    def __post_init__(self) -> None:
        _require_text(self.entry_id, "entry_id")
        _require_text(self.operation_id, "operation_id")
        _require_text(self.portfolio_id, "portfolio_id")
        if isinstance(self.sequence, bool) or not isinstance(self.sequence, int) or self.sequence <= 0:
            raise PortfolioDomainError("sequence must be a positive integer")
        if not isinstance(self.entry_type, LedgerEntryType):
            raise PortfolioDomainError("entry_type must be a LedgerEntryType")
        _require_datetime(self.effective_at, "effective_at")
        _require_datetime(self.recorded_at, "recorded_at")
        _require_text(self.source, "source")
        if self.broker_account_id is not None:
            _require_text(self.broker_account_id, "broker_account_id")
        if self.external_ref is not None:
            _require_text(self.external_ref, "external_ref")
        if not isinstance(self.payload, _PAYLOAD_TYPES[self.entry_type]):
            raise PortfolioDomainError(f"payload does not match {self.entry_type.value}")


@dataclass(frozen=True, slots=True)
class HoldingState:
    instrument: InstrumentId
    quantity: Decimal
    total_cost: Decimal | None
    exact_cost: Cost = field(init=False, repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.instrument, InstrumentId):
            raise PortfolioDomainError("instrument must be an InstrumentId")
        _require_positive(self.quantity, "quantity")
        _require_optional_non_negative(self.total_cost, "total_cost")
        object.__setattr__(self, "exact_cost", None if self.total_cost is None else Fraction(self.total_cost))

    @classmethod
    def from_exact(cls, instrument: InstrumentId, quantity: Decimal, cost: Cost) -> HoldingState:
        holding = cls(instrument, quantity, None if cost is None else decimal_value(cost))
        object.__setattr__(holding, "exact_cost", cost)
        return holding

    @property
    def average_cost(self) -> Decimal | None:
        if self.exact_cost is None:
            return None
        return decimal_value(self.exact_cost / Fraction(self.quantity))


@dataclass(frozen=True, slots=True)
class PortfolioState:
    portfolio_id: str
    holdings: dict[InstrumentId, HoldingState]
    cash: dict[str, Decimal]

    def __post_init__(self) -> None:
        _require_text(self.portfolio_id, "portfolio_id")
        if not isinstance(self.holdings, dict):
            raise PortfolioDomainError("holdings must be a mapping")
        for instrument, holding in self.holdings.items():
            if not isinstance(instrument, InstrumentId) or not isinstance(holding, HoldingState):
                raise PortfolioDomainError("holdings must map InstrumentId to HoldingState")
            if instrument != holding.instrument:
                raise PortfolioDomainError("Holding key must match its instrument")
        if not isinstance(self.cash, dict):
            raise PortfolioDomainError("cash must be a mapping")
        for currency, amount in self.cash.items():
            _require_text(currency, "currency")
            _require_decimal(amount, "cash amount")
        object.__setattr__(self, "holdings", dict(self.holdings))
        object.__setattr__(self, "cash", dict(self.cash))


def _copy_json_metadata(value: object) -> dict[str, JsonValue]:
    def validate(item: object) -> None:
        if isinstance(item, dict):
            if any(not isinstance(key, str) for key in item):
                raise PortfolioDomainError("metadata keys must be strings")
            for child in item.values():
                validate(child)
        elif isinstance(item, list):
            for child in item:
                validate(child)
        elif item is not None and not isinstance(item, str | int | float | bool):
            raise PortfolioDomainError("metadata must be JSON-compatible")

    if not isinstance(value, dict):
        raise PortfolioDomainError("metadata must be a JSON object")
    try:
        validate(value)
        return json.loads(json.dumps(value, allow_nan=False))
    except (TypeError, ValueError, RecursionError) as exc:
        raise PortfolioDomainError("metadata must be JSON-compatible") from exc


@dataclass(frozen=True, slots=True)
class Broker:
    broker_id: str
    provider: str
    display_name: str
    created_at: datetime
    updated_at: datetime
    metadata: dict[str, JsonValue] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for name in ("broker_id", "provider", "display_name"):
            _require_text(getattr(self, name), name)
        _require_datetime(self.created_at, "created_at")
        _require_datetime(self.updated_at, "updated_at")
        object.__setattr__(self, "metadata", _copy_json_metadata(self.metadata))


@dataclass(frozen=True, slots=True)
class BrokerAccount:
    broker_account_id: str
    broker_id: str
    external_account_id: str
    display_name: str
    account_type: str
    created_at: datetime
    updated_at: datetime
    metadata: dict[str, JsonValue] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for name in ("broker_account_id", "broker_id", "external_account_id", "display_name", "account_type"):
            _require_text(getattr(self, name), name)
        _require_datetime(self.created_at, "created_at")
        _require_datetime(self.updated_at, "updated_at")
        object.__setattr__(self, "metadata", _copy_json_metadata(self.metadata))


@dataclass(frozen=True, slots=True)
class PortfolioAccountState:
    portfolio_id: str
    broker_account_id: str | None
    holdings: dict[InstrumentId, HoldingState]
    cash: dict[str, Decimal]

    def __post_init__(self) -> None:
        if self.broker_account_id is not None:
            _require_text(self.broker_account_id, "broker_account_id")
        state = PortfolioState(self.portfolio_id, self.holdings, self.cash)
        object.__setattr__(self, "holdings", state.holdings)
        object.__setattr__(self, "cash", state.cash)


@dataclass(frozen=True, slots=True)
class PortfolioStateWithAttribution:
    aggregate: PortfolioState
    accounts: dict[str | None, PortfolioAccountState]
