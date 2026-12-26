# InvestOrch

[简体中文](README.zh-CN.md) · [Command reference](docs/CLI.md) · [Python API](docs/API.md) · [Upgrade from 0.3.3](docs/Upgrade.md)

InvestOrch keeps a local investment ledger and runs daily stock backtests with RQAlpha. Use the `investorch` command from a terminal or a shell-capable agent, or import `investorch.api` in Python. The business tools work offline with local data and require no model account.

**Upgrading to 0.4.0?** Running `investorch` now shows help. The original console and Web UI use `investorch-agent` from the separate `investorch-harness` package. Stop all writers, keep a private copy of the entire old root and follow the [upgrade guide](docs/Upgrade.md) before opening existing data. `investorch backup create` now saves **business data only**.

## Try a local ledger

Use Python 3.12–3.14 on macOS or Linux. From a source checkout, install the locked development environment with `uv sync --locked --dev` and activate it with `source .venv/bin/activate`. To install a built wheel as a standalone tool, run `uv tool install /absolute/path/to/investorch-0.4.1-py3-none-any.whl`.

The following example uses a new temporary directory. It records a fictional completed trade locally. It never sends an order.

```bash
ROOT="$(mktemp -d)"
investorch init --root "$ROOT" --json
P="$(investorch portfolio create --name Demo --base-currency CNY --root "$ROOT" --json |
    uv run --no-project python -c 'import json,sys; print(json.load(sys.stdin)["data"]["portfolio"]["portfolio_id"])')"
printf '%s\n' '{"cash":"10000.00","effective_at":"2025-01-03T15:00:00+08:00"}' |
    investorch portfolio initialize "$P" --input - --root "$ROOT" --json
printf '%s\n' '{"code":"600000","market":"SH","side":"BUY","quantity":"100","price":"10.20","commission":"5.00","tax":"0","other_fee":"0","effective_at":"2025-01-06T15:00:00+08:00"}' |
    investorch portfolio trade "$P" --input - --root "$ROOT" --json
investorch portfolio show "$P" --root "$ROOT" --json
investorch portfolio ledger "$P" --limit 1 --root "$ROOT" --json
```

The second entry leaves 8,975.00 CNY in cash and 100 shares with a total cost of 1,025.00 CNY. Use decimal strings for ledger amounts. Include fees even when zero. Read back the ledger by ID before retrying an interrupted write.

## Workflows

- **Portfolio accounting** supports opening balances, realized trades, income, flows, adjustments, paired transfers, append-only corrections and archive or restore. See the [domain model](docs/Portfolio_Domain_Model.md) and [storage rules](docs/Portfolio_Persistence.md).
- **Backtests** inspect a local bundle, run a trusted Workspace strategy and reopen saved runs. Compare the request with the initialized engine, trades and diagnostics before interpreting a result. [Configuration](docs/Configuration.md) covers paths, overrides and optional CNEquity support.
- **Maintenance** includes read-only diagnostics, explicit instance adoption, schema migration and [offline backup and recovery](docs/Backup_and_Recovery.md). The default root is `~/.investorch`. Use an absolute `--root` for a separate instance.
- **Agent workflows** live in [investorch-skills](https://github.com/huangyicong0769/investorch-skills). They use the same public commands. [InvestOrch Harness](https://github.com/huangyicong0769/investorch-harness) maintains the original Agent runtime, TUI, Web client and sessions separately.

Run `investorch version --json` for capabilities, `investorch portfolio --help` for commands and `investorch doctor --json` for business checks. Keep writers sequential during archive and accounting changes. A local shell has the user's file permissions. Confirm mutations and the execution of trusted Python in the calling host.

See [0.4.1 changes](docs/releases/0.4.1.md), [tests](tests/README.md), [publishing](docs/Publishing.md), [LICENSE](LICENSE) and [third-party notices](THIRD_PARTY_NOTICES.md). RQAlpha and RQRisk have their own license terms.
