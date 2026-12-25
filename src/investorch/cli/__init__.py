"""Local command-line entry point. Only this layer prints or chooses exit codes."""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import os
import shlex
import sqlite3
import subprocess
import sys
from dataclasses import asdict
from importlib.metadata import version
from pathlib import Path

from investorch import api
from investorch.cli import backtest, backup, portfolio
from investorch.cli.common import CliError, decode_json
from investorch.config import resolve_root
from investorch.portfolio import LATEST_SCHEMA_VERSION, PortfolioSchemaError, PortfolioStorageError

SCHEMA_VERSION = 1
CAPABILITIES = ["portfolio", "backtest", "config", "migrate", "doctor", "backup"]


class Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, allow_abbrev=False, **kwargs)
        self.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Print one JSON document")
        self.add_argument(
            "--root",
            type=Path,
            default=argparse.SUPPRESS,
            metavar="DIR",
            help="Absolute instance root (default ~/.investorch)",
        )

    def error(self, message):
        # argparse includes untrusted values in most of its error strings.
        raise CliError("USAGE", f"Invalid command or arguments. Run {self.prog} --help for usage.")


def _parser() -> Parser:
    parser = Parser(
        prog="investorch",
        description="Manage local investment records and backtests.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Upgrading from 0.3.3? Check migrate instance --dry-run first.\n"
            "Use investorch-agent for the TUI, Web UI, plain console, Skills and Session migration."
        ),
    )
    parser.set_defaults(root=None, json=False)
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("version", help="Display version, contract and capabilities")
    init = commands.add_parser("init", help="Create a business instance in an empty directory")
    init.add_argument("--workspace", help="Workspace directory relative to the root")
    init.add_argument("--state", help="State directory relative to the root")
    init.add_argument(
        "--from-config-only",
        action="store_true",
        help="Start a new ledger when investorch.toml is the only existing file",
    )
    portfolio.add_commands(commands)
    backtest.add_commands(commands)
    backup.add_commands(commands)
    settings = commands.add_parser("config", help="Inspect or change business defaults")
    actions = settings.add_subparsers(dest="action", required=True)
    actions.add_parser("schema", help="Show types, constraints and defaults")
    actions.add_parser("show", help="Show the effective configuration or a single field").add_argument("key", nargs="?")
    change = actions.add_parser("set", help="Save one validated default in core.toml")
    change.add_argument("key")
    change.add_argument("--value-json", required=True, metavar="VALUE")
    actions.add_parser("reset", help="Remove an override and restore the default").add_argument("key")
    commands.add_parser("doctor", help="Inspect business settings, ledger and local data offline")
    upgrade = commands.add_parser("upgrade", help="Check local upgrade requirements")
    upgrade.add_subparsers(dest="action", required=True).add_parser("check", help="Read-only upgrade preflight")
    migrate = commands.add_parser("migrate", help="Preflight and perform offline migrations")
    targets = migrate.add_subparsers(dest="action", required=True)
    instance = targets.add_parser(
        "instance",
        help="Adopt an offline 0.3.x instance without moving or migrating its databases",
        description="Stop all writers and verify a full private copy first. Only core.toml will be created.",
    )
    instance.add_argument("--dry-run", action="store_true", help="Report paths and compatibility without writing")
    instance.add_argument("--workspace", help="Confirmed relative Workspace when investorch.toml is absent")
    instance.add_argument("--state", help="Confirmed relative state directory when investorch.toml is absent")
    database = targets.add_parser("portfolio", help="Upgrade an existing portfolio database to v6")
    database.add_argument("--database", type=Path, help="Explicit database path independent of the instance root")
    database.add_argument(
        "--dry-run", action="store_true", help="Inspect without creating an archive or writing any files"
    )
    commands.add_parser("data", help="Forward arguments unchanged to CNEquity. Place --root before data.")
    return parser


def _settings(args):
    if args.action == "schema":
        return api.CoreSettings.schema()
    core = api.open_core(root=args.root)
    config = core.config
    if args.action == "show" and args.key is None:
        return {
            "root": str(config.root),
            "config_path": str(config.root_config_path),
            "workspace_dir": str(config.workspace_dir),
            "state_dir": str(config.state_dir),
            "portfolio_db": str(config.portfolio_db),
            "rqalpha_bundle_dir": str(config.rqalpha_bundle_dir),
            "backtest_artifact_dir": str(config.backtest_artifact_dir),
            "values": config.public(),
        }
    if args.action == "set":
        config = core.settings.update_many({args.key: decode_json(args.value_json)})
    elif args.action == "reset":
        config = core.settings.update_many({}, reset_keys=[args.key])
    return {"key": args.key, "value": config[args.key]}


