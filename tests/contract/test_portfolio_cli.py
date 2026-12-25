"""Check Core portfolio commands against their own receipts and persisted records."""

import json
import os
import subprocess
import sys
from datetime import datetime
from decimal import Decimal

import pytest

from investorch import api


def invoke(root, *args, body=None, status=0):
    result = subprocess.run(
        [sys.executable, "-m", "investorch", "portfolio", *args, "--root", str(root), "--json"],
        text=True,
        input=body if isinstance(body, str) else json.dumps(body),
        capture_output=True,
        timeout=20,
        cwd=root.parent,
    )
    assert result.returncode == status, (args, result.stdout, result.stderr)
    assert "private-sentinel" not in result.stdout + result.stderr
    envelope = json.loads(result.stdout)
    assert envelope["ok"] is (status == 0) and envelope["schema_version"] == 1
    if status:
        assert (
            set(envelope["error"]) == {"code", "message", "details", "retryable"} and not envelope["error"]["retryable"]
        )
        return envelope["error"]
    return envelope["data"]


def test_metadata_and_discovery_use_explicit_ids_and_workspace_bindings(tmp_path):
    root = tmp_path / "instance"
    api.init_core(root=root)
    (tmp_path / "binding.json").write_text('{"days": 10}')
    created = invoke(
        root,
        "create",
        "--name",
        "Alpha",
        "--base-currency",
        "CNY",
        "--description",
        "研究",
        "--strategy-path",
        "demo.py",
        "--strategy-params",
        "binding.json",
    )["portfolio"]
    pid = created["portfolio_id"]
    assert created["strategy_binding"] == {"parameters": {"days": 10}, "source_path": "demo.py"}
    assert created["description"] == "研究"
    for key in ("created_at", "updated_at"):
        assert datetime.fromisoformat(created[key]).utcoffset().total_seconds() == 0
    changed = invoke(root, "update", pid, "--name", "Main", "--clear-description", "--clear-strategy-binding")[
        "portfolio"
    ]
    assert changed["name"] == "Main" and changed["created_at"] == created["created_at"]
    assert changed["description"] is None and changed["strategy_binding"] is None
    assert invoke(root, "archive", pid)["portfolio"]["status"] == "ARCHIVED"
    assert not invoke(root, "list")["portfolios"]
    (archived,) = invoke(root, "list", "--include-archived")["portfolios"]
    assert archived["portfolio_id"] == pid and archived["status"] == "ARCHIVED"
    assert invoke(root, "restore", pid)["portfolio"]["status"] == "ACTIVE"
    assert invoke(root, "show", pid)["portfolio"]["name"] == "Main"


