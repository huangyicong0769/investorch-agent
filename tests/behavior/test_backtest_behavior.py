"""Check backtest requests, receipts and artifacts with generated market data."""

import csv
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from investorch.api import BacktestDataError, init_core, open_core

_DATES = "2025-01-06", "2025-01-10"
_RUN = "run", "fixture.py", "--start", _DATES[0], "--end", _DATES[1], "--initial-cash", "100000"
_DEFAULTS = {
    "stock_t1": True,
    "dividend_reinvestment": False,
    "dividend_tax_enabled": True,
    "capital_gain_tax_rate": 0.0,
    "validate_price": True,
    "matching_type": "current_bar",
    "price_limit": True,
    "volume_limit": True,
    "inactive_limit": True,
    "slippage_model": "PriceRatioSlippage",
    "slippage": 0.0,
    "stock_min_commission": 5.0,
    "stock_commission_multiplier": 1.0,
    "tax_multiplier": 1.0,
    "pit_tax": True,
}


@pytest.fixture
def core(tmp_path, tmp_path_factory, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("MPLCONFIGDIR", str(tmp_path_factory.getbasetemp() / ".mpl-cache"))
    config_dir = tmp_path / ".rqalpha"
    config_dir.mkdir()
    (config_dir / "config.yml").write_text("base:\n  rqdatac_uri: disabled\n", encoding="utf-8")
    return init_core(root=tmp_path / "instance", workspace="research")


@pytest.fixture
def native(core):
    from tests.support.synthetic_bundle import STRATEGY, write_synthetic_bundle

    write_synthetic_bundle(core.config.rqalpha_bundle_dir)
    (core.config.workspace_dir / "fixture.py").write_text(STRATEGY, encoding="utf-8")
    return core


def _cli(core, *args, status=0, stdin=None):
    result = subprocess.run(
        [sys.executable, "-m", "investorch", "backtest", *args, "--json", "--root", str(core.config.root)],
        capture_output=True,
        input=stdin,
        text=True,
        timeout=120,
    )
    assert result.returncode == status, (result.stdout, result.stderr)
    assert "do-not-echo" not in result.stdout + result.stderr
    document = json.loads(result.stdout)
    assert document["schema_version"] == 1 and document["ok"] is (status == 0)
    return document["error" if status else "data"]


def _read_rows(path):
    with path.open(newline="", encoding="utf-8") as file:
        return list(csv.DictReader(file))


def test_reference_fills_fees_positions_and_one_run_overrides(native):
    workspace = native.config.workspace_dir
    original = (workspace / "fixture.py").read_bytes()
    before = native.config.root_config_path.read_bytes()
    default = native.backtests.run("fixture.py", *_DATES, initial_cash=100000)
    overrides = {"stock_min_commission": 0, "stock_commission_multiplier": 0, "pit_tax": False, "slippage": 0.001}
    Path("variant.json").write_text(json.dumps({**overrides, "volume_limit": None}), encoding="utf-8")
    variant = _cli(native, *_RUN, "--benchmark", "000001.XSHG", "--parameters", "variant.json")
    assert default["runtime"] == _DEFAULTS
    assert variant["runtime"] == {**_DEFAULTS, **overrides}
    assert native.config.root_config_path.read_bytes() == before
    assert "benchmark_portfolio" not in default["artifacts"]
    assert variant["summary"]["benchmark"] == "000001.XSHG"
    assert len(_read_rows(workspace / variant["artifacts"]["benchmark_portfolio"])) == 5
    for result, prices, costs, balance in [
        (default, ["10.2", "10.5"], ["5.0", "5.525"], 100019.475),
        (variant, ["10.2102", "10.4895"], ["0.0", "0.524475"], 100027.405525),
    ]:
        assert result["diagnostics"]["status"] == "completed"
        assert result["summary"]["strategy_file"] == "fixture.py"
        assert result["summary"]["cash"] == pytest.approx(balance, rel=1e-12)
        paths = {key: workspace / path for key, path in result["artifacts"].items()}
        assert paths["strategy"].read_bytes() == original
        request = json.loads(paths["request"].read_text(encoding="utf-8"))
        assert result["engine_version"] and request["engine_version"] == result["engine_version"]
        assert request["runtime"] == result["runtime"]
        observed = result["engine_runtime"]
        assert json.loads(paths["engine_runtime"].read_text(encoding="utf-8")) == observed
        assert observed["stock_cost"]["min_commission"] == result["runtime"]["stock_min_commission"]
        assert observed["stock_cost"]["commission_multiplier"] == result["runtime"]["stock_commission_multiplier"]
        assert observed["config"]["slippage"] == result["runtime"]["slippage"]
        assert observed["config"]["pit_tax"] == result["runtime"]["pit_tax"]
        assert request["strategy_sha256"] == hashlib.sha256(original).hexdigest()
        assert request["data_source"] == "rqalpha_bundle"
        assert request["initial_cash"] == 100000
        assert request["run_id"] == result["run_id"]
        assert json.loads(paths["summary"].read_text(encoding="utf-8")) == result["summary"]
        assert json.loads(paths["diagnostics"].read_text(encoding="utf-8")) == result["diagnostics"]
        assert paths["execution_log"].is_file()
        assert len(_read_rows(paths["portfolio"])) == len(_read_rows(paths["stock_account"])) == 5
        fills = _read_rows(paths["trades"])
        assert [(row["side"], row["last_quantity"]) for row in fills] == [("BUY", "100"), ("SELL", "100")]
        assert [row["last_price"] for row in fills] == prices
        assert [row["transaction_cost"] for row in fills] == costs
        positions = _read_rows(paths["stock_positions"])
        assert [(row["date"], row["quantity"]) for row in positions] == [
            ("2025-01-06", "100.0"),
            ("2025-01-07", "100.0"),
            ("2025-01-08", "100.0"),
        ]
        assert _cli(native, "show", result["run_id"]) == {**result, "request": request}


def test_inspection_distinguishes_missing_symbols_and_conversion_references(native):
    transformation = {"successor": "600000.XSHG", "share_conversion_ratio": 2}
    (native.config.rqalpha_bundle_dir / "share_transformation.json").write_text(
        json.dumps({"123456.XSHG": transformation}), encoding="utf-8"
    )
    assert native.backtests.inspect()["stock_data"] == {
        "instrument_count": 1,
        "earliest_observed_bar": "2025-01-02",
        "latest_observed_bar": "2025-01-15",
    }
    data = _cli(native, "inspect", "--symbol", "123456.XSHG", "--symbol", "600000.XSHG")
    assert data["symbols"][0] == {"order_book_id": "123456.XSHG", "exists": False}
    assert data["symbols"][1]["bar_start"] == "2025-01-02"
    assert data["symbols"][1]["bar_end"] == "2025-01-15"
    assert data["share_transformations"] == [
        {**transformation, "predecessor": "123456.XSHG", "predecessor_exists": False, "successor_exists": True}
    ]
    with pytest.raises(ValueError, match="at most 1000"):
        native.backtests.inspect(["600000.XSHG"] * 1001)
    with pytest.raises(BacktestDataError, match="coverage ends"):
        native.backtests.run("fixture.py", "2025-01-06", "2025-01-16")


def test_missing_bundle_preserves_reopenable_failure_without_downloading(core):
    core.settings.update_many({"backtest.artifact_dir": "output/runs"})
    workspace = core.config.workspace_dir
    (workspace / "fixture.py").write_text("def init(context): pass\n", encoding="utf-8")
    error = _cli(core, *_RUN, status=5)
    assert error["code"] == "BACKTEST_DATA_MISSING" and not error["retryable"]
    assert not core.config.rqalpha_bundle_dir.exists()
    details = error["details"]
    assert details["artifacts"]["result_dir"] == f"output/runs/{details['run_id']}"
    assert set(details["artifacts"]) == {"result_dir", "request", "strategy", "execution_log", "diagnostics"}
    saved = _cli(core, "show", details["run_id"])
    assert saved["summary"] is None and saved["diagnostics"]["status"] == "failed"
    assert saved["artifacts"] == details["artifacts"]
    assert saved["request"]["strategy_path"] == "fixture.py"


def test_inputs_rejected_before_allocation_and_strategy_files_stay_in_workspace(core):
    workspace = core.config.workspace_dir
    outside = Path.cwd() / "outside.py"
    outside.write_text("raise AssertionError('do-not-echo')", encoding="utf-8")
    (workspace / "link.py").symlink_to(outside)
    (workspace / "fixture.py").write_text("def init(context): pass\n", encoding="utf-8")
    (workspace / "bad.txt").touch()
    for path in ["", "link.py", "../../outside.py", str(outside), "bad.txt", "."]:
        with pytest.raises(ValueError):
            core.backtests.run(path, *_DATES)
    for invalid in [0, -1, True, float("nan"), float("inf")]:
        with pytest.raises(ValueError, match="initial_cash"):
            core.backtests.run("fixture.py", *_DATES, initial_cash=invalid)
    with pytest.raises(ValueError, match="benchmark"):
        core.backtests.run("fixture.py", *_DATES, benchmark=" ")
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        core.backtests.run("fixture.py", "20250106", _DATES[1])
    error = _cli(core, *_RUN, "--parameters", "-", status=2, stdin='{"do-not-echo": true}')
    assert error["code"] == "BACKTEST_PARAMETERS_INVALID"
    assert not core.config.backtest_artifact_dir.exists()


def test_reopen_legacy_result_without_loading_strategy_or_following_links(core):
    run_id = "abcdef01" * 4
    folder = core.config.backtest_artifact_dir / run_id
    folder.mkdir(parents=True)
    data = {"run_id": run_id, "engine": "rqalpha", "engine_version": "archived", "runtime": _DEFAULTS}
    (folder / "request.json").write_text(json.dumps(data), encoding="utf-8")
    (folder / "strategy.py").write_text("raise AssertionError('do-not-echo')", encoding="utf-8")
    (folder / "summary.json").write_text('{"cash": 123.45}', encoding="utf-8")
    before = {p: p.read_bytes() for p in folder.iterdir()}
    saved = _cli(core, "show", run_id)
    assert saved["request"]["engine_version"] == "archived"
    assert saved["engine_runtime"] is None
    assert saved["diagnostics"] is None and saved["summary"] == {"cash": 123.45}
    assert {p: p.read_bytes() for p in folder.iterdir()} == before
    _cli(core, "show", "../outside", status=2)
    _cli(core, "show", "f" * 32, status=3)
    outside = Path.cwd() / "private.json"
    outside.write_text('{"do-not-echo": true}', encoding="utf-8")
    (folder / "engine_runtime.json").symlink_to(outside)
    assert _cli(core, "show", run_id, status=5)["code"] == "BACKTEST_DATA_ERROR"
    (folder / "engine_runtime.json").unlink()
    (folder / "summary.json").unlink()
    (folder / "summary.json").symlink_to(outside)
    assert _cli(core, "show", run_id, status=5)["code"] == "BACKTEST_DATA_ERROR"


def test_strategy_output_does_not_break_json_or_expose_frame_locals(native):
    native.settings.update_many({"backtest.max_log_preview_chars": 128})
    workspace = native.config.workspace_dir
    strategy = workspace / "fixture.py"
    strategy.write_text(
        "import ctypes, sys, os\ndef init(context):\n"
        "    print('strategy output')\n"
        "    sys.__stdout__.write('python stream')\n"
        "    os.write(1, b'file descriptor')\n"
        "    if os.name == 'posix': ctypes.CDLL(None).printf(b'native output')\n"
        "    logger.warning('test warning ' * 16)\n",
        encoding="utf-8",
    )
    result = _cli(native, *_RUN)
    diag = result["diagnostics"]
    # Headless Linux installations can also log a font fallback warning.
    log = (workspace / result["artifacts"]["execution_log"]).read_text(encoding="utf-8")
    warnings = [line for line in log.splitlines() if "] WARN: " in line]
    assert diag["status"] == "completed" and diag["warning_count"] == len(warnings)
    assert diag["preview_truncated"] and len(diag["preview"]) == 128
    assert sum("test warning " * 16 in line for line in warnings) == 1
    strategy.write_text(
        "def init(context):\n    private='do-not-echo'\n    raise RuntimeError('bad /private/absolute/path')\n",
        encoding="utf-8",
    )
    error = _cli(native, *_RUN, status=5)
    assert error["code"] == "BACKTEST_STRATEGY_ERROR"
    assert "fixture.py:3" in error["message"] and "/private/absolute" not in error["message"]
    saved = native.backtests.show(error["details"]["run_id"])
    assert saved["diagnostics"]["status"] == "failed"
    assert saved["engine_runtime"]["observed_at"] == "POST_SYSTEM_INIT"
    assert saved["engine_runtime"]["stock_cost"]["min_commission"] == 5
    assert saved["artifacts"] == error["details"]["artifacts"]
    plain = subprocess.run(
        [sys.executable, "-m", "investorch", "backtest", *_RUN, "--root", str(native.config.root)],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert plain.returncode == 5
    assert "do-not-echo" not in plain.stderr + plain.stdout
    assert "run_id" in plain.stderr and "execution.log" in plain.stderr


def test_overlay_module_is_loaded_by_rqalpha_and_still_requires_native_data(core):
    from tests.support.synthetic_bundle import write_synthetic_bundle

    core.settings.update_many({"backtest.use_cnequity": True})
    with pytest.raises(BacktestDataError, match="overlay"):
        open_core(root=core.config.root).backtests.inspect()
    (core.config.workspace_dir / "fixture.py").write_text("def init(context): pass\n", encoding="utf-8")
    assert _cli(core, *_RUN, status=5)["code"] == "BACKTEST_DATA_MISSING"
    write_synthetic_bundle(core.config.rqalpha_bundle_dir)

    # Use only the optional provider's metadata surface. The real RQAlpha
    # loader must import the configured module and install its data source.
    external = Path.cwd() / "cnequity"
    external.mkdir()
    (external / "__init__.py").touch()
    (external / "config.py").write_text(
        "from pathlib import Path\n"
        "class Config: pass\n"
        "def load_config(path):\n"
        "    with Path('loads').open('a') as log:\n"
        "        log.write(str(path) + '\\n')\n"
        "    return Config()\n",
        encoding="utf-8",
    )
    (external / "query.py").write_text(
        "from datetime import date\n"
        "class Datasets:\n"
        "    def iter_rows(self, named):\n"
        "        for key in ['daily_bars', 'adj_factors']:\n"
        "            yield dict(dataset=key, coverage_start=date(2025,1,2), coverage_end=date(2025,1,15))\n"
        "def list_datasets(config): return Datasets()\n"
        "def load(*args, **kwargs): raise AssertionError('A cash-only run needs no stock data')\n",
        encoding="utf-8",
    )
    path = core.config.cnequity_config_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    result = _cli(core, *_RUN)
    assert result["diagnostics"]["status"] == "completed"
    assert set(Path("loads").read_text(encoding="utf-8").splitlines()) == {str(path)}
    assert core.backtests.show(result["run_id"])["request"]["data_source"] == "cnequity_overlay"


@pytest.mark.parametrize(
    ("settings", "kind", "expected"),
    [
        ("init_positions: 600000.XSHG", "RuntimeError", "order_book_id:quantity"),
        ("init_positions: 600000.XSHG:/private/do-not-echo", "RuntimeError", "<path>"),
        ("accounts:\n    future: [1000]", "TypeError", "list"),
        ("items: [do-not-echo}", "ParserError", "line 3, column"),
    ],
)
def test_cli_reports_early_rqalpha_configuration_errors_with_artifacts(native, settings, kind, expected):
    Path(".rqalpha/config.yml").write_text(f"base:\n  rqdatac_uri: disabled\n  {settings}\n", encoding="utf-8")
    error = _cli(native, *_RUN, status=5)
    assert error["code"] == "BACKTEST_FAILED"
    assert kind in error["message"] and expected in error["message"]
    saved = native.backtests.show(error["details"]["run_id"])
    assert saved["diagnostics"]["status"] == "failed"
    assert saved["engine_runtime"] is None
    assert error["details"]["artifacts"] == saved["artifacts"]


def test_cli_returns_the_original_commission_error_and_saved_diagnostics(native):
    error = _cli(native, *_RUN, "--parameters", "-", status=5, stdin='{"stock_commission_multiplier":0}')
    assert error["code"] == "BACKTEST_FAILED"
    cause = "etf_commission.default.min_commission must be 0 when commission_rate is 0"
    assert cause in error["message"] and "ValueError" in error["message"]
    saved = native.backtests.show(error["details"]["run_id"])
    assert error["details"]["artifacts"] == saved["artifacts"]
    assert saved["diagnostics"]["status"] == "failed" and cause in saved["diagnostics"]["preview"]
    assert "tear down fail" not in saved["diagnostics"]["preview"]
    assert saved["runtime"]["stock_commission_multiplier"] == 0
    assert saved["runtime"]["stock_min_commission"] == 5
    assert saved["engine_runtime"] is None


def test_engine_runtime_reports_the_registered_fee_model_and_resets_each_run(native):
    from investorch.api import BacktestOverrides

    config = Path(".rqalpha/mod_config.yml")
    for minimum in (5, 17, 5):
        contents = (
            "mod: {}\n"
            if minimum == 5
            else (
                "mod:\n  sys_transaction_cost:\n    cn_stock_min_commission: 17\n"
                "    etf_commission:\n      subtypes:\n        bond:\n          min_commission: 2\n"
                "    unrelated_setting: do-not-echo\n"
            )
        )
        config.write_text(contents, encoding="utf-8")
        result = native.backtests.run(
            "fixture.py", *_DATES, initial_cash=100000, parameters=BacktestOverrides(stock_min_commission=5)
        )
        observed = result["engine_runtime"]
        assert observed["observed_at"] == "POST_SYSTEM_INIT"
        assert observed["config"]["stock_min_commission"] == result["runtime"]["stock_min_commission"] == 5
        assert observed["config"]["matching_type"] == "CURRENT_BAR_CLOSE"
        assert "sys_transaction_cost" in observed["modules"]
        assert observed["stock_cost"]["min_commission"] == minimum
        assert observed["stock_cost"]["commission_multiplier"] == 1
        assert observed["etf_cost"]["default"]["min_commission"] == minimum
        assert "do-not-echo" not in json.dumps(observed)
        if minimum == 17:
            assert observed["config"]["cn_stock_min_commission"] == 17
            assert observed["etf_cost"]["bond"]["min_commission"] == 2
            assert result["diagnostics"]["warning_count"] >= 1
            assert "cn_stock_min_commission" in result["diagnostics"]["preview"]
        fills = _read_rows(native.config.workspace_dir / result["artifacts"]["trades"])
        assert [float(row["transaction_cost"]) for row in fills] == [minimum, minimum + 0.525]
        saved = native.backtests.show(result["run_id"])
        assert saved["engine_runtime"] == observed
        assert "engine_runtime" not in saved["request"]
        assert config.read_text(encoding="utf-8") == contents
