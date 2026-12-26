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


async def portfolios(root):
    ops = io.init_core(root=root).portfolios
    a = await ops.create(name="A", base_currency="CNY")
    b = await ops.create(name="B", base_currency="CNY")
    return ops, a, b


async def move(ops, a, b, quantity, at=None):
    return await ops.transfer_position(
        source_portfolio_id=a.id,
        destination_portfolio_id=b.id,
        instrument=STOCK,
        quantity=D(quantity),
        effective_at=at,
        source="fixture",
    )


async def buy(ops, portfolio, quantity, price, at=None):
    result = await ops.record_trade(
        portfolio.id,
        instrument=STOCK,
        side=io.TradeSide.BUY,
        quantity=D(quantity),
        price=D(price),
        effective_at=at,
        source="fixture",
    )
    return result.entries[0]


async def test_position_transfer_freezes_every_acquisition_at_its_proportional_weight(tmp_path):
    ops, a, b = await portfolios(tmp_path)
    first = await buy(ops, a, 500, 10)
    second = await buy(ops, a, 300, 12)
    await ops.record_trade(
        a.id, instrument=STOCK, side=io.TradeSide.SELL, quantity=D(200), price=D(11), source="fixture"
    )
    before = await ops.get_state(a.id)
    result = await move(ops, a, b, 300)
    assert before.holdings[STOCK].total_cost == 6450
    assert result.states[a.id].cash == before.cash and not result.states[b.id].cash
    for state in result.states.values():
        assert state.holdings[STOCK] == io.HoldingState(STOCK, D(300), D(3225))
    out, incoming = result.entries
    assert out.payload.transferred_cost == incoming.payload.transferred_cost == 3225
    assert out.payload.snapshot is None
    saved = await io.open_core(root=tmp_path).portfolios.list_ledger(b.id)
    assert saved == [incoming]
    assert saved[0].payload.snapshot.components() == {
        first.entry_id: (Fraction(375, 2), 1875),
        second.entry_id: (Fraction(225, 2), 1350),
    }
    assert io.project_portfolio(b, saved) == result.states[b.id]


async def test_repeating_transfer_cost_survives_reunion_without_rounding(tmp_path):
    ops, a, b = await portfolios(tmp_path)
    opening = await ops.initialize(a.id, positions=[io.OpeningPosition(STOCK, D(3), D(1))], source="fixture")
    for _ in range(3):
        result = await move(ops, a, b, 1)
        for portfolio, entry in zip((a, b), result.entries, strict=True):
            stored = (await ops.list_ledger(portfolio.id))[-1]
            assert entry == stored
            assert stored.payload.exact_cost == Fraction(1, 3)
            assert stored.payload.transferred_cost == D("0.3333333333333333333333333333")
    assert not (await ops.get_state(a.id)).holdings
    assert (await ops.get_state(b.id)).holdings[STOCK].total_cost == 1
    back = await move(ops, b, a, 3)
    assert back.entries[1].payload.snapshot.components() == {opening.entries[0].entry_id: (3, 1)}


@pytest.mark.parametrize("quantity", [150, 300])
async def test_source_correction_leaves_the_original_transfer_and_downstream_basis_untouched(tmp_path, quantity):
    ops, a, b = await portfolios(tmp_path)
    c = await ops.create(name="C", base_currency="CNY")
    purchase = await buy(ops, a, 600, 10, AT)
    await ops.record_trade(
        a.id, instrument=STOCK, side=io.TradeSide.SELL, quantity=D(300), price=D(12), source="fixture"
    )
    transfer = await move(ops, a, b, quantity)
    result = await ops.correct_entry(
        a.id,
        target_entry_id=purchase.entry_id,
        reason="fee",
        source="fixture",
        replacement_payload=io.Trade(STOCK, io.TradeSide.BUY, D(600), D(10), commission=D(2)),
    )
    assert result.states[a.id].cash == {"CNY": D(-2402)}
    if quantity == 300:
        assert not result.states[a.id].holdings
    else:
        assert result.states[a.id].holdings[STOCK].total_cost == D("1500.5")
    assert (await ops.list_ledger(a.id))[2] == transfer.entries[0]
    assert await ops.list_ledger(b.id) == [transfer.entries[1]]
    assert (await ops.get_state(b.id)).holdings[STOCK].total_cost == quantity * 10
    forwarded = await move(ops, b, c, 1)
    assert forwarded.entries[1].payload.snapshot.components() == {purchase.entry_id: (1, 10)}


