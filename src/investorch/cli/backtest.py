"""Commands for RQAlpha data coverage, execution and saved results."""

import argparse
import json
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from typing import Any

from pydantic import ValidationError

from investorch.backtest.errors import BacktestDataError, BacktestStrategyError, safe_message, unwrap_backtest_error
from investorch.backtest.parameters import BacktestOverrides
from investorch.cli.common import CliError, read_object


def add_commands(subparsers) -> None:
    parser = subparsers.add_parser("backtest", help="Inspect market data, run a strategy or read a saved backtest")
    actions = parser.add_subparsers(dest="backtest_action", required=True)
    inspect = actions.add_parser("inspect", help="Check local RQAlpha metadata and observed daily bars")
    inspect.add_argument(
        "--symbol",
        action="append",
        dest="symbols",
        metavar="ID",
        help="Canonical RQAlpha ID (repeat for multiple instruments). Omit for aggregate stock coverage.",
    )
    run = actions.add_parser(
        "run",
        help="Run a trusted Workspace strategy and save the result",
        description="Execute trusted Python code in this process. Keep the strategy and data unchanged until it finishes.",
    )
    run.add_argument("strategy_path", metavar="FILE", help="Python strategy relative to the Workspace")
    run.add_argument("--start", required=True, metavar="DATE", help="First day in YYYY-MM-DD format")
    run.add_argument("--end", required=True, metavar="DATE", help="Last day in YYYY-MM-DD format")
    run.add_argument("--initial-cash", type=float, metavar="AMOUNT", help="Positive finite stock account cash")
    run.add_argument("--benchmark", metavar="ID", help="Canonical RQAlpha benchmark ID")
    run.add_argument(
        "--parameters",
        metavar="FILE",
        help="One-run JSON overrides relative to the caller's directory, or - for stdin. Null inherits a default.",
    )
    show = actions.add_parser("show", help="Read an existing backtest without running its strategy")
    show.add_argument("run_id", metavar="RUN_ID", help="ID returned by backtest run")


def _flush_stdout() -> None:
    sys.stdout.flush()
    if os.name == "posix":
        # A native dependency's buffered printf can otherwise appear after
        # the JSON document when the C runtime flushes at process exit.
        import ctypes

        ctypes.CDLL(None).fflush(None)


@contextmanager
def _isolate_output(*, json_mode: bool) -> Iterator[None]:
    # RQAlpha's default stderr traceback prints strategy frame locals. Both
    # CLI formats use the bounded diagnostics and native execution log.
    with open(os.devnull, "w", encoding="utf-8") as sink, redirect_stderr(sink):
        if not json_mode:
            yield
            return
        # Strategy code can also bypass Python streams and write to fd 1.
        _flush_stdout()
        original = os.dup(1)
        try:
            os.dup2(sink.fileno(), 1)
            with redirect_stdout(sink):
                yield
        finally:
            try:
                _flush_stdout()
            finally:
                os.dup2(original, 1)
                os.close(original)


def execute(args: argparse.Namespace, core) -> dict[str, Any]:
    action = args.backtest_action
    with _isolate_output(json_mode=args.json):
        try:
            if action == "inspect":
                return core.backtests.inspect(args.symbols)
            if action == "show":
                return core.backtests.show(args.run_id)
            parameters = None
            if args.parameters is not None:
                parameters = BacktestOverrides.model_validate(read_object(args.parameters))
            return core.backtests.run(
                args.strategy_path,
                args.start,
                args.end,
                initial_cash=args.initial_cash,
                benchmark=args.benchmark,
                parameters=parameters,
            )
        except CliError:
            raise
        except Exception as error:
            raise _failure(action, error, core.config.secret_values()) from error


def _failure(action: str, error: Exception, secrets: list[str]) -> CliError:
    details = {}
    for note in reversed(getattr(error, "__notes__", ())):
        if note.startswith("Backtest artifacts: "):
            artifacts = json.loads(note.removeprefix("Backtest artifacts: "))
            details = {"run_id": artifacts.pop("run_id"), "artifacts": artifacts}
            break
    if isinstance(error, ValidationError):
        return CliError(
            "BACKTEST_PARAMETERS_INVALID", "Invalid backtest overrides. See config schema for allowed values."
        )
    if isinstance(error, ValueError) and (not details or str(error) == "start_date must be on or before end_date"):
        message = str(error).replace("inspect_rqalpha_data", "backtest inspect")
        return CliError("BACKTEST_INPUT_INVALID", message, details=details)
    if isinstance(error, FileNotFoundError) and not details and action != "inspect":
        if action == "show":
            return CliError("BACKTEST_NOT_FOUND", "No saved backtest with this run ID.", exit_code=3)
        return CliError("STRATEGY_NOT_FOUND", "Strategy file not found in the Workspace.", exit_code=3)
    code = "BACKTEST_FAILED"
    message = "Backtest failed. Check the saved diagnostics and execution log."
    if isinstance(error, ModuleNotFoundError):
        code = "BACKTEST_DEPENDENCY_MISSING"
        if (error.name or "").split(".")[0] == "cnequity":
            message = "The configured CNEquity overlay requires the optional cnequity package."
        else:
            message = "A backtest dependency is missing. Check the RQAlpha installation."
    elif isinstance(error, BacktestStrategyError):
        code, message = "BACKTEST_STRATEGY_ERROR", str(error)
    elif isinstance(error, BacktestDataError):
        code, message = "BACKTEST_DATA_ERROR", str(error).replace("inspect_rqalpha_data", "backtest inspect")
    elif isinstance(error, FileNotFoundError):
        code = "BACKTEST_DATA_MISSING"
        message = "Required market data or configuration is missing."
        if str(error).startswith(("RQAlpha bundle not found", "CNEquity config not found")):
            message = str(error)
    elif action == "run" and details:
        cause = unwrap_backtest_error(error)
        if cause is not error or isinstance(cause, ValueError):
            message = safe_message(f"{type(cause).__name__}: {cause}", secrets)
    return CliError(code, message, exit_code=5, details=details)