def _migrate_portfolio(args) -> int:
    try:
        if args.database is not None:
            path = args.database
        else:
            config = api.CoreConfig.load(args.root)
            if not config.root_config_path.is_file():
                raise api.InstanceError("Adopt core.toml first or pass --database PATH.")
            path = config.portfolio_db
        report = api.migrate_portfolio(path, dry_run=args.dry_run)
    except (PortfolioStorageError, sqlite3.Error, OSError, api.ConfigError, api.InstanceError) as exc:
        raise CliError("MIGRATION_FAILED", f"Portfolio migration failed: {exc}", exit_code=1) from exc
    print(json.dumps(asdict(report), indent=2))
    return int(not report.safe)


def _commands(args) -> dict:
    if args.command == "version":
        return {
            "version": version("investorch"),
            "schema_version": SCHEMA_VERSION,
            "portfolio_schema_version": LATEST_SCHEMA_VERSION,
            "capabilities": CAPABILITIES,
        }
    if args.command == "migrate" and args.action == "instance":
        report = api.migrate_instance(root=args.root, dry_run=args.dry_run, workspace=args.workspace, state=args.state)
        if not report["safe"]:
            raise CliError("ADOPTION_BLOCKED", report["reason"], exit_code=4, details=report)
        return report
    if args.command == "init":
        core = api.init_core(
            root=args.root, workspace=args.workspace, state=args.state, from_config_only=args.from_config_only
        )
        return {
            "root": str(core.config.root),
            "config_path": str(core.config.root_config_path),
            "workspace_dir": str(core.config.workspace_dir),
            "portfolio_db": str(core.config.portfolio_db),
            "portfolio_schema_version": LATEST_SCHEMA_VERSION,
        }
    if args.command == "portfolio":
        return asyncio.run(portfolio.execute(args, api.open_core(root=args.root)))
    if args.command == "backtest":
        return backtest.execute(args, api.open_core(root=args.root))
    if args.command == "config":
        return _settings(args)
    raise CliError("USAGE", "Choose a command. Run investorch --help.")


def _data(argv, root):
    if importlib.util.find_spec("cnequity") is None:
        raise CliError(
            "CNEQUITY_MISSING", "The optional cnequity package is required for investorch data.", exit_code=3
        )
    directory = resolve_root(root)
    if not directory.is_dir():
        raise api.InstanceError("The data command requires an existing root directory.")
    return subprocess.run([sys.executable, "-m", "cnequity", *argv], cwd=directory, check=False).returncode


def _render(data):
    if isinstance(data, dict):
        return "\n".join(
            f"{key}  {json.dumps(value, ensure_ascii=False, indent=2) if isinstance(value, (list, dict)) else value}"
            for key, value in data.items()
        )
    return str(data)


def _command_index(argv: list[str], start: int = 0) -> int:
    """Locate the command without consuming any third-party options after data."""
    index = start
    while index < len(argv):
        if argv[index] == "--root":
            index += 2
        elif argv[index].startswith("--root=") or argv[index] == "--json":
            index += 1
        else:
            break
    return index


def _client_hint(command: str, options: list[str]) -> CliError:
    """Suggest a safe client command without launching it or echoing unknown arguments."""
    target = ["investorch-agent", *command.split()]
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False, exit_on_error=False)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--root", action="append")
    if command == "web":
        parser.add_argument("--port", action="append")
    if command == "migrate sessions":
        parser.add_argument("--database", action="append")
        parser.add_argument("--dry-run", action="store_true")

    try:
        args, extra = parser.parse_known_args(options)
        if extra:
            raise ValueError
        if command == "web" and args.port:
            (port,) = args.port
            if not (port.isascii() and port.isdecimal() and len(port) <= 5 and 1 <= int(port) <= 65535):
                raise ValueError
            target.extend(["--port", str(int(port))])
        if command == "migrate sessions":
            target.append("--dry-run")
        for key in ("root", "database"):
            if values := getattr(args, key, None):
                (value,) = values
                if not value.strip() or not value.isprintable() or value.startswith("-"):
                    raise ValueError
                if key == "root" and not Path(value).is_absolute():
                    raise ValueError
                target.extend([f"--{key}", value])
    except (argparse.ArgumentError, ValueError):
        target = ["investorch-agent", *command.split(), "--help"]

    return CliError(
        "MOVED_TO_HARNESS",
        f"This command moved to investorch-harness. Use {shlex.join(target)}",
        details={"argv": target},
    )


