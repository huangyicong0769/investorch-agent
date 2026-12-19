"""Explicitly map command-line targets to the shared, typed portfolio contracts."""

from __future__ import annotations

import argparse
import inspect
import json
from typing import get_type_hints

from pydantic import ConfigDict, ValidationError, create_model

from investorch import api
from investorch.cli.common import CliError, read_object
from investorch.contracts import portfolio as requests

# Select inputs explicitly so IDs, audit fields and future application keywords
# never become writable from user JSON by accident. Types and omission semantics
# live on the shared request functions.
_INPUTS = {
    "initialize": (requests.initialize_portfolio, "cash positions", "Set opening cash and/or positions once"),
    "trade": (
        requests.record_portfolio_trade,
        "code market side quantity price commission tax other_fee",
        "Record a completed BUY or SELL, including all fees",
    ),
    "cash-flow": (requests.record_portfolio_cash_flow, "amount", "Record a signed external flow"),
    "income": (
        requests.record_portfolio_income,
        "gross_amount tax other_fee code market",
        "Record realized income and associated charges",
    ),
    "adjust-position": (
        requests.adjust_portfolio_position,
        "code market resulting_quantity resulting_total_cost reason",
        "Assert a position with its cost and reason",
    ),
    "adjust-cash": (
        requests.adjust_portfolio_cash,
        "resulting_amount reason",
        "Assert the resulting cash balance and reason",
    ),
    "correct": (
        requests.correct_portfolio_entry,
        "target_entry_id reason replacement",
        "Void and replace one ordinary entry",
    ),
    "transfer-position": (
        requests.transfer_portfolio_position,
        "code market quantity transferred_cost",
        "Transfer a position and its explicit cost between portfolios",
    ),
    "transfer-cash": (
        requests.transfer_portfolio_cash,
        "amount",
        "Transfer cash between portfolios of the same currency",
    ),
}


def _fields(function, names):
    parameters = inspect.signature(function).parameters
    return {name: parameters[name] for name in [*names.split(), "effective_at"]}


def _input(action: str, filename: str):
    function, names, _ = _INPUTS[action]
    types = get_type_hints(function, include_extras=True)
    fields = {
        name: (types[name], ... if p.default is inspect.Parameter.empty else p.default)
        for name, p in _fields(function, names).items()
    }
    model = create_model(function.__name__, __config__=ConfigDict(strict=True, extra="forbid"), **fields)
    try:
        return dict(model.model_validate(read_object(filename)))
    except ValidationError as exc:
        errors = exc.errors(include_input=False, include_url=False, include_context=False)
        keys = sorted({field["loc"][0] for field in errors if field["loc"] and field["loc"][0] in fields})
        message = "Invalid portfolio input. Use decimal strings, explicit fees and only the documented fields."
        raise CliError("INVALID_INPUT", message, details={"fields": keys}) from None


def add_commands(commands) -> None:
    parent = commands.add_parser("portfolio", help="Read portfolios or record realized facts by ID")
    actions = parent.add_subparsers(dest="action", required=True)
    listing = actions.add_parser("list", help="Find portfolio IDs and metadata")
    listing.add_argument("--include-archived", action="store_true")
    listing.add_argument("--query", metavar="TEXT", help="Search IDs, names and descriptions")
    for command, description in [
        ("show", "Read metadata, cash and holdings"),
        ("ledger", "Read the most recent entries in sequence order"),
        ("archive", "Freeze a portfolio"),
        ("restore", "Reactivate an archived portfolio"),
    ]:
        action = actions.add_parser(command, help=description)
        action.add_argument("portfolio_id", metavar="ID")
        if command == "ledger":
            action.add_argument(
                "--limit", type=int, metavar="N", help="Defaults to portfolio_tools.default_ledger_limit"
            )
    for command in ("create", "update"):
        action = actions.add_parser(
            command,
            help="Create portfolio metadata" if command == "create" else "Change metadata without executing strategies",
        )
        if command == "create":
            action.add_argument("--base-currency", required=True, metavar="CURRENCY")
        else:
            action.add_argument("portfolio_id", metavar="ID")
            action.add_argument("--clear-description", action="store_true")
            action.add_argument("--clear-strategy-binding", "--clear-strategy", action="store_true")
        action.add_argument("--name", required=command == "create")
        action.add_argument("--description")
        action.add_argument("--strategy-path", help="Source relative to the Workspace. Supply with --strategy-params.")
        action.add_argument(
            "--strategy-params", metavar="FILE", help="JSON object relative to the caller's directory, or - for stdin"
        )
    for command, (function, names, description) in _INPUTS.items():
        fields = _fields(function, names)
        text = ", ".join(name if p.default is inspect.Parameter.empty else f"[{name}]" for name, p in fields.items())
        extra = ""
        if command == "initialize":
            extra = " Each position requires code, market, quantity and total_cost (null for unknown)."
        elif command == "correct":
            extra = " replacement.type must be opening_cash, opening_position, trade, cash_flow, income, position_adjustment or cash_adjustment."
        action = actions.add_parser(
            command,
            help=description,
            description=description + ".",
            epilog=(
                f"JSON fields (optional in brackets) — {text}. Use exact decimal strings. Supply explicit fees including zero. "
                "Use an offset-aware ISO 8601 effective_at for a historical fact." + extra
            ),
        )
        if command.startswith("transfer-"):
            action.add_argument("source_portfolio_id", metavar="FROM_ID")
            action.add_argument("destination_portfolio_id", metavar="TO_ID")
        else:
            action.add_argument("portfolio_id", metavar="ID")
        action.add_argument(
            "--input", required=True, metavar="FILE", help="One JSON object from the caller's directory, or - for stdin"
        )


