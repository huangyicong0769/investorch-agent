"""Synchronous backtest use cases shared by the library, CLI and optional clients."""

from __future__ import annotations

import hashlib
import json
import math
import re
import uuid
from collections.abc import Mapping
from datetime import UTC, date, datetime
from enum import Enum
from importlib.metadata import version
from pathlib import Path
from typing import Any

from investorch.backtest.errors import BacktestDataError
from investorch.backtest.parameters import BacktestOverrides, resolve_backtest_parameters
from investorch.config import CoreConfig
from investorch.filesystem import resolve_workspace_path

_TABULAR_RESULTS = (
    "portfolio",
    "trades",
    "stock_account",
    "stock_positions",
    "benchmark_portfolio",
)
_RUN_FILES = {
    "request": "request.json",
    "strategy": "strategy.py",
    "execution_log": "execution.log",
    "diagnostics": "diagnostics.json",
}


class BacktestOperations:
    """Inspect local market data, run trusted strategies and reopen saved results."""

    def __init__(self, *, config: CoreConfig) -> None:
        self._config = config

    def inspect(self, symbols: list[str] | None = None) -> dict[str, Any]:
        """Report observed daily bars and conversion references in the native bundle."""
        config = self._config
        if config["backtest.use_cnequity"]:
            raise BacktestDataError(
                "inspect_rqalpha_data is unavailable while the CNEquity backtest overlay is enabled"
            )
        limit = config["backtest.inspect_max_symbols"]
        if symbols is not None and len(symbols) > limit:
            raise ValueError(f"inspect_rqalpha_data accepts at most {limit} symbols")

        from investorch.backtest.bundle import inspect_rqalpha_bundle

        return inspect_rqalpha_bundle(config.rqalpha_bundle_dir, symbols)

    def run(
        self,
        strategy_path: str,
        start_date: str,
        end_date: str,
        initial_cash: float | None = None,
        benchmark: str | None = None,
        parameters: BacktestOverrides | None = None,
    ) -> dict[str, Any]:
        """Run a Workspace strategy in this process. Keep its source stable until completion."""
        config = self._config.snapshot()
        runtime = resolve_backtest_parameters(config, parameters)
        workspace = config.workspace_dir
        strategy_file, relative_strategy = _resolve_strategy_path(workspace, strategy_path)
        start = _parse_date(start_date, "start_date")
        end = _parse_date(end_date, "end_date")
        cash = _validate_initial_cash(config["backtest.default_initial_cash"] if initial_cash is None else initial_cash)
        if benchmark is not None and not benchmark.strip():
            raise ValueError("benchmark must be a canonical RQAlpha order-book ID or null")

        from investorch.backtest.execution_log import NativeExecutionLog
        from investorch.backtest.runner import run_backtest as run_rqalpha_backtest

        source = strategy_file.read_bytes()
        strategy_sha256 = hashlib.sha256(source).hexdigest()
        run_id = uuid.uuid4().hex
        engine_version = version("rqalpha")
        request = {
            "run_id": run_id,
            "created_at": datetime.now(UTC).isoformat(),
            "engine": "rqalpha",
            "engine_version": engine_version,
            "data_source": ("cnequity_overlay" if config["backtest.use_cnequity"] else "rqalpha_bundle"),
            "strategy_path": relative_strategy,
            "strategy_sha256": strategy_sha256,
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "initial_cash": cash,
            "benchmark": benchmark,
            "runtime": runtime.model_dump(),
        }
        result_dir = config.backtest_artifact_dir / run_id
        result_dir.mkdir(parents=True, exist_ok=False)
        artifacts = {
            "result_dir": result_dir.relative_to(workspace).as_posix(),
            **{key: (result_dir / name).relative_to(workspace).as_posix() for key, name in _RUN_FILES.items()},
        }
        _write_json(result_dir / "request.json", request)
        (result_dir / "strategy.py").write_bytes(source)
        (result_dir / "execution.log").touch()
        execution_log = NativeExecutionLog(
            result_dir / "execution.log",
            secrets=config.secret_values(),
            preview_chars=config["backtest.max_log_preview_chars"],
        )
        engine_runtime = None

        def save_engine_runtime(observed: dict) -> None:
            # RQAlpha discards module teardown results if the strategy fails.
            nonlocal engine_runtime
            engine_runtime = _normalize_json(observed)
            path = result_dir / "engine_runtime.json"
            _write_json(path, engine_runtime)
            artifacts["engine_runtime"] = path.relative_to(workspace).as_posix()

        status = "failed"
        try:
            raw_result = run_rqalpha_backtest(
                config=config,
                strategy_file=strategy_file,
                start_date=start,
                end_date=end,
                initial_cash=cash,
                benchmark=benchmark,
                runtime=runtime,
                on_engine_init=save_engine_runtime,
                execution_log=execution_log,
            )
            analyser = raw_result.get("sys_analyser")
            if not isinstance(analyser, Mapping):
                raise RuntimeError("RQAlpha result is missing sys_analyser output")
            raw_summary = analyser.get("summary")
            if not isinstance(raw_summary, Mapping):
                raise RuntimeError("RQAlpha analyser result is missing summary output")
            summary = _normalize_json(raw_summary)
            if not isinstance(summary, dict):
                raise TypeError("RQAlpha analyser summary must be a mapping")
            # RQAlpha's absolute strategy_file is presented relative to the Workspace.
            if "strategy_file" in summary:
                summary["strategy_file"] = relative_strategy
            artifacts.update(
                _write_backtest_artifacts(
                    workspace=workspace, result_dir=result_dir, summary=summary, analyser=analyser
                )
            )
            status = "completed"
        except Exception as error:
            error.add_note("Backtest artifacts: " + json.dumps({"run_id": run_id, **artifacts}, ensure_ascii=False))
            raise
        finally:
            _write_json(result_dir / "diagnostics.json", execution_log.diagnostics(status))

        return {
            "run_id": run_id,
            "engine": "rqalpha",
            "engine_version": engine_version,
            "runtime": runtime.model_dump(),
            "engine_runtime": engine_runtime,
            "summary": summary,
            "artifacts": artifacts,
            "diagnostics": execution_log.diagnostics(status),
        }

    def show(self, run_id: str) -> dict[str, Any]:
        """Read saved metadata without importing the engine or executing a strategy."""
        if not re.fullmatch(r"[0-9a-f]{32}", run_id):
            raise ValueError("run_id must be the 32-character hexadecimal ID returned by a backtest")
        config = self._config.snapshot()
        workspace = config.workspace_dir
        folder = config.backtest_artifact_dir / run_id
        if folder.is_symlink() or not folder.resolve().is_relative_to(workspace):
            raise BacktestDataError("Backtest directory must be inside the Workspace and cannot be a symlink")
        if not folder.is_dir():
            raise FileNotFoundError("No saved backtest with this run_id")
        artifacts = {"result_dir": folder.relative_to(workspace).as_posix()}
        files = {
            **_RUN_FILES,
            "summary": "summary.json",
            "engine_runtime": "engine_runtime.json",
            **{name: f"{name}.csv" for name in _TABULAR_RESULTS},
        }
        for key, name in files.items():
            path = folder / name
            if path.is_symlink():
                raise BacktestDataError(f"Saved backtest file {name} cannot be a symlink")
            if path.is_file():
                artifacts[key] = path.relative_to(workspace).as_posix()
        if not {"request", "strategy"} <= artifacts.keys():
            raise BacktestDataError("Saved backtest lacks its request or strategy snapshot")
        request = _read_object(folder / "request.json")
        if (
            request.get("run_id") != run_id
            or request.get("engine") != "rqalpha"
            or not isinstance(request.get("engine_version"), str)
            or not isinstance(request.get("runtime"), dict)
        ):
            raise BacktestDataError("Invalid saved backtest request")
        # Releases predating execution logging wrote only successful runs. A
        # missing log and diagnostic pair carries no evidence of warning counts.
        if ("diagnostics" in artifacts) != ("execution_log" in artifacts):
            raise BacktestDataError("Incomplete saved backtest diagnostics")
        diagnostics = _read_object(folder / "diagnostics.json") if "diagnostics" in artifacts else None
        if diagnostics is not None and diagnostics.get("status") not in ("completed", "failed"):
            raise BacktestDataError("Invalid saved backtest status")
        summary = _read_object(folder / "summary.json") if "summary" in artifacts else None
        if summary is None and (diagnostics is None or diagnostics["status"] != "failed"):
            raise BacktestDataError("Saved backtest lacks its summary")
        return {
            "run_id": run_id,
            "engine": request["engine"],
            "engine_version": request["engine_version"],
            "runtime": request["runtime"],
            "engine_runtime": _read_object(folder / "engine_runtime.json") if "engine_runtime" in artifacts else None,
            "request": request,
            "summary": summary,
            "artifacts": artifacts,
            "diagnostics": diagnostics,
        }