def _run(argv: list[str]) -> int:
    parser = _parser()
    if not argv:
        parser.print_help()
        return 0
    index = _command_index(argv)
    command = argv[index] if index < len(argv) else None
    end = index + 1 if command == "data" else len(argv)
    if sum(value == "--root" or value.startswith("--root=") for value in argv[:end]) > 1:
        raise CliError("USAGE", "Provide --root only once to identify one instance.")
    if command == "data":
        args = parser.parse_args(argv[:end])
        return _data(argv[end:], args.root)
    second = _command_index(argv, index + 1)
    if command in {"--plain", "--update", "web"}:
        raise _client_hint(command, argv[:index] + argv[index + 1 :])
    if command == "migrate" and argv[second : second + 1] == ["sessions"]:
        raise _client_hint("migrate sessions", argv[:index] + argv[index + 1 : second] + argv[second + 1 :])
    if command == "--version":
        argv = [*argv[:index], "version", *argv[index + 1 :]]
    args = parser.parse_args(argv)
    if args.command == "migrate" and args.action == "portfolio":
        if sum(value == "--database" or value.startswith("--database=") for value in argv) > 1:
            raise CliError("USAGE", "Provide --database only once to identify one ledger.")
        return _migrate_portfolio(args)
    if args.command == "backup":
        return backup.execute(args)
    if args.command in ("doctor", "upgrade"):
        checks = api.doctor_checks(root=args.root, upgrade=args.command == "upgrade")
        code = api.doctor_exit_code(checks)
        if args.json:
            print(json.dumps({"scope": "core", "checks": checks, "exit_code": code}, ensure_ascii=False))
        else:
            print("Core checks. Use investorch-agent doctor for the full instance.")
            for check in checks:
                print(f"[{check['status'].upper()}] {check['code']}  {check['summary']}")
                for key in ("detail", "remediation"):
                    if check[key]:
                        print("  " + check[key])
            print(f"Exit status {code} (0 healthy, 1 warning or unknown, 2 error)")
        return code
    data = _commands(args)
    if args.json:
        print(
            json.dumps(
                {"schema_version": SCHEMA_VERSION, "ok": True, "data": data}, ensure_ascii=False, allow_nan=False
            )
        )
    else:
        print(_render(data))
    return 0


def _failure(error: Exception) -> CliError:
    if isinstance(error, CliError):
        return error
    if isinstance(error, api.ConfigChangedError):
        return CliError("CONFIG_CHANGED", str(error), exit_code=4)
    if isinstance(error, api.ConfigError):
        return CliError("INVALID_CONFIG", str(error))
    if isinstance(error, (api.InstanceError, PortfolioSchemaError)):
        return CliError("INSTANCE_REQUIRES_ATTENTION", str(error), exit_code=3)
    if isinstance(error, sqlite3.OperationalError) and getattr(error, "sqlite_errorcode", None) in (
        sqlite3.SQLITE_LOCKED,
        sqlite3.SQLITE_BUSY,
    ):
        return CliError("DATABASE_BUSY", "Database is busy. Check the ledger before retrying.", exit_code=4)
    return CliError(
        "OPERATION_FAILED",
        "Operation failed. Check the instance and any committed records before retrying.",
        exit_code=1,
    )


def main(argv: list[str]) -> int:
    try:
        return _run(argv)
    except BrokenPipeError:
        # The receiver is gone. A second JSON document cannot reach it either.
        raise
    except Exception as error:
        failure = _failure(error)
        if "--json" in argv:
            print(
                json.dumps({"schema_version": SCHEMA_VERSION, "ok": False, "error": failure.error}, ensure_ascii=False)
            )
        else:
            print(failure, file=sys.stderr)
            if failure.error["details"] and failure.error["code"] != "MOVED_TO_HARNESS":
                print(_render(failure.error["details"]), file=sys.stderr)
        return failure.exit_code


def entrypoint() -> None:
    # A successful write must not become an apparent failure just because
    # the process inherited an ASCII or legacy locale from its host.
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="strict" if stream is not sys.stderr else "backslashreplace")
    try:
        code = main(sys.argv[1:])
        sys.stdout.flush()
    except BrokenPipeError:
        # A buffered receipt can fail after commit. Keep Python's shutdown
        # flush from replacing the unknown-outcome exit code with 120.
        with open(os.devnull, "wb") as sink:
            os.dup2(sink.fileno(), sys.stdout.fileno())
        print("Output pipe closed. Check the ledger or saved results before retrying.", file=sys.stderr)
        code = 1
    raise SystemExit(code)