def test_economic_receipts_match_the_ledger_after_correction_and_transfers(tmp_path):
    api.init_core(root=tmp_path)
    first, second = [
        invoke(tmp_path, "create", "--name", name, "--base-currency", "CNY")["portfolio"]["portfolio_id"]
        for name in ("Alpha", "Beta")
    ]
    receipts = []

    def write(command, *targets, **fields):
        receipt = invoke(tmp_path, command, first, *targets, "--input", "-", body=fields)
        assert set(receipt["states"]) == {first, *targets}
        receipts.append(receipt)
        return receipt

    stock = dict(code="600000", market="SH")
    opening = write(
        "initialize",
        cash="10000.00",
        positions=[
            dict(code="000002", market="SZ", quantity="2", total_cost=None),
            dict(code="000001", market="SZ", quantity="1.250", total_cost="0.00"),
        ],
        effective_at="2025-01-05T15:00:00+08:00",
    )
    holdings = {h["instrument"]["code"]: h for h in opening["states"][first]["holdings"]}
    assert holdings["000002"]["average_cost"] is None and holdings["000002"]["total_cost"] is None
    assert holdings["000001"]["total_cost"] == "0.00" and holdings["000001"]["quantity"] == "1.250"
    trade = write(
        "trade", **stock, side="BUY", quantity="100", price="10.20", commission="5.00", tax="0", other_fee="0"
    )
    assert trade["states"][first]["cash"] == {"CNY": "8975.00"}
    assert write("cash-flow", amount="-20.812")["states"][first]["cash"] == {"CNY": "8954.188"}
    assert write("income", gross_amount="12", tax="0", other_fee="0.99")["states"][first]["cash"] == {"CNY": "8965.198"}
    write("adjust-position", **stock, resulting_quantity="150", resulting_total_cost="1575", reason="split")
    adjusted = write("adjust-cash", resulting_amount="9000", reason="statement")
    target = adjusted["entries"][0]["entry_id"]
    corrected = write(
        "correct",
        target_entry_id=target,
        reason="transcription",
        replacement=dict(type="cash_adjustment", resulting_amount="8999.81", reason="statement"),
    )
    assert [e["entry_type"] for e in corrected["entries"]] == ["VOID", "ADJUSTMENT"]
    assert corrected["states"][first]["cash"] == {"CNY": "8999.81"}
    for supplied in ("1", None):
        rejected = invoke(
            tmp_path,
            "transfer-position",
            first,
            second,
            "--input",
            "-",
            body=dict(**stock, quantity="50", transferred_cost=supplied),
            status=2,
        )
        assert rejected["code"] == "INVALID_INPUT"
    write("transfer-position", second, **stock, quantity="50")
    moved = write("transfer-cash", second, amount="18.73")
    assert moved["states"][first]["cash"] == {"CNY": "8981.08"}
    assert moved["states"][second]["cash"] == {"CNY": "18.73"}
    (holding,) = moved["states"][second]["holdings"]
    assert holding == dict(instrument=stock, quantity="50", total_cost="525", average_cost="10.5")

    expected = {e["entry_id"]: (r["operation_id"], e) for r in receipts for e in r["entries"]}
    assert len(expected) == 14 and len({r["operation_id"] for r in receipts}) == len(receipts)
    for pid, count in ((first, 12), (second, 2)):
        assert invoke(tmp_path, "show", pid)["state"] == moved["states"][pid]
        history = invoke(tmp_path, "ledger", pid)
        assert history["total"] == history["returned"] == count and not history["has_older"]
        for sequence, row in enumerate(history["entries"], 1):
            operation, entry = expected.pop(row["entry_id"])
            assert row["operation_id"] == operation and row["sequence"] == sequence
            assert row["source"] == "cli" and row["external_ref"] is None
            assert datetime.fromisoformat(row["recorded_at"]).utcoffset().total_seconds() == 0
            assert history["portfolio_id"] == entry["portfolio_id"] == pid
            assert {key: row[key] for key in entry if key != "portfolio_id"} == {
                key: value for key, value in entry.items() if key != "portfolio_id"
            }
        if pid == first:
            entries = history["entries"]
            assert entries[0]["effective_at"] == "2025-01-05T15:00:00+08:00"
            assert entries[8]["payload"]["target_entry_id"] == target
            assert entries[7]["effective_at"] == entries[8]["effective_at"] == entries[9]["effective_at"]
            page = invoke(tmp_path, "ledger", pid, "--limit", "3")
            assert page["has_older"] and page["total"] == count and page["returned"] == 3
            assert page["entries"] == entries[-3:]
        assert history["entries"][-2]["payload"]["transferred_cost"] == "525"
        assert [e["payload"]["direction"] for e in history["entries"][-2:]] == ["OUT" if pid == first else "IN"] * 2
    assert not expected


async def test_python_and_cli_exchange_ids_operation_pairs_and_exact_costs(tmp_path):
    core = api.init_core(root=tmp_path)
    operations = core.portfolios
    a = await operations.create(name="Duplicated", base_currency="CNY")
    b = await operations.create(name="Duplicated", base_currency="CNY")
    assert {x["portfolio_id"] for x in invoke(tmp_path, "list", "--query", "dup")["portfolios"]} == {a.id, b.id}
    assert invoke(tmp_path, "archive", "Duplicated", status=3)["code"] == "PORTFOLIO_NOT_FOUND"
    invoke(tmp_path, "initialize", a.id, "--input", "-", body={"cash": "10000.00"})
    trade = {
        "code": "600000",
        "market": "SH",
        "side": "BUY",
        "quantity": "100",
        "price": "10.20",
        "commission": "5.00",
        "tax": "0",
        "other_fee": "0",
    }
    invoke(tmp_path, "trade", a.id, "--input", "-", body=trade)
    state = await operations.get_state(a.id)
    assert state.cash["CNY"] == Decimal("8975.00")
    assert state.holdings[api.InstrumentId("600000", "SH")].total_cost == Decimal("1025.00")
    for command, values in [
        ("transfer-cash", {"amount": "3.0012"}),
        ("transfer-position", dict(code="600000", market="SH", quantity="100")),
    ]:
        result = invoke(tmp_path, command, a.id, b.id, "--input", "-", body=values)
        for portfolio in (a, b):
            assert (await operations.list_ledger(portfolio.id))[-1].operation_id == result["operation_id"]
    assert (await operations.get_state(b.id)).cash["CNY"] == Decimal("3.0012")
    transfer = (await operations.list_ledger(a.id))[-1]
    bad = {"target_entry_id": transfer.entry_id, "reason": "typo", "replacement": {"type": "cash_flow", "amount": "5"}}
    assert (
        invoke(tmp_path, "correct", a.id, "--input", "-", body=bad, status=2)["code"]
        == "TRANSFER_CORRECTION_UNSUPPORTED"
    )
    assert (await operations.list_ledger(a.id))[-1] == transfer
    assert invoke(tmp_path, "ledger", a.id, "--limit", "1001", status=2)["code"] == "INVALID_INPUT"
    invoke(tmp_path, "archive", a.id)
    err = invoke(tmp_path, "cash-flow", a.id, "--input", "-", body={"amount": "2"}, status=4)
    assert err["code"] == "PORTFOLIO_ARCHIVED" and err["details"]["portfolio_id"] == a.id


