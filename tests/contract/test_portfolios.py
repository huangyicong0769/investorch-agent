"""Exercise the public asynchronous portfolio API with a local ledger."""

import asyncio
import sqlite3
import threading
from datetime import UTC, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from investorch import api as io


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("0001-01-01T00:00:00+08:00", "0001-01-01T00:00:00+07:00"),
        ("9999-12-31T23:59:59-07:00", "9999-12-31T23:59:59-08:00"),
    ],
)
async def test_economic_instants_can_cross_the_limits_of_the_utc_calendar(tmp_path, first, second):
    core = io.init_core(root=tmp_path)
    ops = core.portfolios
    portfolio = await ops.create(name="Boundary", base_currency="CNY")
    await ops.record_cash_flow(
        portfolio.id, amount=Decimal(5), effective_at=datetime.fromisoformat(second), source="fixture"
    )
    await ops.adjust_cash(
        portfolio.id,
        resulting_amount=Decimal(100),
        reason="statement",
        effective_at=datetime.fromisoformat(first),
        source="fixture",
    )
    assert io.rebuild_portfolio_projection(core.config.portfolio_db, portfolio.id).cash == {"CNY": Decimal(105)}
    assert [e.effective_at.isoformat() for e in await ops.list_ledger(portfolio.id)] == [second, first]


async def test_fall_back_hour_uses_the_same_economic_order_before_and_after_reload(tmp_path):
    core = io.init_core(root=tmp_path)
    portfolio = await core.portfolios.create(name="DST", base_currency="CNY")
    db = core.config.portfolio_db
    zone = ZoneInfo("America/New_York")
    first = datetime(2026, 11, 1, 1, 50, tzinfo=zone, fold=0)
    second = datetime(2026, 11, 1, 1, 10, tzinfo=zone, fold=1)
    entries = [
        io.LedgerEntry(
            "set",
            "opening",
            portfolio.id,
            1,
            io.LedgerEntryType.ADJUSTMENT,
            first,
            second,
            "fixture",
            io.CashAdjustment("CNY", Decimal(100), "statement"),
        ),
        io.LedgerEntry(
            "in",
            "opening",
            portfolio.id,
            2,
            io.LedgerEntryType.CASH_FLOW,
            second,
            second,
            "fixture",
            io.CashFlow("CNY", Decimal(5)),
        ),
    ]
    committed = io.append_ledger_operation(db, entries)[portfolio.id]
    rebuilt = io.rebuild_portfolio_projection(db, portfolio.id)
    assert committed.cash == rebuilt.cash == {"CNY": Decimal(105)}
    ledger = io.list_ledger_entries(db, portfolio.id)
    assert [e.effective_at.isoformat() for e in ledger] == [first.isoformat(), second.isoformat()]


@pytest.mark.parametrize("operation", ["rename", "cash"])
async def test_cancelling_a_writer_cannot_release_the_next_mutation_early(tmp_path, monkeypatch, operation):
    ops = io.init_core(root=tmp_path).portfolios
    portfolio = await ops.create(name="Original", base_currency="CNY")
    started, resume = threading.Event(), threading.Event()
    connect = sqlite3.connect

    def pause_first_write(statement):
        if statement == "BEGIN IMMEDIATE" and not started.is_set():
            started.set()
            resume.wait(10)

    def connected(*args, **kwargs):
        connection = connect(*args, **kwargs)
        connection.set_trace_callback(pause_first_write)
        return connection

    monkeypatch.setattr(sqlite3, "connect", connected)
    pending = asyncio.create_task(
        ops.update_metadata(portfolio.id, name="Renamed")
        if operation == "rename"
        else ops.record_cash_flow(portfolio.id, amount=Decimal("7"), source="fixture")
    )
    try:
        assert await asyncio.to_thread(started.wait, 5)
        pending.cancel()
        await asyncio.sleep(0)
        archive = asyncio.create_task(ops.archive(portfolio.id))
        pending.cancel()
        await asyncio.sleep(0)
        completed_early = pending.done()
    finally:
        resume.set()
    with pytest.raises(asyncio.CancelledError):
        await pending
    await archive
    assert not completed_early
    stored = await ops.get(portfolio.id)
    assert stored.status is io.PortfolioStatus.ARCHIVED
    if operation == "rename":
        assert stored.name == "Renamed"
    else:
        assert (await ops.get_state(portfolio.id)).cash == {"CNY": Decimal("7")}


