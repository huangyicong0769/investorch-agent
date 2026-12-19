"""Offline management output retains the v1 command shape."""

import json
import sys
from pathlib import Path

from investorch import api
from investorch.cli.common import CliError


def add_commands(commands):
    backup = commands.add_parser("backup", help="Create a Core archive or verify and recover a local ZIP")
    actions = backup.add_subparsers(dest="action", required=True)
    create = actions.add_parser(
        "create",
        help="Create a business-only archive outside the stopped instance",
        description="Stop writers first. For sessions and host state use investorch-agent backup create.",
    )
    create.add_argument(
        "--include-sensitive-config", action="store_true", help="Moved to investorch-agent backup create"
    )
    create.add_argument("--output", required=True, type=Path)
    create.add_argument("--exclude-artifacts", action="store_true", help="Omit saved backtest runs")
    verify = actions.add_parser("verify", help="Verify a v1 or v2 archive offline")
    verify.add_argument("archive", type=Path)
    restore = actions.add_parser("restore", help="Verify and recover a separate instance in a new or empty directory")
    restore.add_argument("archive", type=Path)
    restore.add_argument("--destination", type=Path, required=True)


def execute(args) -> int:
    try:
        if args.action == "create":
            if args.include_sensitive_config:
                raise CliError(
                    "MOVED_TO_HARNESS",
                    "For sensitive configuration see investorch-agent backup create --help. Retain the original --root and --output. The --include-sensitive-config option stores unencrypted credentials.",
                )
            print(
                "Offline Core backup only. Stop all writers. For a full backup use investorch-agent backup create.",
                file=sys.stderr,
            )
            result = api.create_backup(
                api.CoreConfig.load(args.root), args.output, exclude_artifacts=args.exclude_artifacts
            )
            for warning in result["manifest"]["warnings"][1:]:
                print(warning, file=sys.stderr)
        elif args.action == "verify":
            result = dict(verified=True, manifest=api.verify_backup(args.archive))
            print("Archive verified offline. External connectivity was not checked.", file=sys.stderr)
        else:
            manifest = api.restore_backup(args.archive, args.destination)
            result = dict(restored=True, destination=str(args.destination.expanduser().absolute()), manifest=manifest)
    except (api.BackupError, api.ConfigError, OSError) as exc:
        message = "Check file permissions and locations." if isinstance(exc, OSError) else str(exc)
        raise CliError("BACKUP_FAILED", f"Backup failed: {message}", exit_code=1) from exc
    print(json.dumps(result, indent=2))
    return 0