async def test_bad_or_incomplete_inputs_never_append(tmp_path):
    ops = api.init_core(root=tmp_path).portfolios
    p = await ops.create(name="P", base_currency="CNY")
    for values in [
        [],
        "{",
        '{"amount":"2","amount":"3"}',
        '{"amount":NaN}',
        {"amount": 1.2},
        {"amount": "NaN"},
        {"amount": "1", "effective_at": "2025-01-01T12:30"},
        {"amount": "1", "source": "private-sentinel"},
        {"amount": "1", "portfolio_id": p.id},
        {"amount": "1", "recorded_at": "2025-01-03T15:00:00+08:00"},
        {"amount": "1", "operation_id": "forged"},
        {"amount": "1", "sequence": 15},
        {"amount": "1", "entry_id": "x"},
        {"amount": "1", "external_ref": "x"},
    ]:
        invoke(tmp_path, "cash-flow", p.id, "--input", "-", body=values, status=2)
    invoke(
        tmp_path,
        "trade",
        p.id,
        "--input",
        "-",
        body=dict(code="a", market="SH", side="BUY", quantity="100", price="10"),
        status=2,
    )
    invoke(tmp_path, "update", p.id, "--description", "value", "--clear-description", status=2)
    invoke(tmp_path, "update", p.id, "--strategy-path", "a.py", status=2)
    assert await ops.list_ledger(p.id) == []


@pytest.mark.parametrize("options", [[], ["-u"]], ids=["buffered", "unbuffered"])
async def test_lost_stdout_after_commit_requires_readback_without_repeating_the_write(tmp_path, options):
    ops = api.init_core(root=tmp_path).portfolios
    portfolio = await ops.create(name="A", base_currency="CNY")
    reader, writer = os.pipe()
    os.close(reader)
    with os.fdopen(writer, "wb") as output:
        result = subprocess.run(
            [
                sys.executable,
                *options,
                "-m",
                "investorch",
                "portfolio",
                "cash-flow",
                portfolio.id,
                "--input",
                "-",
                "--root",
                str(tmp_path),
                "--json",
            ],
            stdout=output,
            stderr=subprocess.PIPE,
            input='{"amount":"9.001"}',
            text=True,
            timeout=20,
        )
    assert result.returncode == 1
    assert "Check the ledger" in result.stderr and "BrokenPipeError" not in result.stderr
    ledger = invoke(tmp_path, "ledger", portfolio.id)
    assert ledger["total"] == 1 and ledger["entries"][0]["sequence"] == 1
    assert (await ops.get_state(portfolio.id)).cash == {"CNY": Decimal("9.001")}


@pytest.mark.parametrize(
    "kind",
    ["opening_cash", "opening_position", "trade", "cash_flow", "income", "position_adjustment", "cash_adjustment"],
)
async def test_seven_ordinary_replacement_types(tmp_path, kind):
    ops = api.init_core(root=tmp_path).portfolios
    p = await ops.create(name="P", base_currency="CNY")
    original = await ops.record_cash_flow(p.id, amount=Decimal("1"), source="fixture")
    symbol = {"code": "000001", "market": "SZ"}
    replacement = {
        "opening_cash": {"amount": "7"},
        "opening_position": {**symbol, "quantity": "3", "total_cost": None},
        "trade": {
            **symbol,
            "side": "BUY",
            "quantity": "1",
            "price": "1.2",
            "commission": "0",
            "tax": "0",
            "other_fee": "0",
        },
        "cash_flow": {"amount": "-17"},
        "income": {"gross_amount": "1", "tax": "0", "other_fee": "0"},
        "position_adjustment": {**symbol, "resulting_quantity": "2", "resulting_total_cost": "0", "reason": "survey"},
        "cash_adjustment": {"resulting_amount": "7", "reason": "survey"},
    }[kind]
    path = tmp_path / "correct.json"
    path.write_text(
        json.dumps(
            {
                "target_entry_id": original.entries[0].entry_id,
                "reason": "entry typo",
                "replacement": {"type": kind, **replacement},
            }
        )
    )
    result = invoke(tmp_path, "correct", p.id, "--input", str(path))
    assert [e["sequence"] for e in result["entries"]] == [2, 3]
    ledger = await ops.list_ledger(p.id)
    assert ledger[1].payload.target_entry_id == ledger[0].entry_id
    assert ledger[0].effective_at == ledger[2].effective_at


def test_archived_receipt_keeps_the_complete_historical_id(tmp_path):
    from datetime import UTC

    core = api.init_core(root=tmp_path)
    now = datetime.now(UTC)
    pid = "portfolio: legacy"
    api.create_portfolio(core.config.portfolio_db, api.Portfolio(pid, "sample", "CNY", now, now))
    invoke(tmp_path, "archive", pid)
    error = invoke(tmp_path, "update", pid, "--name", "test", status=4)
    assert error["details"] == {"portfolio_id": pid}
