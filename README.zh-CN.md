# InvestOrch

[English](README.md) · [命令参考](docs/CLI.md) · [Python API](docs/API.md) · [从 0.3.3 升级](docs/Upgrade.zh-CN.md)

InvestOrch 在本地记录投资组合和流水，用 RQAlpha 做股票日频回测。可以在终端或支持 Shell 的 Agent 中调用 `investorch`，也可以在 Python 中导入 `investorch.api`。使用本地数据即可离线工作，无需配置模型账号。

**从 0.3.3 升级时请先停写并私下保留整个旧实例的副本。** 0.4.0 的 `investorch` 无参数时显示帮助。原来的终端界面和 Web 客户端由独立包 `investorch-harness` 提供，启动命令改为 `investorch-agent`。`investorch backup create` 现在只备份业务数据。打开存量数据前请阅读[升级指南](docs/Upgrade.zh-CN.md)。

## 试记一笔交易

支持 macOS 和 Linux 上的 Python 3.12–3.14。开发者可在仓库中运行 `uv sync --locked --dev`，然后执行 `source .venv/bin/activate`。使用本地构建的 wheel 时，执行 `uv tool install /绝对路径/investorch-0.4.1-py3-none-any.whl` 即可独立安装。

示例在全新的临时目录中记录一笔虚构的已成交交易，全程不会发送订单。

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

第二条流水完成后，现金应为 8,975.00 元，持仓 100 股，总成本 1,025.00 元。金额和数量使用十进制字符串，零费用也应明确填写。写入中断后先按组合 ID 查询流水，再判断是否需要重试。

## 工作流

- **组合记账**支持期初余额、成交、收益、资金流、调整、成对转账、追加纠错、归档和恢复。参见[领域模型](docs/Portfolio_Domain_Model.md)和[持久化规则](docs/Portfolio_Persistence.md)。
- **策略回测**可检查本地行情，执行工作区中可信的策略，按运行 ID 读回结果。先核对有效参数、成交和诊断，再解读结果。[配置说明](docs/Configuration.zh-CN.md)列出路径、单次覆盖和可选 CNEquity 数据源。
- **实例维护**包括只读诊断、显式接管、组合库升级和[离线备份与恢复](docs/Backup_and_Recovery.zh-CN.md)。默认实例为 `~/.investorch`，可用绝对路径 `--root` 指向独立实例。
- **Agent 工作流**由 [investorch-skills](https://github.com/huangyicong0769/investorch-skills) 独立维护，直接使用公开命令。[InvestOrch Harness](https://github.com/huangyicong0769/investorch-harness) 维护原有 Agent 运行时、终端界面、Web 客户端和会话。

用 `investorch version --json` 查看能力，`investorch portfolio --help` 查看组合命令，`investorch doctor --json` 检查业务实例。归档、记账和修改元数据请依次执行。本地 Shell 具有当前用户的文件权限，宿主应在写入或执行可信策略前取得确认。

参见 [0.4.1 变更说明](docs/releases/0.4.1.zh-CN.md)、[测试](tests/README.md)、[发布](docs/Publishing.md)、[许可证](LICENSE)和[第三方声明](THIRD_PARTY_NOTICES.md)。RQAlpha 和 RQRisk 适用各自的许可条款。
