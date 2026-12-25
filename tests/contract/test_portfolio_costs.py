"""Check exact replay, persisted account totals and independent position transfers."""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from decimal import ROUND_DOWN, Inexact, Rounded, localcontext
from decimal import Decimal as D
from fractions import Fraction
from itertools import permutations

import pytest

from investorch import api as io

STOCK = io.InstrumentId("600000", "SH")
AT = datetime(2026, 1, 5, 1, 30, tzinfo=UTC)
PORTFOLIO = io.Portfolio("p", "Test", "CNY", AT, AT)


def entry(number, payload, account=None):
    kind = {
        io.OpeningPosition: io.LedgerEntryType.OPENING_POSITION,
        io.Trade: io.LedgerEntryType.TRADE,
        io.Income: io.LedgerEntryType.INCOME,
        io.CashFlow: io.LedgerEntryType.CASH_FLOW,
        io.PositionTransfer: io.LedgerEntryType.TRANSFER,
    }[type(payload)]
    return io.LedgerEntry(
        f"e{number}", "batch", PORTFOLIO.id, number, kind, AT, AT, "fixture", payload, broker_account_id=account
    )


def sell(quantity):
    return io.Trade(STOCK, io.TradeSide.SELL, D(quantity), D(10))


@pytest.mark.parametrize("reductions", [[300], [100, 100, 100]])
def test_selling_splits_the_total_cost_without_rounding_a_unit_price(reductions):
    ledger = [entry(1, io.OpeningPosition(STOCK, D(600), D(6002)))]
    ledger.extend(entry(i, sell(quantity)) for i, quantity in enumerate(reductions, 2))
    holding = io.project_portfolio(PORTFOLIO, ledger).holdings[STOCK]
    assert (holding.quantity, holding.total_cost) == (D(300), D(3001))


@pytest.mark.parametrize("precision", [3, 6, 28, 38, 80])
def test_money_is_exact_before_the_first_operation_and_only_rounded_for_display(tmp_path, precision):
    db = io.init_core(root=tmp_path).config.portfolio_db
    io.create_portfolio(db, PORTFOLIO)
    ledger = [
        entry(1, io.CashFlow("CNY", D("1000.00000000000000000000000000001"))),
        entry(2, io.Trade(STOCK, io.TradeSide.BUY, D("3.000"), D("10.123"), D(".53"), D(".1"), D(".001"))),
        entry(3, sell(1)),
        entry(4, io.Income("CNY", D("100.001"), D(".999"), D(".002"))),
    ]
    with localcontext() as context:
        context.prec = precision
        context.rounding = ROUND_DOWN
        context.traps[Inexact] = context.traps[Rounded] = True
        committed = io.append_ledger_operation(db, ledger)["p"]
        io.init_portfolio_storage(db)
        for state in (committed, io.get_portfolio_state(db, "p"), io.rebuild_portfolio_projection(db, "p")):
            assert state.cash == {"CNY": D("1078.00000000000000000000000000001")}
            holding = state.holdings[STOCK]
            assert holding.total_cost == D("20.66666666666666666666666667")
            assert holding.average_cost == D("10.33333333333333333333333333")


@pytest.mark.parametrize("order", list(permutations("abc")))
def test_account_totals_survive_reordering_reopening_and_validation(tmp_path, order):
    db = io.init_core(root=tmp_path).config.portfolio_db
    io.create_portfolio(db, PORTFOLIO)
    io.create_broker(db, io.Broker("broker", "local", "Local", AT, AT))
    ledger = []
    for account in order:
        io.create_broker_account(db, io.BrokerAccount(account, "broker", account, account, "stock", AT, AT))
        opening = io.OpeningPosition(STOCK, D(300), D(90000 if account == "b" else 3001))
        ledger.append(entry(len(ledger) + 1, opening, account))
        ledger.append(entry(len(ledger) + 1, sell(100), account))
    io.append_ledger_operation(db, ledger)
    io.init_portfolio_storage(db)
    read = io.get_portfolio_state_with_attribution(db, "p")
    assert read == io.project_portfolio_with_attribution(PORTFOLIO, ledger)
    assert read.aggregate == io.rebuild_portfolio_projection(db, "p")
    assert read.aggregate.holdings[STOCK].exact_cost == Fraction(192004, 3)
    assert read.accounts["a"].holdings[STOCK].exact_cost == Fraction(6002, 3)
    # A rounded aggregate can look identical but lose a fraction of the cost.
    with closing(sqlite3.connect(db)) as connection, connection:
        connection.execute(
            "UPDATE portfolio_holdings SET total_cost = ?", (str(read.aggregate.holdings[STOCK].total_cost),)
        )
    with pytest.raises(io.PortfolioSchemaError, match="projection mismatch"):
        io.init_portfolio_storage(db)


@pytest.mark.parametrize("quantity, remaining", [(300, 3000), (600, None)])
def test_transfer_out_splits_the_current_basis_even_if_the_recorded_amount_differs(quantity, remaining):
    state = io.project_portfolio(
        PORTFOLIO,
        [
            entry(1, io.OpeningPosition(STOCK, D(600), D(6000))),
            entry(2, io.PositionTransfer(STOCK, io.TransferDirection.OUT, D(quantity), D(1))),
        ],
    )
    if remaining is None:
        assert not state.holdings
    else:
        assert state.holdings[STOCK].total_cost == remaining
    assert not state.cash


def test_long_uninterrupted_position_survives_large_denominators(tmp_path):
    db = io.init_core(root=tmp_path).config.portfolio_db
    io.create_portfolio(db, PORTFOLIO)
    ledger = [entry(1, io.OpeningPosition(STOCK, D(1000), D(10000)))]
    for i in range(5000):
        ledger.append(entry(len(ledger) + 1, io.Trade(STOCK, io.TradeSide.BUY, D(100), D(1000 + i % 13) / 100)))
        ledger.append(entry(len(ledger) + 1, sell(100)))
    committed = io.append_ledger_operation(db, ledger)["p"]
    assert committed.holdings[STOCK].exact_cost.denominator > 10**4300
    assert io.get_portfolio_state(db, "p") == committed
    io.init_portfolio_storage(db)