async def test_backfill_resolves_voids_before_the_cutoff_and_orders_by_instant_then_sequence(tmp_path):
    from zoneinfo import ZoneInfo

    ops, a, b = await portfolios(tmp_path)
    zone = ZoneInfo("America/New_York")
    early = datetime(2026, 11, 1, 1, 50, tzinfo=zone, fold=0)
    later = datetime(2026, 11, 1, 1, 10, tzinfo=zone, fold=1)
    replaced = await buy(ops, a, 600, 10, early)
    await buy(ops, a, 300, 9, later)
    correction = await ops.correct_entry(
        a.id,
        target_entry_id=replaced.entry_id,
        reason="price",
        source="fixture",
        replacement_payload=io.Trade(STOCK, io.TradeSide.BUY, D(600), D(11)),
    )
    moved = await move(ops, a, b, 300, early)
    assert moved.entries[0].payload.transferred_cost == 3300
    assert moved.entries[1].payload.snapshot.components() == {correction.entries[1].entry_id: (300, 3300)}
    assert moved.states[a.id].holdings[STOCK] == io.HoldingState(STOCK, D(600), D(6000))


async def test_backfill_cannot_spend_future_shares_or_invalidate_a_later_sale(tmp_path):
    from datetime import timedelta

    ops, a, b = await portfolios(tmp_path)
    await buy(ops, a, 600, 10, AT)
    await ops.record_trade(
        a.id,
        instrument=STOCK,
        side=io.TradeSide.SELL,
        quantity=D(600),
        price=D(12),
        source="fixture",
        effective_at=AT + timedelta(days=2),
    )
    before = await ops.get_state(a.id)
    for time in (AT - timedelta(days=1), AT + timedelta(days=1)):
        with pytest.raises(io.InsufficientPositionError):
            await move(ops, a, b, 100, time)
        assert await ops.get_state(a.id) == before and len(await ops.list_ledger(a.id)) == 2
        assert not await ops.list_ledger(b.id)
        assert not (await ops.get_state(b.id)).holdings


async def test_sequence_conflict_recomputes_the_basis_inside_the_retry(tmp_path, monkeypatch):
    from investorch.application import portfolios as operations

    ops, a, b = await portfolios(tmp_path)
    first = await buy(ops, a, 600, 10, AT)
    competing = io.LedgerEntry(
        "e2",
        "competing",
        a.id,
        2,
        first.entry_type,
        AT,
        AT,
        "fixture",
        io.Trade(STOCK, io.TradeSide.BUY, D(600), D(12)),
    )
    attempts = []

    def append(db, entries):
        attempts.append(entries)
        if len(attempts) == 1:
            io.append_ledger_operation(db, [competing])
        return io.append_ledger_operation(db, entries)

    monkeypatch.setattr(operations, "append_ledger_operation", append)
    receipt = await move(ops, a, b, 300, AT)
    earlier, retried = attempts
    assert earlier[0].payload.transferred_cost == 3000
    assert retried[0].payload.transferred_cost == 3300
    assert retried[0].sequence == 3 and retried == receipt.entries
    assert retried[1].payload.snapshot.components() == {first.entry_id: (150, 1500), "e2": (150, 1800)}
    for first_try, final in zip(earlier, retried, strict=True):
        assert (first_try.operation_id, first_try.entry_id, first_try.recorded_at, first_try.effective_at) == (
            final.operation_id,
            final.entry_id,
            final.recorded_at,
            final.effective_at,
        )
    assert await ops.list_ledger(b.id) == [retried[1]]


async def test_mixed_basis_keeps_known_components_until_an_adjustment_resets_them(tmp_path):
    ops, a, b = await portfolios(tmp_path)
    opening = await ops.initialize(
        a.id, positions=[io.OpeningPosition(STOCK, D(5), None), io.OpeningPosition(STOCK, D(5), D(0))], source="fixture"
    )
    purchase = await buy(ops, a, 5, 10)
    transfer = await move(ops, a, b, 3)
    assert all(e.payload.transferred_cost is None for e in transfer.entries)
    assert all(state.holdings[STOCK].average_cost is None for state in transfer.states.values())
    assert (await ops.list_ledger(b.id))[0].payload.snapshot.components() == {
        opening.entries[0].entry_id: (1, None),
        opening.entries[1].entry_id: (1, 0),
        purchase.entry_id: (1, 10),
    }
    adjustment = await ops.adjust_position(
        b.id, instrument=STOCK, resulting_quantity=D(3), resulting_total_cost=D(0), reason="survey", source="fixture"
    )
    back = await move(ops, b, a, 3)
    assert back.entries[0].payload.transferred_cost == 0
    assert back.entries[1].payload.snapshot.components() == {adjustment.entries[0].entry_id: (3, 0)}