async def execute(args: argparse.Namespace, core: api.Core) -> dict:
    action = args.action
    ops = core.portfolios
    try:
        if action == "list":
            result = await requests.list_portfolios(ops, include_archived=args.include_archived)
            if args.query:
                query = args.query.casefold()
                result["portfolios"] = [
                    p
                    for p in result["portfolios"]
                    if any(query in (p[key] or "").casefold() for key in ("portfolio_id", "name", "description"))
                ]
            return result
        if action == "ledger":
            return await requests.get_portfolio_ledger(ops, args.portfolio_id, args.limit, config=core.config)
        if action in {"show", "archive", "restore"}:
            function = {
                "show": requests.get_portfolio,
                "archive": requests.archive_portfolio,
                "restore": requests.restore_portfolio,
            }[action]
            return await function(ops, args.portfolio_id)
        if action in {"create", "update"}:
            binding = (
                json.dumps(read_object(args.strategy_params), allow_nan=False)
                if args.strategy_params is not None
                else None
            )
            common = dict(
                name=args.name,
                description=args.description,
                strategy_source_path=args.strategy_path,
                strategy_parameters_json=binding,
            )
            if action == "create":
                return await requests.create_portfolio(ops, base_currency=args.base_currency, **common)
            return await requests.update_portfolio(
                ops,
                args.portfolio_id,
                clear_description=args.clear_description,
                clear_strategy_binding=args.clear_strategy_binding,
                **common,
            )
        data = _input(action, args.input)
        function = _INPUTS[action][0]
        if action.startswith("transfer-"):
            return await function(ops, args.source_portfolio_id, args.destination_portfolio_id, source="cli", **data)
        return await function(ops, args.portfolio_id, source="cli", **data)
    except (
        api.PortfolioNotFoundError,
        api.PortfolioOperationError,
        api.PortfolioConflictError,
        api.PortfolioAlreadyExistsError,
        ValueError,
    ) as exc:
        raise _failure(exc) from exc


def _failure(error: Exception) -> CliError:
    if isinstance(error, api.PortfolioNotFoundError):
        return CliError(
            "PORTFOLIO_NOT_FOUND", "Portfolio not found. Use portfolio list --include-archived.", exit_code=3
        )
    if isinstance(error, api.PortfolioArchivedError):
        return CliError(
            "PORTFOLIO_ARCHIVED",
            "Portfolio is archived.",
            exit_code=4,
            details={"portfolio_id": str(error).removeprefix("Portfolio is archived: ")},
        )
    conflicts = {
        api.PortfolioAlreadyArchivedError: "ALREADY_ARCHIVED",
        api.PortfolioAlreadyActiveError: "ALREADY_ACTIVE",
        api.PortfolioAlreadyInitializedError: "ALREADY_INITIALIZED",
        api.PortfolioTransferCurrencyError: "TRANSFER_CURRENCY_MISMATCH",
        api.PortfolioSequenceRetryExhaustedError: "SEQUENCE_CONFLICT",
        api.PortfolioConflictError: "PORTFOLIO_CONFLICT",
        api.PortfolioAlreadyExistsError: "PORTFOLIO_EXISTS",
        api.InsufficientPositionError: "INSUFFICIENT_POSITION",
        api.InvalidVoidError: "INVALID_VOID",
    }
    for kind, code in conflicts.items():
        if isinstance(error, kind):
            return CliError(
                code,
                "Portfolio operation conflicts with the current state. Check both the target and its ledger.",
                exit_code=4,
            )
    if isinstance(error, api.PortfolioCorrectionError):
        return CliError("INVALID_CORRECTION", "Check the target entry and the replacement type.")
    message = (
        str(error)
        .replace("Direct Agent correction", "Direct correction")
        .replace("strategy_source_path", "--strategy-path")
        .replace("strategy_parameters_json", "--strategy-params")
    )
    if "TRANSFER" in message:
        return CliError("TRANSFER_CORRECTION_UNSUPPORTED", "A paired transfer cannot be corrected one entry at a time.")
    return CliError("INVALID_INPUT", message)