def _read_object(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict):
            raise ValueError
        json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (OSError, ValueError, RecursionError) as error:
        raise BacktestDataError(f"Invalid saved backtest file {path.name}") from error
    return value


def _write_backtest_artifacts(
    workspace: Path,
    result_dir: Path,
    summary: dict[str, Any],
    analyser: Mapping[str, Any],
) -> dict[str, str]:
    root = workspace.expanduser().resolve()
    files = {
        "summary": result_dir / "summary.json",
    }
    _write_json(files["summary"], summary)

    for name in _TABULAR_RESULTS:
        table = analyser.get(name)
        if table is None:
            continue
        to_csv = getattr(table, "to_csv", None)
        if not callable(to_csv):
            raise TypeError(f"RQAlpha analyser result {name} is not tabular")
        path = result_dir / f"{name}.csv"
        to_csv(path, index=True)
        files[name] = path

    return {name: path.relative_to(root).as_posix() for name, path in files.items()}


def _write_json(path: Path, value: Any) -> None:
    path.write_text(
        json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _resolve_strategy_path(workspace: Path, strategy_path: str) -> tuple[Path, str]:
    if not strategy_path.strip():
        raise ValueError("strategy_path cannot be empty")

    relative = Path(strategy_path)
    if relative.is_absolute():
        raise ValueError("strategy_path must be relative to the Workspace")

    root = workspace.expanduser().resolve()
    try:
        resolved = resolve_workspace_path(root, strategy_path)
    except ValueError as exc:
        raise ValueError("strategy_path must remain inside the Workspace") from exc
    if not resolved.exists():
        raise FileNotFoundError(f"strategy file not found: {strategy_path}")
    if not resolved.is_file():
        raise ValueError(f"strategy_path is not a regular file: {strategy_path}")
    if resolved.suffix != ".py":
        raise ValueError("strategy_path must reference a .py file")

    return resolved, resolved.relative_to(root).as_posix()


def _parse_date(value: str, name: str) -> date:
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{name} must use ISO YYYY-MM-DD format") from exc

    if value != parsed.isoformat():
        raise ValueError(f"{name} must use ISO YYYY-MM-DD format")

    return parsed


def _validate_initial_cash(initial_cash: float) -> float:
    if (
        isinstance(initial_cash, bool)
        or not isinstance(initial_cash, (int, float))
        or not math.isfinite(initial_cash)
        or initial_cash <= 0
    ):
        raise ValueError("initial_cash must be a finite number greater than zero")

    return float(initial_cash)


def _normalize_json(value: Any) -> Any:
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return float(value) if math.isfinite(value) else None
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Enum):
        return _normalize_json(value.value)
    if isinstance(value, Mapping):
        return {str(key): _normalize_json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_normalize_json(item) for item in value]

    item = getattr(value, "item", None)
    if callable(item):
        return _normalize_json(item())

    raise TypeError(f"Value is not JSON serializable: {type(value).__name__}")