async def test_incoming_amount_alone_forms_one_exact_acquisition(tmp_path):
    from dataclasses import replace

    ops, a, b = await portfolios(tmp_path)
    db = io.open_core(root=tmp_path).config.portfolio_db
    exact = Fraction(1, 3)
    payload = io.PositionTransfer(
        STOCK, io.TransferDirection.IN, D(1), D("0.3333333333333333333333333333"), exact_cost=exact
    )
    io.append_ledger_operation(db, [replace(entry(1, payload), portfolio_id=a.id)])
    assert (await ops.get_state(a.id)).holdings[STOCK].exact_cost == exact
    await move(ops, a, b, 1)
    saved = (await ops.list_ledger(b.id))[0].payload
    assert saved.exact_cost == exact and saved.snapshot.components() == {"e1": (1, exact)}


async def test_corrupt_transfer_rows_fail_with_the_entry_identity(tmp_path):
    import json

    ops, a, b = await portfolios(tmp_path)
    db = io.open_core(root=tmp_path).config.portfolio_db
    await buy(ops, a, 10, 10)
    await buy(ops, a, 10, 20)
    transfer = await move(ops, a, b, 10)
    key = transfer.entries[1].entry_id
    with closing(sqlite3.connect(db)) as connection:
        payload = json.loads(
            connection.execute("SELECT payload_json FROM portfolio_ledger WHERE entry_id = ?", (key,)).fetchone()[0]
        )
        for change in [
            {"extra": 0},
            {"components": None},
            {"components": []},
            {"components": [[0, "1", 0, "1"]]},
            {"components": [["x", "10", "150"], ["y", "10", "150"]]},
            {"components": [["x", "10", "150"], [False, "5", 0, "5"]]},
            {"components": [["x", "10", "NaN"]]},
            {"direction": "OUT"},
            {"quantity": "30"},
            {"transferred_cost": "149"},
            {"transferred_cost": "4/0"},
            {"transferred_cost": "300/2"},
        ]:
            with connection:
                connection.execute(
                    "UPDATE portfolio_ledger SET payload_json = ? WHERE entry_id = ?",
                    (json.dumps(payload | change), key),
                )
            with pytest.raises(io.PortfolioDataError, match=key):
                await ops.list_ledger(b.id)


async def test_second_insert_failure_rolls_back_both_ledger_entries_and_projections(tmp_path):
    ops, a, b = await portfolios(tmp_path)
    db = io.open_core(root=tmp_path).config.portfolio_db
    first = await buy(ops, a, 600, 10)
    before = await ops.get_state(a.id)
    with closing(sqlite3.connect(db)) as connection, connection:
        connection.execute("""
            CREATE TRIGGER block_credit BEFORE INSERT ON portfolio_ledger
            WHEN json_extract(NEW.payload_json, '$.direction') = 'IN'
            BEGIN SELECT RAISE(ABORT, 'credit failed'); END
        """)
    with pytest.raises(io.PortfolioConflictError, match="credit failed"):
        await move(ops, a, b, 300)
    assert await ops.list_ledger(a.id) == [first] and await ops.get_state(a.id) == before
    assert not await ops.list_ledger(b.id) and not (await ops.get_state(b.id)).holdings


async def test_transfer_inherits_each_location_independently_and_rejects_ambiguity(tmp_path):
    from dataclasses import replace

    ops, a, b = await portfolios(tmp_path)
    db = io.open_core(root=tmp_path).config.portfolio_db
    io.create_broker(db, io.Broker("broker", "local", "Local", AT, AT))
    for portfolio, account, cost in [(a, "left", 10), (b, "right", 20)]:
        io.create_broker_account(db, io.BrokerAccount(account, "broker", account, account, "stock", AT, AT))
        opening = entry(1, io.OpeningPosition(STOCK, D(5), D(cost)), account)
        io.append_ledger_operation(db, [replace(opening, portfolio_id=portfolio.id, entry_id=f"e-{account}")])
    moved = await move(ops, a, b, 2)
    assert [item.broker_account_id for item in moved.entries] == ["left", "right"]
    assert moved.states[b.id].holdings[STOCK] == io.HoldingState(STOCK, D(7), D(24))
    extra = entry(3, io.CashFlow("CNY", D(-1)), "right")
    io.append_ledger_operation(db, [replace(extra, portfolio_id=a.id)])
    with pytest.raises(io.PortfolioConflictError, match="ambiguous"):
        await move(ops, a, b, 1)
    assert (await ops.get_state(a.id)).holdings[STOCK].quantity == 3
    assert len(await ops.list_ledger(b.id)) == 2