async def test_async_portfolio_workflow(tmp_path):
    core = io.init_core(root=tmp_path)
    operations = core.portfolios
    money = Decimal
    db = core.config.portfolio_db
    first = await operations.create(name="one", base_currency="CNY", description="旧")
    second = await operations.create(name="two", base_currency="CNY")
    stock = io.InstrumentId("600000", "SH")
    start = datetime.fromisoformat("2025-01-02T15:00:00+08:00")
    source = {"source": "fixture", "external_ref": "statement#1"}
    opening = await operations.initialize(
        first.id,
        cash=money("10.00"),
        positions=[io.OpeningPosition(stock, money("10"), money("0"))],
        effective_at=start,
        **source,
    )
    assert [x.entry_type.value for x in opening.entries] == ["OPENING_CASH", "OPENING_POSITION"]
    assert {x.operation_id for x in opening.entries} == {opening.operation_id}
    assert all(x.recorded_at.utcoffset().total_seconds() == 0 and x.effective_at == start for x in opening.entries)
    with pytest.raises(io.PortfolioAlreadyInitializedError):
        await operations.initialize(first.id, cash=money("10"), **source)
    await operations.record_trade(
        first.id,
        instrument=stock,
        side=io.TradeSide.BUY,
        price=money("10"),
        quantity=money("10"),
        commission=money("1"),
        **source,
    )
    state = await operations.get_state(first.id)
    assert state.cash == {"CNY": money("-91")} and state.holdings[stock].average_cost == money("5.05")
    await operations.record_trade(
        first.id, instrument=stock, side=io.TradeSide.SELL, quantity=money("2"), price=money("11.42"), **source
    )
    assert (await operations.get_state(first.id)).holdings[stock].total_cost == money("90.90")
    flow = await operations.record_cash_flow(first.id, amount=money("9.005"), **source)
    await operations.record_income(
        first.id, gross_amount=money("18"), tax=money("1"), other_fee=money("0.01"), instrument=stock, **source
    )
    correction = await operations.correct_entry(
        first.id,
        target_entry_id=flow.entries[0].entry_id,
        replacement_payload=io.CashFlow("CNY", money("8.10")),
        reason="typo",
        **source,
    )
    assert [x.entry_type.value for x in correction.entries] == ["VOID", "CASH_FLOW"]
    assert correction.entries[0].effective_at == correction.entries[1].effective_at == flow.entries[0].effective_at
    assert (await operations.list_ledger(first.id))[4] == flow.entries[0]
    await operations.adjust_position(
        first.id, instrument=stock, resulting_quantity=money("20"), resulting_total_cost=None, reason="survey", **source
    )
    await operations.adjust_cash(first.id, resulting_amount=money("8.4321"), reason="survey", **source)
    pair = dict(source_portfolio_id=first.id, destination_portfolio_id=second.id, **source)
    with pytest.raises(io.InsufficientPositionError):
        await operations.transfer_position(**pair, instrument=stock, quantity=money("21"))
    assert await operations.list_ledger(second.id) == []
    assert len(await operations.list_ledger(first.id)) == 10
    for result in [
        await operations.transfer_position(**pair, instrument=stock, quantity=money("1")),
        await operations.transfer_cash(**pair, amount=money("1.1234")),
    ]:
        assert [x.portfolio_id for x in result.entries] == [first.id, second.id]
        assert {x.operation_id for x in result.entries} == {result.operation_id}
    assert (await operations.get_state(first.id)).cash == {"CNY": money("7.3087")}
    assert (await operations.get_state(second.id)).holdings[stock].total_cost is None
    for portfolio in (first, second):
        ledger = await operations.list_ledger(portfolio.id)
        assert [x.sequence for x in ledger] == list(range(1, len(ledger) + 1))
        assert all((x.source, x.external_ref) == ("fixture", "statement#1") for x in ledger)
        assert io.project_portfolio_with_attribution(portfolio, ledger) == io.get_portfolio_state_with_attribution(
            db, portfolio.id
        )
    new = await operations.update_metadata(first.id, description=None)
    assert new.created_at == first.created_at and new.description is None
    await operations.archive(first.id)
    assert [p.id for p in await operations.list()] == [second.id]
    with pytest.raises(io.PortfolioArchivedError):
        await operations.update_metadata(first.id, name="no")
    assert (await operations.restore(first.id)).status == io.PortfolioStatus.ACTIVE


async def test_account_locations_and_conflict(tmp_path):
    core = io.init_core(root=tmp_path)
    db = core.config.portfolio_db
    ops = core.portfolios
    portfolio = await ops.create(name="Mixed", base_currency="CNY")
    time = datetime.now(UTC)
    io.create_broker(db, io.Broker("broker", "local", "Local", time, time))
    for account, sequence in (("a", 1), ("b", 3)):
        io.create_broker_account(db, io.BrokerAccount(account, "broker", account, account, "stock", time, time))
        io.append_ledger_operation(
            db,
            [
                io.LedgerEntry(
                    f"e-{account}",
                    f"o-{account}",
                    portfolio.id,
                    sequence,
                    io.LedgerEntryType.CASH_FLOW,
                    time,
                    time,
                    "fixture",
                    io.CashFlow("CNY", Decimal("-10")),
                    broker_account_id=account,
                )
            ],
        )
        if account == "a":
            result = await ops.record_cash_flow(portfolio.id, amount=Decimal("5"), source="test")
            assert result.entries[0].broker_account_id == "a"
    with pytest.raises(io.PortfolioConflictError):
        await ops.record_cash_flow(portfolio.id, amount=Decimal("5"), source="test")
    assert len(await ops.list_ledger(portfolio.id)) == 3
    assert io.get_portfolio_state_with_attribution(db, portfolio.id).aggregate.cash == {"CNY": Decimal("-15")}


async def test_open_handle_does_not_reinitialize_a_deleted_database(tmp_path):
    core = io.init_core(root=tmp_path)
    core.config.portfolio_db.unlink()
    with pytest.raises(io.PortfolioSchemaError):
        await core.portfolios.list()
    assert not core.config.portfolio_db.exists()
