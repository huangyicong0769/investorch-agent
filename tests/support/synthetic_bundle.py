"""Generate a ten-session bundle for local backtest tests.

The prices and instruments are fabricated. Always use a fresh test directory.
"""

import pickle
from pathlib import Path

import h5py
import numpy as np

STRATEGY = """def init(context):
    context.turn = 0

def handle_bar(context, bar_dict):
    context.turn += 1
    if context.turn == 1:
        order_shares("600000.XSHG", 100)
    elif context.turn == 4:
        order_shares("600000.XSHG", -100)
"""


def write_synthetic_bundle(directory: Path) -> None:
    """Create one stock and one index with prices from 10.0 to 10.9 CNY."""
    directory.mkdir(parents=True, exist_ok=False)
    dates = [20250102, 20250103, 20250106, 20250107, 20250108, 20250109, 20250110, 20250113, 20250114, 20250115]
    np.save(directory / "trading_dates.npy", dates)
    (directory / "future_info.json").write_text(
        '[{"underlying_symbol":"TEST","margin_rate":0.1,"commission_type":"by_money"}]', encoding="utf-8"
    )
    (directory / "share_transformation.json").write_text("{}", encoding="utf-8")
    instruments = []
    for symbol, kind, filename in [
        ("600000.XSHG", "CS", "stocks"),
        ("000001.XSHG", "INDX", "indexes"),
    ]:
        instruments.append(
            {
                "type": kind,
                "order_book_id": symbol,
                "symbol": "TEST" + kind,
                "exchange": "XSHG",
                "round_lot": 100,
                "market_tplus": 1,
                "listed_date": "2000-01-01",
                "de_listed_date": "2999-12-31",
                "board_type": "MainBoard",
                "status": "Active",
            }
        )
        fields = ["open", "close", "high", "low", "volume", "total_turnover"]
        if kind == "CS":
            fields.extend(["limit_up", "limit_down"])
        bars = np.zeros(len(dates), dtype=[("datetime", "<i8"), *((field, "<f8") for field in fields)])
        bars["datetime"] = np.array(dates, dtype=np.int64) * 1000000
        for field in ("open", "high", "low", "close"):
            bars[field] = 10 + np.arange(len(dates)) / 10
        bars["volume"] = 1000000
        bars["total_turnover"] = bars["close"] * bars["volume"]
        if kind == "CS":
            bars["limit_up"] = 12.0
            bars["limit_down"] = 9.0
        with h5py.File(directory / f"{filename}.h5", "w") as file:
            file[symbol] = bars
    (directory / "instruments.pk").write_bytes(pickle.dumps(instruments))
    for key in ["funds", "futures", "dividends", "split_factor", "ex_cum_factor", "st_stock_days", "suspended_days"]:
        with h5py.File(directory / f"{key}.h5", "w"):
            pass
    with h5py.File(directory / "yield_curve.h5", "w") as file:
        file["data"] = np.array(
            [(day, 0.02, 0.02) for day in dates], dtype=[("date", "i8"), ("0S", "f8"), ("1Y", "f8")]
        )
